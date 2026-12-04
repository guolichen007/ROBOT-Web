#!/usr/bin/env python3
"""REPAIR-SIMULATION-R1 Phase 6｜单次全链路集成模拟（test-only runner，绝不进生产路径）。

拓扑（全部真实组件）：
  Fake ROS Provider → BridgeState（真实状态机）→ make_location/sensor/status（真实映射）
  → 真实 MqttClient → 真实 Mosquitto → 真实 mqtt-ingress → PostgreSQL/Redis
  → API（console pose / WS realtime）断言

明确不做的（禁止的“假全链路”）：
  - 不直接调用 INGRESS.process()/handle_location 替代 MQTT；
  - 不用固定 JSON mock 替代真实 MqttClient；
  - LAN Fake 命令只用测试注入的 CommandProcessor + Fake MQTT + Fake Executor；
  - 不发布任何 ROS topic（Fake Executor 只记录调用）。

运行环境：compose 网络内（FIREBOT_MQTT_HOST=mosquitto、API=api:8000、
DATABASE_URL/REDIS_URL 来自 *test-environment）。所有数据带 run_id + boot/seq。
退出码 0 = 全场景 PASS；非 0 = 有失败（stderr/日志可见）。
"""
from __future__ import annotations

import json
import os
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0, "/workspace/integration/ros1/vehicle-edge")
sys.path.insert(0, "/workspace/integration/ros1/vehicle-edge/bridge")
sys.path.insert(0, "/workspace")

os.environ.setdefault("FIREBOT_MQTT_HOST", "mosquitto")
os.environ.setdefault("FIREBOT_MQTT_PORT", "1883")
os.environ.setdefault("FIREBOT_MQTT_TLS", "false")
os.environ.setdefault("FIREBOT_MQTT_USERNAME", "R002")
os.environ.setdefault("FIREBOT_MQTT_PASSWORD", "local-sim-only-not-a-real-credential")
os.environ.setdefault("FIREBOT_VEHICLE_ID", "R002")
os.environ.setdefault("FIREBOT_SITE_CODE", "DEMO_PARKING")
os.environ.setdefault("FIREBOT_MAP_CODE", "corp")
os.environ.setdefault("FIREBOT_MAP_VERSION", "r2-1")
os.environ.setdefault("FIREBOT_MAP_CHECKSUM", "corp-checksum")
os.environ.setdefault("FIREBOT_LOCATION_ENABLED", "true")
os.environ.setdefault("FIREBOT_LOCATION_PROVIDER", "amcl_pose")

import redis  # noqa: E402
from firebot_bridge.config import Config  # noqa: E402
from firebot_bridge.downlink.command_receiver import CommandProcessor  # noqa: E402
from firebot_bridge.identity import Identity  # noqa: E402
from firebot_bridge.local_gateway import LocalGateway  # noqa: E402
from firebot_bridge.mqtt_client import MqttClient  # noqa: E402
from firebot_bridge.protocol import Protocol  # noqa: E402
from firebot_bridge.state import BridgeState  # noqa: E402
from firebot_bridge.uplink.availability import make_availability  # noqa: E402
from firebot_bridge.uplink.location import make_location  # noqa: E402
from firebot_bridge.uplink.sensor import make_sensor  # noqa: E402
from firebot_bridge.uplink.status import make_status  # noqa: E402

RUN_ID = os.environ.get("R2_RUN_ID", uuid4().hex[:12])
VEHICLE = os.environ.get("FIREBOT_VEHICLE_ID", "R002")
API_BASE = "http://api:8000"
REDIS = redis.Redis(host="redis", port=6379, db=15, decode_responses=True)
PASSWORD_CANDIDATES = [
    p for p in (
        os.environ.get("R2_E2E_PASSWORD"),
        "Firebot-E2E-Changed-2026!",
        "TestOnly-ChangeMe-2026!",
    ) if p
]

FAILURES: list[str] = []


def log(step: str, msg: str) -> None:
    print(f"[{RUN_ID}] {step}: {msg}", flush=True)


def check(name: str, ok: bool, detail: str = "") -> None:
    tag = "PASS" if ok else "FAIL"
    log(tag, f"{name} {detail}")
    if not ok:
        FAILURES.append(f"{name}: {detail}")


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def now_utc() -> datetime:
    return datetime.now(UTC)


# ---- HTTP helpers ----
def api_token() -> str:
    for candidate in PASSWORD_CANDIDATES:
        req = urllib.request.Request(
            f"{API_BASE}/api/v1/auth/login",
            data=json.dumps({"username": "admin", "password": candidate}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read())
                return body["access_token"]
        except (urllib.error.HTTPError, OSError, KeyError, json.JSONDecodeError):
            continue
    raise RuntimeError("no working admin password for full-chain runner")


def api_get(path: str, token: str) -> dict:
    req = urllib.request.Request(
        f"{API_BASE}{path}", headers={"Authorization": f"Bearer {token}"}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def api_post(path: str, token: str, body: bytes = b"") -> dict:
    req = urllib.request.Request(
        f"{API_BASE}{path}",
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def redis_latest(vehicle: str = VEHICLE) -> dict:
    raw = REDIS.get(f"robot:{vehicle}:latest")
    return json.loads(raw) if raw else {}


# ---- 极简 WS 客户端（stdlib，收 server 文本帧） ----
class WsClient:
    def __init__(self, url: str, timeout: float = 30.0) -> None:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        self.sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=timeout)
        import base64
        import hashlib

        key = base64.b64encode(os.urandom(16)).decode()
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        request = (
            f"GET {parsed.path}?{parsed.query} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        self.sock.settimeout(timeout)
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.sock.recv(4096)
        status = head.split(b"\r\n", 1)[0]
        assert b"101" in status, status
        assert accept.encode() in head
        self._buf = head.split(b"\r\n\r\n", 1)[1]

    def recv_event(self, timeout: float = 30.0) -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.sock.settimeout(max(0.5, deadline - time.time()))
            while len(self._buf) < 2:
                try:
                    self._buf += self.sock.recv(4096)
                except socket.timeout:
                    if time.time() >= deadline:
                        return None
                    continue
            b0, b1 = self._buf[0], self._buf[1]
            opcode = b0 & 0x0F
            length = b1 & 0x7F
            offset = 2
            if length == 126:
                while len(self._buf) < 4:
                    self._buf += self.sock.recv(4096)
                length = struct.unpack(">H", self._buf[2:4])[0]
                offset = 4
            elif length == 127:
                while len(self._buf) < 10:
                    self._buf += self.sock.recv(4096)
                length = struct.unpack(">Q", self._buf[2:10])[0]
                offset = 10
            while len(self._buf) < offset + length:
                try:
                    self._buf += self.sock.recv(4096)
                except socket.timeout:
                    if time.time() >= deadline:
                        return None
            payload = self._buf[offset:offset + length]
            self._buf = self._buf[offset + length:]
            if opcode == 0x1:
                return json.loads(payload.decode("utf-8"))
            if opcode == 0x8:
                return None
        return None

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


# ---- Fake ROS Provider（注入 BridgeState，等价于 ros_adapter 回调） ----
class FakeRosProvider:
    def __init__(self, state: BridgeState, session: str) -> None:
        self.state = state
        self.session = session
        self.seq = 0

    def pose(self, x: float, y: float, theta: float, *, ros_age_s: float = 4.0,
             missing_stamp: bool = False) -> str | None:
        self.seq += 1
        observed = now_utc() - timedelta(seconds=ros_age_s)
        sample = {
            "provider": "amcl_pose",
            "frame_id": "map",
            "position": {"x": x, "y": y, "theta": theta},
            "ros_stamp_iso": None if missing_stamp else iso(observed),
            "bridge_received_at": iso(now_utc()),
            "source_seq": self.seq,
            "localization_status": "OK",
        }
        reason = self.state.accept_location_sample(sample, self.session)
        return reason

    def telemetry(self, sample: dict) -> None:
        self.state.set_telemetry_sample(sample)

    def status(self, fields: dict) -> None:
        self.state.apply_status(fields)


def typed(channel: str, data: dict, received: datetime) -> dict:
    return {
        "channel": channel,
        "data": data,
        "source_stamp": None,
        "frame_id": None,
        "seq": None,
        "received_at": iso(received),
    }


def main() -> int:
    log("S1", f"run_id={RUN_ID} vehicle={VEHICLE}")
    token = api_token()
    check("S1-api-login", bool(token))
    # 建立 WS 订阅（游标=当前事件流末位，只收本轮增量；连接先于数据建立）
    ticket = api_post("/api/v1/auth/ws-ticket", token)["ticket"]
    after = "0-0"
    try:
        from app.core.events import EVENT_STREAM

        tail = REDIS.xrevrange(EVENT_STREAM, count=1)
        if tail:
            after = tail[0][0]
    except Exception:  # noqa: BLE001 — 游标只是优化，失败退化为全量
        pass
    ws = WsClient(f"ws://api:8000/ws/v1/monitor?ticket={ticket}&after={after}")
    log("S1", f"WS connected (realtime events, after={after})")

    # ---- 真实 Edge runtime：Config/Identity/Protocol/BridgeState/MqttClient ----
    config = Config()
    identity = Identity(config.vehicle_id)
    proto = Protocol(config.vehicle_id, identity.boot_id)
    state = BridgeState()
    mqtt = MqttClient(config, identity, proto, on_command=None, status=None, trace=None)
    mqtt.start()
    connected = False
    for _ in range(60):
        if mqtt.is_connected():
            connected = True
            break
        time.sleep(0.25)
    check("S1-edge-mqtt-connected", connected, f"boot={identity.boot_id}")
    boot = identity.boot_id
    log("S1", f"boot_id={boot}")
    # MqttClient.start 自动发布 availability + capabilities（真实 bridge 上线语义）
    time.sleep(1.5)
    # 真实 bridge 持续心跳（availability）：平台按 last_seen 清扫 OFFLINE，
    # runner 必须保持相同心跳语义，否则 S4 恢复时机器人已被平台置 OFFLINE。
    heartbeat_stop = threading.Event()

    def heartbeat_loop() -> None:
        while not heartbeat_stop.is_set():
            try:
                if mqtt.is_connected():
                    mqtt.publish(
                        proto.topic("availability"), make_availability(proto, "online"), qos=1
                    )
            except Exception:  # noqa: BLE001 — 心跳失败不终止场景
                pass
            heartbeat_stop.wait(2.0)

    threading.Thread(target=heartbeat_loop, daemon=True).start()

    provider = FakeRosProvider(state, "fake-ros:amcl_pose")

    # S2：首批 typed samples（battery 73 / smog 0.42 raw42 / thermal 28.5 / robot_status）
    t0 = now_utc()
    provider.telemetry(typed("battery", {
        "battery_percentage": 73.0, "battery_voltage": 48.2, "battery_current": -2.1,
        "battery_temperature": 31.0, "battery_capacity": 18.4,
        "battery_charge_state": 2, "battery_cycle_count": 112,
    }, t0))
    provider.telemetry(typed("smog", {"raw_value": 42, "percentage": 0.42, "alarm": False}, t0))
    provider.telemetry(typed("thermal", {"value": 28.5}, t0))
    provider.telemetry(typed("robot_status", {"control_mode": 3, "mode_str": "ROS"}, t0))
    provider.status({"mode": "MANUAL"})
    # AMCL pose：ROS stamp 与 envelope 刻意相差 ~4s（证明未混用）
    reason = provider.pose(1.0, 2.0, 0.1, ros_age_s=4.0)
    check("S2-pose-accepted", reason is None, str(reason))
    # 清除 downsample 闸（Redis 限流状态，测试控制）
    REDIS.delete(f"downsample:location:{identity.vehicle_id}")
    loc = make_location(proto, state, config)
    sensor = make_sensor(proto, state)
    status = make_status(proto, state)
    assert loc and sensor and status
    # 显式置入 envelope（make_location 的时间戳语义：envelope=现在）
    mqtt.publish(proto.topic("location"), loc, qos=1)
    mqtt.publish(proto.topic("sensor"), sensor, qos=1)
    mqtt.publish(proto.topic("status"), status, qos=1)
    # 等待 ingress 处理（必须匹配本轮 boot，避免旧 latest 抢先满足等待条件）
    deadline = time.time() + 15
    latest: dict = {}
    while time.time() < deadline:
        latest = redis_latest()
        if (
            latest.get("boot_id") == boot
            and latest.get("x") == 1.0
            and latest.get("pose_observed_at")
            and latest.get("battery_view", {}).get("value") == 73.0
        ):
            break
        time.sleep(0.5)
    check(
        "S2-ingress-processed",
        latest.get("boot_id") == boot and bool(latest.get("pose_observed_at")),
        json.dumps(latest)[:200],
    )
    observed = latest.get("pose_observed_at")
    envelope = latest.get("source_timestamp")
    check(
        "S2-observed-is-ros-stamp-not-envelope",
        bool(observed and envelope and observed != envelope),
        f"observed={observed} envelope={envelope}",
    )
    check("S2-battery-view-typed-73", latest.get("battery_view", {}).get("value") == 73.0)
    check(
        "S2-smoke-view-typed",
        latest.get("smoke_view", {}).get("value") == 0.42
        and latest.get("smoke_view", {}).get("detail", {}).get("raw_value") == 42,
    )
    check("S2-pose-provider", latest.get("pose_provider") == "amcl_pose")
    check("S2-boot-match", latest.get("boot_id") == boot)

    # DB：TelemetrySample 落库（boot/seq 对应 run）
    import psycopg
    from psycopg.rows import dict_row

    dsn = os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg://firebot_test:firebot_test@postgres:5432/firebot_test",
    ).replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(dsn) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "select boot_id, x, y from telemetry_samples where boot_id=%s order by id desc limit 1",
            (boot,),
        )
        row = cur.fetchone()
    check("S2-db-telemetry-row", bool(row) and row["x"] == 1.0, str(row))
    log("S2", f"DB row boot={row['boot_id'] if row else None}")

    # S3：同一 channel 原位更新 28.5 → 29.0（同一 WS 连接收到）
    provider.telemetry(typed("thermal", {"value": 29.0}, now_utc()))
    mqtt.publish(proto.topic("sensor"), make_sensor(proto, state), qos=1)
    got_29 = None
    deadline = time.time() + 15
    while time.time() < deadline:
        event = ws.recv_event(timeout=2.0)
        if event is None:
            continue
        data = event.get("data", {})
        if event.get("event_type") == "vehicle.sensor" and data.get("thermal", {}).get("value") == 29.0:
            got_29 = event
            break
    check("S3-same-channel-ws-update-29", got_29 is not None)

    # S4：pose 负例（缺 stamp → 云侧 fail-closed；旧 pose 不继续 LIVE）
    # edge 侧接受该样本（stamp 校验在云端合同层）；断言的是云端拒绝并清除
    reason = provider.pose(5.0, 6.0, 1.2, missing_stamp=True)
    check("S4-edge-accepts-then-cloud-rejects", reason is None)
    REDIS.delete(f"downsample:location:{VEHICLE}")
    mqtt.publish(proto.topic("location"), make_location(proto, state, config), qos=1)
    deadline = time.time() + 15
    cleared = False
    while time.time() < deadline:
        latest = redis_latest()
        if not latest.get("x") and latest.get("pose_reject_reason"):
            cleared = True
            break
        time.sleep(0.5)
    check(
        "S4-cloud-fail-closed-clears-pose",
        cleared,
        f"reject_reason={latest.get('pose_reject_reason')} x={latest.get('x')}",
    )
    console = api_get(f"/api/v1/scenes/console/{VEHICLE}", token)
    check(
        "S4-console-pose-not-live",
        console.get("pose", {}).get("state") != "LIVE",
        f"state={console.get('pose', {}).get('state')}",
    )
    # 恢复：新有效样本 → LIVE 回归可信
    provider.pose(1.0, 2.0, 0.1, ros_age_s=1.0)
    REDIS.delete(f"downsample:location:{VEHICLE}")
    mqtt.publish(proto.topic("location"), make_location(proto, state, config), qos=1)
    deadline = time.time() + 15
    recovered = False
    while time.time() < deadline:
        latest = redis_latest()
        if latest.get("x") == 1.0 and latest.get("pose_observed_at") and not latest.get("pose_reject_reason"):
            recovered = True
            break
        time.sleep(0.5)
    check("S4-valid-pose-recovers", recovered)
    console = api_get(f"/api/v1/scenes/console/{VEHICLE}", token)
    check("S4-console-pose-live-again", console.get("pose", {}).get("state") == "LIVE",
          f"state={console.get('pose', {}).get('state')}")

    # S6：seq 回退 / duplicate / boot 切换
    loc_high = make_location(proto, state, config)
    loc_high["seq"] = 9000
    mqtt.publish(proto.topic("location"), loc_high, qos=1)
    time.sleep(1.0)
    check("S6-seq-high-accepted", redis_latest().get("seq") == 9000)
    loc_low = dict(loc_high)
    loc_low["seq"] = 8999
    mqtt.publish(proto.topic("location"), loc_low, qos=1)
    time.sleep(1.0)
    check("S6-seq-rollback-rejected", redis_latest().get("seq") == 9000)
    mqtt.publish(proto.topic("location"), loc_high, qos=1)  # duplicate message_id 重放
    time.sleep(1.0)
    check("S6-duplicate-not-refresh", redis_latest().get("seq") == 9000)
    # 新 boot：旧 boot 的 pose/轨迹不得继承（second Identity/chain = 模拟 bridge 重启）
    identity2 = Identity(config.vehicle_id)
    proto2 = Protocol(config.vehicle_id, identity2.boot_id)
    state2 = BridgeState()
    mqtt2 = MqttClient(config, identity2, proto2, on_command=None, status=None, trace=None)
    mqtt2.start()
    for _ in range(60):
        if mqtt2.is_connected():
            break
        time.sleep(0.25)
    time.sleep(1.5)
    provider2 = FakeRosProvider(state2, "fake-ros:amcl_pose:gen2")
    provider2.pose(7.0, 8.0, 0.5, ros_age_s=1.0)
    REDIS.delete(f"downsample:location:{VEHICLE}")
    mqtt2.publish(proto2.topic("location"), make_location(proto2, state2, config), qos=1)
    deadline = time.time() + 15
    boot2_ok = False
    while time.time() < deadline:
        latest = redis_latest()
        if latest.get("boot_id") == identity2.boot_id and latest.get("x") == 7.0:
            boot2_ok = True
            break
        time.sleep(0.5)
    check("S6-boot-switch-new-boot-fresh", boot2_ok, f"boot={latest.get('boot_id')}")
    check("S6-multi-vehicle-isolation",
          redis_latest("R001").get("boot_id") != identity2.boot_id,
          "R001 数据不得被 R002 run 污染")
    mqtt2.loop_stop()
    mqtt2.disconnect()

    # S6/A6-07：停止上行 → pose 降级（非 LIVE）
    heartbeat_stop.set()
    mqtt.loop_stop()
    mqtt.disconnect()
    time.sleep(1.0)
    # 平台按 stale_s 降级：轮询 console pose
    deadline = time.time() + 90
    degraded = False
    while time.time() < deadline:
        console = api_get(f"/api/v1/scenes/console/{VEHICLE}", token)
        if console.get("pose", {}).get("state") not in ("LIVE", "UNVERIFIED"):
            degraded = True
            break
        time.sleep(2.0)
    check("S6-edge-stop-pose-degrades", degraded, f"state={console.get('pose', {}).get('state')}")

    # S5：LAN Fake 命令矩阵（HTTP → 真实 CommandProcessor → Fake Executor → ACK）
    run_lan_command_matrix(identity2, proto2, state2)

    ws.close()
    summary = "ALL_PASS" if not FAILURES else f"{len(FAILURES)}_FAILURES"
    log("SUMMARY", summary)
    for failure in FAILURES:
        log("FAILURE", failure)
    print(f"\nFULL_CHAIN_RESULT run_id={RUN_ID} failures={len(FAILURES)} result={summary}")
    return 0 if not FAILURES else 1


class FakePlaceholder:
    def __init__(self, delivered: bool) -> None:
        self.delivered = delivered
        self.publish_count = 0
        self.calls: list[dict] = []

    def publish_command(self, command: dict) -> bool:
        self.publish_count += 1
        self.calls.append(dict(command))
        return self.delivered


class FakeMqtt:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, payload: dict, qos: int = 1) -> None:
        assert not topic.startswith("/"), f"Fake 链路不得发布 ROS topic: {topic}"
        self.published.append((topic, dict(payload)))


def _cmd(boot: str, **over) -> dict:
    now = time.time()
    msg = {
        "schema_version": "1.3",
        "message_id": str(uuid4()),
        "type": "command",
        "vehicle_id": VEHICLE,
        "target_boot_id": boot,
        "command_id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "issued_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now)),
        "expires_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now + 60)),
        "ttl_ms": 60000,
        "priority": 1,
        "source": "FULL_CHAIN_SIM",
        "operator_id": "sim-operator",
        "cmd": "stop_motion",
        "params": {},
    }
    msg.update(over)
    return msg


def run_lan_command_matrix(identity: Identity, proto: Protocol, state: BridgeState) -> None:
    fake_mqtt = FakeMqtt()
    placeholder = FakePlaceholder(delivered=True)
    # 处理器 A：无 stub feedback（no-feedback 超时语义）
    processor_a = CommandProcessor(
        SimpleNamespace(
            bridge_stub_mode=True,
            stub_simulate_feedback=False,
            feedback_timeout_seconds=0.8,
            supported_commands=["stop_motion", "patrol"],
        ),
        state,
        identity,
        proto,
        fake_mqtt,
        placeholder,
        trace=None,
    )
    # 处理器 B：stub accepted（任务锁场景需要保持锁；no-feedback 超时会释放锁）
    processor_b = CommandProcessor(
        SimpleNamespace(
            bridge_stub_mode=True,
            stub_simulate_feedback=True,
            stub_feedback_simulation="accepted",
            feedback_timeout_seconds=5.0,
            supported_commands=["patrol"],
        ),
        state,
        identity,
        proto,
        fake_mqtt,
        placeholder,
        trace=None,
    )

    def handler(request: dict) -> dict:
        processor = processor_b if request.get("cmd") == "patrol" else processor_a
        processor.on_command(request)
        command_id = request.get("command_id")
        deadline = time.time() + 5
        while time.time() < deadline:
            for _, payload in reversed(fake_mqtt.published):
                if payload.get("type") == "command_ack" and payload.get("command_id") == command_id:
                    return {
                        "accepted": payload.get("status") == "accepted",
                        "status": payload.get("status"),
                        "reason_code": payload.get("reason_code"),
                        "simulated": True,
                        "executor": "FAKE_EXECUTOR",
                    }
            time.sleep(0.05)
        return {"accepted": False, "reason": "NO_ACK", "simulated": True}

    gateway = LocalGateway(
        SimpleNamespace(
            location_enabled=True,
            location_provider="amcl_pose",
            site_code="SITE",
            map_code="corp",
            map_version="v1",
            map_checksum="checksum-12345678",
            local_gateway_host="127.0.0.1",
            local_gateway_port=0,
            local_gateway_allow_lan_bind=False,
        ),
        state,
        VEHICLE,
        identity.boot_id,
        command_handler=handler,
    )
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]

        def post(command: dict) -> dict:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/local/v1/commands:simulate",
                data=json.dumps(command).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read())

        boot = identity.boot_id
        expired = _cmd(boot, cmd="stop_motion")
        expired["expires_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 60))
        check("S5-expired", post(expired)["reason_code"] == "COMMAND_EXPIRED")
        check("S5-unsupported", post(_cmd(boot, cmd="fly"))["reason_code"] == "COMMAND_UNSUPPORTED")
        wrong = _cmd(boot, cmd="stop_motion")
        wrong["target_boot_id"] = str(uuid4())
        check("S5-wrong-boot", post(wrong)["reason_code"] == "ROBOT_BOOT_SESSION_UNKNOWN")
        stop = _cmd(boot, cmd="stop_motion")
        first = post(stop)
        check("S5-no-feedback", first["reason_code"] == "BRIDGE_ADAPTER_NOT_CONNECTED", str(first))
        check("S5-executor-called-once", placeholder.publish_count == 1)
        replay = post(json.loads(json.dumps(stop)))
        check("S5-duplicate-replay", replay["reason_code"] == "BRIDGE_ADAPTER_NOT_CONNECTED")
        check("S5-duplicate-no-second-exec", placeholder.publish_count == 1)
        patrol1 = _cmd(boot, cmd="patrol", task_id="task-fullchain-1")
        first = post(patrol1)
        check("S5-patrol-acquire", first["accepted"] is True and first["status"] == "accepted", str(first))
        patrol2 = _cmd(boot, cmd="patrol", task_id="task-fullchain-1")
        second = post(patrol2)
        check("S5-task-lock", second["reason_code"] == "ACTIVE_TASK_CONFLICT", str(second))
        # 生产形态（无 handler）恒 CONTROL_DISABLED
        prod_gateway = LocalGateway(
            SimpleNamespace(
                location_enabled=True,
                location_provider="amcl_pose",
                site_code="SITE",
                map_code="corp",
                map_version="v1",
                map_checksum="checksum-12345678",
                local_gateway_host="127.0.0.1",
                local_gateway_port=0,
                local_gateway_allow_lan_bind=False,
            ),
            state,
            VEHICLE,
            boot,
        )
        prod_gateway.start()
        try:
            pport = prod_gateway._httpd.server_address[1]
            req = urllib.request.Request(
                f"http://127.0.0.1:{pport}/local/v1/commands:simulate",
                data=json.dumps(_cmd(boot)).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read())
            check("S5-production-disabled", body["reason"] == "CONTROL_DISABLED", str(body))
        finally:
            prod_gateway.stop()
    finally:
        gateway.stop()


if __name__ == "__main__":
    sys.exit(main())

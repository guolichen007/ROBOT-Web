#!/usr/bin/env python3
"""REPAIR-SIMULATION-R1 Phase 2｜LAN 只读网关（车端，stdlib，无 rospy 依赖）。

覆盖（R1-LAN-01..04 / A2-01..A2-08）：
  A2-05 非 loopback 恒拒（0.0.0.0/::/LAN IP/未知 hostname；旧 allow flag 无绕过作用）
  A2-01 snapshot_revision 单调递增（同 channel 原位更新/stale 清除/location 变化）
  A2-02 同一 WS 客户端收到 thermal 28.5→29.0 增量
  A2-03 channel TTL 过期收到清除事件
  A2-04 WS 协议：mask/扩展长度/close 回显/ping→pong/RSV→1002/超长帧→1009/多客户端/慢客户端清理
  A2-06/07 Fake 命令矩阵：expired/unsupported/wrong boot/no-feedback/duplicate/task-lock；
        duplicate 不重复调用 Fake Executor；绝不发布 ROS topic
  A2-08 生产 main.py 不注入 command_handler（AST 静态断言）+ 无 handler 恒 CONTROL_DISABLED
  HTTP 请求体合同：Content-Type/大小/JSON 格式 → 明确 4xx
  只读：health/snapshot/dry-run 不修改任何状态

运行：
  python3 integration/ros1/vehicle-edge/tests/test_local_gateway.py
  python -m pytest integration/ros1/vehicle-edge/tests/test_local_gateway.py -q
"""
from __future__ import annotations

import ast
import base64
import json
import os
import socket
import struct
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

TESTS_DIR = Path(__file__).resolve().parent
SRC = TESTS_DIR.parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "bridge"))

from firebot_bridge.downlink.command_receiver import CommandProcessor  # noqa: E402
from firebot_bridge.identity import Identity  # noqa: E402
from firebot_bridge.local_gateway import LocalGateway, _ws_accept_header  # noqa: E402
from firebot_bridge.protocol import Protocol  # noqa: E402
from firebot_bridge.state import BridgeState  # noqa: E402

RECV = "2026-12-03T12:00:00+00:00"


def _config(**over) -> SimpleNamespace:
    base = SimpleNamespace(
        location_enabled=False,
        location_provider="none",
        site_code="SITE",
        map_code="corp",
        map_version="v1",
        map_checksum="checksum-12345678",
        local_gateway_host="127.0.0.1",
        local_gateway_port=0,  # ephemeral
        local_gateway_allow_lan_bind=False,
    )
    for key, value in over.items():
        setattr(base, key, value)
    return base


def _thermal_sample(value: float) -> dict:
    return {
        "channel": "thermal",
        "data": {"value": value},
        "source_stamp": None,
        "frame_id": None,
        "seq": None,
        "received_at": RECV,
    }


def _http_get(base_url: str, path: str) -> tuple[int, dict]:
    with urllib.request.urlopen(base_url + path, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _post(base_url: str, path: str, body: bytes, content_type: str) -> tuple[int, dict]:
    req = urllib.request.Request(
        base_url + path, data=body, method="POST", headers={"Content-Type": content_type}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class WsTestClient:
    """极简 WS 测试客户端：握手、读 server 帧（不 mask）、发 mask 帧。"""

    def __init__(self, port: int, path: str = "/local/v1/events", timeout: float = 10.0):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        self.sock.settimeout(timeout)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            assert chunk, "握手期间连接关闭"
            head += chunk
        status_line = head.split(b"\r\n", 1)[0]
        assert b"101" in status_line, status_line
        assert _ws_accept_header(key).encode() in head, "Sec-WebSocket-Accept 不正确"
        self._buf = head.split(b"\r\n\r\n", 1)[1]

    def recv_frame(self, timeout: float = 10.0) -> tuple[int, bytes]:
        self.sock.settimeout(timeout)
        while len(self._buf) < 2:
            self._buf += self.sock.recv(4096)
        b0, b1 = self._buf[0], self._buf[1]
        assert not (b1 & 0x80), "server 帧不得 mask"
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
            self._buf += self.sock.recv(4096)
        payload = self._buf[offset:offset + length]
        self._buf = self._buf[offset + length:]
        return opcode, payload

    def send_frame(
        self,
        opcode: int,
        payload: bytes = b"",
        mask: bytes = b"\x01\x02\x03\x04",
        fin: bool = True,
    ) -> None:
        b0 = (0x80 if fin else 0) | opcode
        length = len(payload)
        if length < 126:
            header = bytes([b0, 0x80 | length])
        elif length < 65536:
            header = bytes([b0, 0x80 | 126]) + struct.pack(">H", length)
        else:
            header = bytes([b0, 0x80 | 127]) + struct.pack(">Q", length)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + body)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


# ---- A2-05：非 loopback 恒拒（旧 allow flag 无绕过作用）----


def _expect_bind_refused(config: SimpleNamespace) -> None:
    state = BridgeState()
    gateway = LocalGateway(config, state, "R002", "boot-1")
    try:
        gateway.start()
        gateway.stop()
        raise AssertionError(f"非 loopback 必须拒绝启动: host={config.local_gateway_host}")
    except RuntimeError as exc:
        assert "OAG-01" in str(exc)
    assert gateway._httpd is None


def test_non_loopback_bind_always_refused() -> None:
    for host in ("0.0.0.0", "::", "192.168.50.10", "10.0.0.7", "no-such-host.invalid"):
        for allow in (False, True):
            _expect_bind_refused(_config(local_gateway_host=host, local_gateway_allow_lan_bind=allow))


def test_loopback_binds_ok() -> None:
    for host in ("127.0.0.1", "localhost"):
        state = BridgeState()
        gateway = LocalGateway(_config(local_gateway_host=host), state, "R002", "boot-1")
        try:
            gateway.start()
            assert gateway._httpd is not None
        finally:
            gateway.stop()
    if socket.has_ipv6:
        try:
            state = BridgeState()
            gateway = LocalGateway(_config(local_gateway_host="::1"), state, "R002", "boot-1")
            try:
                gateway.start()
                assert gateway._httpd is not None
            finally:
                gateway.stop()
        except OSError:  # 平台禁用 IPv6 时跳过
            print("SKIP ::1（平台未启用 IPv6）")


# ---- A2-01：snapshot_revision 单调递增 ----


def test_snapshot_revision_increments_on_every_observable_change() -> None:
    state = BridgeState()
    r0 = state.get_snapshot_revision()
    state.set_telemetry_sample(_thermal_sample(28.5))
    r1 = state.get_snapshot_revision()
    assert r1 > r0
    state.set_telemetry_sample(_thermal_sample(29.0))  # 同 channel 原位更新
    r2 = state.get_snapshot_revision()
    assert r2 > r1
    stale = state.expire_stale_providers({"thermal": 0.001}, now=time.monotonic() + 100)
    assert stale == ["thermal"]
    r3 = state.get_snapshot_revision()
    assert r3 > r2
    assert state.accept_location_sample(
        {"position": {"x": 1.0, "y": 2.0, "theta": 0.1}, "source_seq": 5}, "s1"
    ) is None
    r4 = state.get_snapshot_revision()
    assert r4 > r3
    assert (
        state.accept_location_sample(
            {"position": {"x": 1.0, "y": 2.0, "theta": 0.1}, "source_seq": 3}, "s1"
        )
        == "SEQ_REGRESSION"
    )
    assert state.get_snapshot_revision() == r4  # 拒绝不产生变化
    state.clear_location()
    assert state.get_snapshot_revision() > r4
    r5 = state.get_snapshot_revision()
    state.set_battery(88.0)
    state.set_smoke(0.42)
    state.apply_status({"mode": "AUTO"})
    assert state.get_snapshot_revision() > r5
    r6 = state.get_snapshot_revision()
    state.clear_ros_telemetry()
    assert state.get_snapshot_revision() > r6


# ---- A2-02 / A2-03：同客户端增量 + stale 清除事件 ----


def test_ws_same_client_receives_inplace_update_and_stale_clear() -> None:
    state = BridgeState()
    gateway = LocalGateway(_config(), state, "R002", "boot-1")
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        client = WsTestClient(port)
        opcode, payload = client.recv_frame()
        assert opcode == 0x1
        first = json.loads(payload.decode("utf-8"))
        assert first["type"] == "snapshot"
        assert first["snapshot"]["vehicle_id"] == "R002"

        # 同 channel 原位更新 28.5 → 29.0（R1-LAN-01 缺陷反例）
        state.set_telemetry_sample(_thermal_sample(28.5))
        opcode, payload = client.recv_frame()
        update = json.loads(payload.decode("utf-8"))
        assert update["snapshot"]["telemetry"]["thermal"]["data"]["value"] == 28.5
        state.set_telemetry_sample(_thermal_sample(29.0))
        opcode, payload = client.recv_frame()
        update = json.loads(payload.decode("utf-8"))
        assert update["snapshot"]["telemetry"]["thermal"]["data"]["value"] == 29.0

        # stale 过期 → 同一客户端收到清除后的事件
        stale = state.expire_stale_providers({"thermal": 0.001}, now=time.monotonic() + 100)
        assert stale == ["thermal"]
        opcode, payload = client.recv_frame()
        update = json.loads(payload.decode("utf-8"))
        assert "thermal" not in update["snapshot"]["telemetry"]
        client.close()
    finally:
        gateway.stop()


# ---- A2-04：WS 协议帧 ----


def test_ws_protocol_masked_ping_pong_close_echo() -> None:
    state = BridgeState()
    gateway = LocalGateway(_config(), state, "R002", "boot-1")
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        client = WsTestClient(port)
        client.recv_frame()  # resync 丢弃
        # masked ping → 回 unmasked pong，payload 原样
        client.send_frame(0x9, b"hello")
        opcode, payload = client.recv_frame()
        assert opcode == 0xA, opcode
        assert payload == b"hello"
        # masked close(4001) → 回显 close(4001)
        client.send_frame(0x8, struct.pack(">H", 4001))
        opcode, payload = client.recv_frame()
        assert opcode == 0x8, opcode
        assert struct.unpack(">H", payload[:2])[0] == 4001
        client.close()
    finally:
        gateway.stop()


def test_ws_protocol_rsv_and_oversized_control_frames_closed() -> None:
    state = BridgeState()
    gateway = LocalGateway(_config(), state, "R002", "boot-1")
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        # RSV 置位（未协商扩展）→ close 1002
        client = WsTestClient(port)
        client.recv_frame()
        client.sock.sendall(b"\xc1\x80\x01\x02\x03\x04\x00")  # RSV1 + mask
        opcode, payload = client.recv_frame()
        assert opcode == 0x8 and struct.unpack(">H", payload[:2])[0] == 1002
        client.close()
        # 控制帧带扩展长度（>125）→ close 1002
        client = WsTestClient(port)
        client.recv_frame()
        client.send_frame(0x9, b"x" * 200)
        opcode, payload = client.recv_frame()
        assert opcode == 0x8 and struct.unpack(">H", payload[:2])[0] == 1002
        client.close()
    finally:
        gateway.stop()


def test_ws_protocol_oversized_data_frame_closed_1009() -> None:
    state = BridgeState()
    gateway = LocalGateway(_config(), state, "R002", "boot-1")
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        client = WsTestClient(port)
        client.recv_frame()
        # 声明 2 MiB 的文本帧（超过 1 MiB 上限，不发送体）→ close 1009
        huge = struct.pack(">Q", 2 * 1024 * 1024)
        client.sock.sendall(b"\x81" + bytes([0x80 | 127]) + huge + b"\x01\x02\x03\x04")
        opcode, payload = client.recv_frame()
        assert opcode == 0x8, opcode
        assert struct.unpack(">H", payload[:2])[0] == 1009
        client.close()
    finally:
        gateway.stop()


def test_ws_multiple_clients_rst_cleanup_and_slow_client_timeout() -> None:
    state = BridgeState()
    gateway = LocalGateway(_config(), state, "R002", "boot-1", ws_timeout_seconds=0.6)
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        clients = [WsTestClient(port) for _ in range(3)]
        for client in clients:
            client.recv_frame()

        # 死连接（RST）：下一次广播时被清理
        dead = WsTestClient(port)
        dead.recv_frame()
        dead.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        dead.close()  # RST
        for _ in range(3):
            state.set_telemetry_sample(_thermal_sample(30.0))
        deadline = time.time() + 6
        while time.time() < deadline and gateway.ws_client_count() != 3:
            time.sleep(0.2)
        assert gateway.ws_client_count() == 3, "RST 死连接必须被清理"

        # 慢客户端（发送超时）：确定性 monkeypatch 模拟 sendall 超时
        import firebot_bridge.local_gateway as lg_module

        original_send = lg_module._ws_send_text
        slow = WsTestClient(port)
        slow.recv_frame()
        server_slow = next(
            s for s in list(gateway._ws_clients) if s.getpeername() == slow.sock.getsockname()
        )

        def flaky_send(sock: socket.socket, text: str) -> None:
            if sock is server_slow:
                raise socket.timeout("slow client")
            return original_send(sock, text)

        lg_module._ws_send_text = flaky_send
        try:
            state.set_telemetry_sample(_thermal_sample(31.0))
            deadline = time.time() + 6
            while time.time() < deadline and gateway.ws_client_count() != 3:
                time.sleep(0.2)
            assert gateway.ws_client_count() == 3, "发送超时的慢客户端必须被清理"
        finally:
            lg_module._ws_send_text = original_send
        slow.close()

        # 健康客户端仍收到后续更新（按值排空中间帧）
        state.set_telemetry_sample(_thermal_sample(32.0))
        deadline = time.time() + 6
        update = None
        while time.time() < deadline:
            try:
                opcode, payload = clients[0].recv_frame(timeout=1.0)
            except socket.timeout:
                continue
            candidate = json.loads(payload.decode("utf-8"))
            if (
                candidate["snapshot"]["telemetry"]
                .get("thermal", {})
                .get("data", {})
                .get("value")
                == 32.0
            ):
                update = candidate
                break
        assert update is not None, "健康客户端必须收到 32.0 更新"
        for client in clients:
            client.close()
    finally:
        gateway.stop()


def test_ws_client_cap_returns_503() -> None:
    state = BridgeState()
    gateway = LocalGateway(_config(), state, "R002", "boot-1")
    gateway.max_ws_clients = 2
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        first = WsTestClient(port)
        first.recv_frame()
        second = WsTestClient(port)
        second.recv_frame()
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET /local/v1/events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(request.encode())
        sock.settimeout(5)
        head = b""
        while b"\r\n\r\n" not in head:
            head += sock.recv(4096)
        assert b"503" in head.split(b"\r\n")[0]
        sock.close()
        first.close()
        second.close()
    finally:
        gateway.stop()


# ---- A2-06/A2-07：Fake 命令矩阵（HTTP → CommandProcessor → Fake Executor → ACK）----


class FakePlaceholder:
    """Fake Executor 前端：记录调用次数与完整命令；绝不发布 ROS topic / cmd_vel。"""

    def __init__(self, delivered: bool) -> None:
        self.delivered = delivered
        self.publish_count = 0
        self.calls: list[dict] = []

    def publish_command(self, command: dict) -> bool:
        self.publish_count += 1
        self.calls.append(dict(command))
        return self.delivered


class FakeMqtt:
    """Fake MQTT publisher：记录协议 topic 发布；断言绝不发布 ROS topic。"""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, payload: dict, qos: int = 1) -> None:
        assert not topic.startswith("/"), f"Fake 链路不得发布 ROS topic: {topic}"
        self.published.append((topic, dict(payload)))


def _command(boot: str, **over) -> dict:
    now = time.time()
    msg = {
        "schema_version": "1.3",
        "message_id": str(uuid4()),
        "type": "command",
        "vehicle_id": "R002",
        "target_boot_id": boot,
        "command_id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "issued_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now)),
        "expires_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now + 60)),
        "ttl_ms": 60000,
        "priority": 1,
        "source": "LAN_SIM",
        "operator_id": "sim-operator",
        "cmd": "stop_motion",
        "params": {},
    }
    msg.update(over)
    return msg


def _cmd_config(**over) -> SimpleNamespace:
    base = SimpleNamespace(
        bridge_stub_mode=False,
        stub_simulate_feedback=True,
        stub_feedback_simulation="rejected",
        feedback_timeout_seconds=1.0,
        supported_commands=[],
    )
    for key, value in over.items():
        setattr(base, key, value)
    return base


def test_command_simulate_matrix_fake_executor_called_once() -> None:
    state = BridgeState()
    identity = Identity("R002")
    proto = Protocol("R002", identity.boot_id)
    fake_mqtt = FakeMqtt()
    placeholder = FakePlaceholder(delivered=True)
    processor = CommandProcessor(
        # 声明 stop_motion/patrol 能力（能力声明 ≠ 执行器已接）；无 ROS feedback 仍必须拒绝
        _cmd_config(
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

    def handler(request: dict) -> dict:
        """测试注入 handler：真实 CommandProcessor 状态机 + Fake MQTT + Fake Executor。"""
        processor.on_command(request)
        command_id = request.get("command_id")
        deadline = time.time() + 6
        while time.time() < deadline:
            for _, payload in reversed(fake_mqtt.published):
                if (
                    payload.get("type") == "command_ack"
                    and payload.get("command_id") == command_id
                ):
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
        _config(), state, "R002", identity.boot_id, command_handler=handler
    )
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        def post(command: dict) -> dict:
            status, body = _post(
                base,
                "/local/v1/commands:simulate",
                json.dumps(command).encode("utf-8"),
                "application/json",
            )
            assert status == 200, (status, body)
            return body

        boot = identity.boot_id

        # 1) expired → COMMAND_EXPIRED
        expired = _command(boot, cmd="stop_motion")
        expired["expires_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 60)
        )
        assert post(expired)["reason_code"] == "COMMAND_EXPIRED"

        # 2) unsupported → COMMAND_UNSUPPORTED
        assert post(_command(boot, cmd="fly"))["reason_code"] == "COMMAND_UNSUPPORTED"

        # 3) wrong boot → ROBOT_BOOT_SESSION_UNKNOWN
        wrong_boot = _command(boot, cmd="stop_motion")
        wrong_boot["target_boot_id"] = str(uuid4())
        assert post(wrong_boot)["reason_code"] == "ROBOT_BOOT_SESSION_UNKNOWN"

        # 4) no feedback → BRIDGE_ADAPTER_NOT_CONNECTED（Fake Executor 送达但无反馈）
        stop = _command(boot, cmd="stop_motion")
        assert post(stop)["reason_code"] == "BRIDGE_ADAPTER_NOT_CONNECTED"
        assert placeholder.publish_count == 1  # stop 只转发一次
        assert placeholder.calls[0]["command_id"] == stop["command_id"]

        # 5) duplicate command_id → 幂等重放，不重复调用 Fake Executor
        dup = json.loads(json.dumps(stop))
        replay = post(dup)
        assert replay["reason_code"] == "BRIDGE_ADAPTER_NOT_CONNECTED"
        assert placeholder.publish_count == 1, "duplicate 不得重复调用 Fake Executor"

        # 全部发布均为协议 topic（FakeMqtt 内已断言不发布 ROS topic）
        assert fake_mqtt.published, "命令链必须实际发布 ACK"
    finally:
        gateway.stop()


def test_task_lock_conflict_over_lan_with_stub_accepted() -> None:
    """任务锁：patrol1 stub-accepted 保持独占，patrol2 → ACTIVE_TASK_CONFLICT。

    （no-feedback 超时会释放任务锁，因此锁冲突场景必须用 accepted 状态保持锁。）
    """
    state = BridgeState()
    identity = Identity("R002")
    proto = Protocol("R002", identity.boot_id)
    fake_mqtt = FakeMqtt()
    placeholder = FakePlaceholder(delivered=True)
    processor = CommandProcessor(
        _cmd_config(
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
        processor.on_command(request)
        command_id = request.get("command_id")
        deadline = time.time() + 5
        while time.time() < deadline:
            for _, payload in reversed(fake_mqtt.published):
                if (
                    payload.get("type") == "command_ack"
                    and payload.get("command_id") == command_id
                ):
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
        _config(), state, "R002", identity.boot_id, command_handler=handler
    )
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        def post(command: dict) -> dict:
            status, body = _post(
                base,
                "/local/v1/commands:simulate",
                json.dumps(command).encode("utf-8"),
                "application/json",
            )
            assert status == 200, (status, body)
            return body

        boot = identity.boot_id
        patrol1 = _command(boot, cmd="patrol", task_id="task-lan-1")
        first = post(patrol1)
        assert first["accepted"] is True and first["status"] == "accepted"
        assert placeholder.publish_count == 1
        patrol2 = _command(boot, cmd="patrol", task_id="task-lan-1")
        second = post(patrol2)
        assert second["reason_code"] == "ACTIVE_TASK_CONFLICT", second
        assert placeholder.publish_count == 1, "conflict 不得触达 Fake Executor"
    finally:
        gateway.stop()


def test_command_simulate_disabled_without_handler() -> None:
    # 生产形态：不注入 handler → 恒 CONTROL_DISABLED（A2-08 运行时部分）
    state = BridgeState()
    gateway = LocalGateway(_config(), state, "R002", "boot-1")
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        status, body = _post(
            base,
            "/local/v1/commands:simulate",
            json.dumps(_command("boot-x", cmd="stop_motion")).encode("utf-8"),
            "application/json",
        )
        assert status == 200
        assert body == {
            "accepted": False,
            "reason": "CONTROL_DISABLED",
            "simulated": False,
            "message": (
                "No command handler injected; commands require OWNER approval (OAG-05/OAG-07)"
            ),
        }
        status, body = _post(base, "/local/v1/commands:dry-run", b"{}", "application/json")
        assert status == 200
        assert body["accepted"] is False and body["reason"] == "CONTROL_DISABLED"
    finally:
        gateway.stop()


def test_command_simulate_body_contract_4xx() -> None:
    calls: list[dict] = []
    state = BridgeState()
    gateway = LocalGateway(
        _config(), state, "R002", "boot-1", command_handler=lambda request: calls.append(request) or {"accepted": True}
    )
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        # 非 JSON Content-Type → 415
        status, body = _post(base, "/local/v1/commands:simulate", b"{}", "text/plain")
        assert status == 415 and body["reason"] == "CONTENT_TYPE_NOT_JSON"
        # 非法 JSON → 400
        status, body = _post(
            base, "/local/v1/commands:simulate", b"{not-json", "application/json"
        )
        assert status == 400 and body["reason"] == "INVALID_JSON"
        # 超过 64 KiB → 413
        status, body = _post(
            base,
            "/local/v1/commands:simulate",
            json.dumps({"pad": "x" * (70 * 1024)}).encode("utf-8"),
            "application/json",
        )
        assert status == 413 and body["reason"] == "BODY_TOO_LARGE"
        # 非 object → 400
        status, body = _post(base, "/local/v1/commands:simulate", b"[1,2]", "application/json")
        assert status == 400 and body["reason"] == "JSON_NOT_OBJECT"
        # 空 body → 400
        status, body = _post(base, "/local/v1/commands:simulate", b"", "application/json")
        assert status == 400 and body["reason"] == "EMPTY_BODY"
        assert calls == [], "合同违规不得触达 handler"
    finally:
        gateway.stop()


def test_production_main_injects_no_command_handler() -> None:
    """A2-08 静态部分：生产 main.py 构造 LocalGateway 不传 command_handler。"""
    main_path = SRC / "bridge" / "firebot_bridge" / "main.py"
    tree = ast.parse(main_path.read_text(encoding="utf-8"))
    found = False
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "LocalGateway"
        ):
            found = True
            for kw in node.keywords:
                assert kw.arg != "command_handler", "生产 main 不得注入 command_handler"
            assert len(node.args) <= 4, "生产构造仅允许 (config, state, vehicle_id, boot_id)"
    assert found, "生产 main.py 必须构造 LocalGateway（默认无 handler）"


# ---- 既有 R-11..R-15 回归（health/snapshot/dry-run/只读/404）----


def test_health_snapshot_command_disabled() -> None:
    state = BridgeState()
    state.set_telemetry_sample(
        {
            "channel": "battery",
            "data": {"battery_percentage": 86.0, "battery_voltage": 48.2},
            "source_stamp": None,
            "frame_id": None,
            "seq": None,
            "received_at": RECV,
        }
    )
    gateway = LocalGateway(_config(), state, "R002", "boot-1")
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        status, health = _http_get(base, "/local/v1/health")
        assert status == 200
        assert health["status"] == "ok"
        assert health["read_only"] is True
        assert health["command_status"] == "CONTROL_DISABLED"
        assert health["vehicle_id"] == "R002"
        assert "battery" in health["telemetry_channels"]
        assert health["snapshot_revision"] > 0
        status, snap = _http_get(base, "/local/v1/snapshot")
        assert status == 200
        assert snap["vehicle_id"] == "R002"
        assert snap["boot_id"] == "boot-1"
        assert snap["location_enabled"] is False
        assert snap["telemetry"]["battery"]["data"]["battery_percentage"] == 86.0
        # command 恒 CONTROL_DISABLED（绝不触碰执行器）
        status, body = _post(base, "/local/v1/commands:dry-run", b"{}", "application/json")
        assert status == 200
        assert body == {
            "accepted": False,
            "reason": "CONTROL_DISABLED",
            "message": "LAN gateway is read-only; commands require OWNER approval",
        }
        # 无任意 ROS proxy：未知路径 404
        status, body = _post(base, "/ros/topic?name=/cmd_vel", b"{}", "application/json")
        assert status == 404
    finally:
        gateway.stop()


def test_gateway_is_read_only_state_untouched() -> None:
    state = BridgeState()
    gateway = LocalGateway(_config(), state, "R002", "boot-1")
    gateway.start()
    try:
        port = gateway._httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        _http_get(base, "/local/v1/health")
        _http_get(base, "/local/v1/snapshot")
        _post(base, "/local/v1/commands:dry-run", b"{}", "application/json")
        _post(base, "/local/v1/commands:simulate", b"{}", "application/json")
        snap = state.telemetry_snapshot()
        assert snap["telemetry"] == {}
        assert snap["location"] is None
        assert state.location_revision == 0
    finally:
        gateway.stop()


def main() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {fn.__name__}: {exc!r}")
    print(f"\nLOCAL_GATEWAY_TEST total={len(tests)} pass={len(tests) - failed} fail={failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

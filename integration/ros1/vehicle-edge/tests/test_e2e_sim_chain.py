#!/usr/bin/env python3
"""WEB-HARDWARE-READY-02 Phase 3｜Fake ROS→Adapter→BridgeState→MQTT 模拟闭环（车端）。

真实组件、真实 broker（本地 mosquitto 测试容器，127.0.0.1，anonymous，隔离）：
  Fake ROS = 执行包 fixtures（原车消息形状，合成数据）
  Adapter  = ros_adapter 的纯映射/校验函数（真实代码路径）
  BridgeState = 真实状态机（seq/session/freshness）
  MQTT    = 真实 MqttClient + 真实 eclipse-mosquitto broker
  命令链  = 真实 CommandProcessor 状态机 + Fake Executor（placeholder/Fake feedback）

覆盖：
  E-01/E-02/E-03：fixture → canonical DTO → MQTT（schema 1.3 逐条校验）
  E-09：stale 清除不发布
  E-11..E-15：命令矩阵（expired/unsupported/wrong boot/no-feedback/duplicate/task lock/
              Fake Executor accepted→executing→completed→failed；真实执行器默认 disabled）

运行（需要 docker 或已运行的 127.0.0.1:1883 mosquitto）：
  python3 integration/ros1/vehicle-edge/tests/test_e2e_sim_chain.py
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

# 车端本地联调语义：broker 只连 127.0.0.1；password 是本地模拟值，不是真实凭据
os.environ["FIREBOT_MQTT_HOST"] = "127.0.0.1"
os.environ["FIREBOT_MQTT_PORT"] = "1883"
os.environ["FIREBOT_MQTT_TLS"] = "false"
os.environ["FIREBOT_MQTT_PASSWORD"] = "local-sim-only-not-a-real-credential"
os.environ["FIREBOT_MQTT_USERNAME"] = "R002"
os.environ["FIREBOT_VEHICLE_ID"] = "R002"
os.environ["FIREBOT_LOCATION_ENABLED"] = "true"
os.environ["FIREBOT_SITE_CODE"] = "DEMO_PARKING"
os.environ["FIREBOT_MAP_CODE"] = "corp"
os.environ["FIREBOT_MAP_VERSION"] = "r2-1"
os.environ["FIREBOT_MAP_CHECKSUM"] = "corp-checksum"
os.environ["FIREBOT_LOCATION_PROVIDER"] = "amcl_pose"

TESTS_DIR = Path(__file__).resolve().parent
SRC = TESTS_DIR.parent
ROOT = SRC.parent.parent.parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "bridge"))
sys.path.insert(0, str(ROOT))

import paho.mqtt.client as mqtt  # noqa: E402
from firebot_bridge.config import Config  # noqa: E402
from firebot_bridge.downlink.command_receiver import CommandProcessor  # noqa: E402
from firebot_bridge.identity import Identity  # noqa: E402
from firebot_bridge.mqtt_client import MqttClient  # noqa: E402
from firebot_bridge.protocol import Protocol  # noqa: E402
from firebot_bridge.ros_adapter import (  # noqa: E402
    PROVIDER_AMCL,
    build_battery_sample,
    build_robot_status_sample,
    build_smog_sample,
    build_thermal_sample,
    validate_pose_sample,
)
from firebot_bridge.state import BridgeState  # noqa: E402
from firebot_bridge.uplink.location import make_location  # noqa: E402
from firebot_bridge.uplink.sensor import make_sensor  # noqa: E402
from firebot_bridge.uplink.status import make_status  # noqa: E402

FIXTURES = TESTS_DIR / "fixtures" / "r002_pack"
SCHEMA_13 = json.loads(
    (ROOT / "packages/protocol-schemas/firebot-message-1.3.schema.json").read_text(
        encoding="utf-8"
    )
)

BROKER = ("127.0.0.1", 1883)


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def ensure_broker() -> None:
    if _port_open(*BROKER):
        return
    result = subprocess.run(
        [
            "docker", "run", "-d", "--rm", "--name", "firebot-p3-mqtt",
            "-p", "127.0.0.1:1883:1883", "eclipse-mosquitto:2.1.2-alpine",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"broker 启动失败: {result.stderr[-300:]}"
    for _ in range(30):
        if _port_open(*BROKER):
            return
        time.sleep(1)
    raise RuntimeError("mosquitto 30s 内未就绪")


class Capture:
    """独立 paho 客户端：订阅 robot/R002/#，收集上行与 ACK。"""

    def __init__(self, topics: list[str]) -> None:
        self.messages: list[tuple[str, dict]] = []
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.on_message = self._on_message
        self.client.connect(BROKER[0], BROKER[1], keepalive=30)
        self.client.loop_start()
        for topic in topics:
            self.client.subscribe(topic, qos=1)

    def _on_message(self, client, userdata, message) -> None:
        try:
            payload = json.loads(message.payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        with self._cond:
            self.messages.append((message.topic, payload))
            self._cond.notify_all()

    def wait(self, msg_type: str, after: int = 0, timeout: float = 10.0) -> dict:
        deadline = time.time() + timeout
        with self._cond:
            while time.time() < deadline:
                candidates = [p for _, p in self.messages if p.get("type") == msg_type]
                if len(candidates) > after:
                    return candidates[after]
                self._cond.wait(0.2)
        raise AssertionError(f"{msg_type} 未在 {timeout}s 内到达（共 {len(self.messages)} 条）")

    def wait_ack(self, command_id: str, timeout: float = 8.0) -> dict:
        deadline = time.time() + timeout
        with self._cond:
            while time.time() < deadline:
                for _, p in self.messages:
                    if p.get("type") == "command_ack" and p.get("command_id") == command_id:
                        return p
                self._cond.wait(0.2)
        raise AssertionError(f"command_ack({command_id}) 未在 {timeout}s 内到达")

    def wait_task(self, task_id: str, after: int = 0, timeout: float = 8.0) -> dict:
        deadline = time.time() + timeout
        with self._cond:
            while time.time() < deadline:
                candidates = [
                    p for _, p in self.messages
                    if p.get("type") == "task_status" and p.get("task_id") == task_id
                ]
                if len(candidates) > after:
                    return candidates[after]
                self._cond.wait(0.2)
        raise AssertionError(f"task_status({task_id}) 未在 {timeout}s 内到达")

    def count(self, msg_type: str) -> int:
        with self._lock:
            return sum(1 for _, p in self.messages if p.get("type") == msg_type)

    def stop(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()


def _chain() -> tuple[Config, Identity, Protocol, BridgeState, MqttClient]:
    config = Config()
    identity = Identity(config.vehicle_id)
    proto = Protocol(config.vehicle_id, identity.boot_id)
    state = BridgeState()
    mqtt = MqttClient(config, identity, proto, on_command=None, status=None, trace=None)
    mqtt.start()
    for _ in range(50):
        if mqtt.is_connected():
            return config, identity, proto, state, mqtt
        time.sleep(0.2)
    raise AssertionError("bridge MQTT 未连上 broker")


def _feed_fixtures(state: BridgeState, session: str) -> None:
    """Fake ROS → Adapter（真实映射函数）→ BridgeState（真实状态机）。"""
    amcl = json.loads((FIXTURES / "amcl_pose_low_covariance.json").read_text(encoding="utf-8"))
    stamp = amcl["header"]["stamp"]
    raw = {
        "provider": PROVIDER_AMCL,
        "frame_id": amcl["header"]["frame_id"],
        "stamp": stamp,
        "seq": amcl["header"]["seq"],
        "position": amcl["pose"]["pose"]["position"],
        "orientation": amcl["pose"]["pose"]["orientation"],
        "covariance_xy": max(amcl["pose"]["covariance"][0], amcl["pose"]["covariance"][7]),
        "bridge_received_at": "2026-12-03T12:00:00+00:00",
    }
    sample, reason = validate_pose_sample(raw, {"expected_frame": "map", "now": time.time()})
    assert reason is None, reason
    assert state.accept_location_sample(sample, session) is None

    battery = json.loads((FIXTURES / "battery_info.json").read_text(encoding="utf-8"))
    state.set_telemetry_sample(
        build_battery_sample(battery["message"], "2026-12-03T12:00:00+00:00")
    )
    smog = json.loads((FIXTURES / "smog_status.json").read_text(encoding="utf-8"))
    state.set_telemetry_sample(
        build_smog_sample(smog["message"], "2026-12-03T12:00:00+00:00")
    )
    thermal = json.loads((FIXTURES / "thermal_max_temp.json").read_text(encoding="utf-8"))
    state.set_telemetry_sample(
        build_thermal_sample(thermal["message"], "2026-12-03T12:00:00+00:00")
    )
    robot = json.loads((FIXTURES / "robot_status.json").read_text(encoding="utf-8"))
    state.set_telemetry_sample(
        build_robot_status_sample(robot["message"], "2026-12-03T12:00:00+00:00")
    )


def test_e2e_positive_chain_over_real_broker() -> None:
    ensure_broker()
    capture = Capture(["robot/R002/#"])
    config, identity, proto, state, mqtt = _chain()
    try:
        # bridge 上线即有 availability + capabilities
        avail = capture.wait("availability")
        assert avail["vehicle_id"] == "R002"
        assert avail["state"] == "online"
        caps = capture.wait("capabilities")
        assert caps["supported_commands"] == []  # 真实执行器默认 disabled（E-15）
        # Fake ROS → Adapter → BridgeState
        _feed_fixtures(state, f"gen0:{PROVIDER_AMCL}")
        # → MQTT（真实上行）
        location_msg = make_location(proto, state, config)
        sensor_msg = make_sensor(proto, state)
        status_msg = make_status(proto, state)
        assert location_msg and sensor_msg and status_msg
        from jsonschema import Draft202012Validator, FormatChecker

        validator = Draft202012Validator(SCHEMA_13, format_checker=FormatChecker())
        validator.validate(location_msg)
        validator.validate(sensor_msg)
        validator.validate(status_msg)
        mqtt.publish(proto.topic("location"), location_msg, qos=0)
        mqtt.publish(proto.topic("sensor"), sensor_msg, qos=0)
        mqtt.publish(proto.topic("status"), status_msg, qos=1)
        # broker 上的逐字段核验（E-02/E-03）
        loc = capture.wait("location")
        assert loc["position"]["x"] == 1.3 and loc["position"]["y"] == 2.45
        assert loc["frame_id"] == "map"
        assert loc["provider"] == "amcl_pose"
        assert loc["ros_observed_at"] != loc["timestamp"]  # 时间语义分离
        assert loc["map_code"] == "corp" and loc["map_checksum"] == "corp-checksum"
        sensor = capture.wait("sensor")
        assert sensor["battery_info"]["battery_percentage"] == 86.0
        assert sensor["battery_info"]["battery_cycle_count"] == 112
        assert sensor["battery_info"]["source_stamp"] is None
        assert sensor["smog_status"]["raw_value"] == 42
        assert "estop_active" not in sensor["robot_status"]
        assert sensor["thermal"]["value"] == 28.5
        status = capture.wait("status")
        assert status["battery"] == 86.0
        assert "estop_active" not in status  # 无真实源不伪造
    finally:
        mqtt.loop_stop()
        mqtt.disconnect()
        capture.stop()


def test_e2e_negative_wrong_frame_and_stale_publish_nothing() -> None:
    ensure_broker()
    capture = Capture(["robot/R002/#"])
    config, identity, proto, state, mqtt = _chain()
    try:
        capture.wait("availability")
        # wrong frame：样本被拒 → 清除 canonical → 不发布
        raw = {
            "provider": PROVIDER_AMCL,
            "frame_id": "odom",
            "stamp": {"secs": int(time.time()) - 1, "nsecs": 0},
            "seq": 1,
            "position": {"x": 1.0, "y": 2.0, "z": 0.0},
            "orientation": {"x": 0.0, "y": 0.0, "z": 0.0749297, "w": 0.9971888},
            "covariance_xy": 0.01,
        }
        sample, reason = validate_pose_sample(
            raw, {"expected_frame": "map", "now": time.time()}
        )
        assert sample is None and reason == "WRONG_FRAME"
        state.clear_location()
        assert make_location(proto, state, config) is None
        # 有效样本 → 发布后过期 → 过期不重发旧位置
        good = {
            **raw,
            "frame_id": "map",
            "stamp": {"secs": int(time.time()) - 1, "nsecs": 0},
        }
        sample, reason = validate_pose_sample(
            good, {"expected_frame": "map", "now": time.time()}
        )
        assert reason is None
        state.accept_location_sample(sample, "gen0:amcl_pose")
        msg = make_location(proto, state, config)
        assert msg is not None
        mqtt.publish(proto.topic("location"), msg, qos=0)
        capture.wait("location")
        assert state.expire_stale_location(0.5, time.monotonic() + 1.0) is True
        assert make_location(proto, state, config) is None  # stale 清除后不续命
        time.sleep(1.5)
        assert capture.count("location") == 1  # 过期后没有新 location 上线
    finally:
        mqtt.loop_stop()
        mqtt.disconnect()
        capture.stop()


def test_e2e_seq_rollback_and_provider_switch_over_broker() -> None:
    ensure_broker()
    capture = Capture(["robot/R002/#"])
    config, identity, proto, state, mqtt = _chain()
    try:
        capture.wait("availability")
        base = {
            "provider": PROVIDER_AMCL,
            "frame_id": "map",
            "stamp": {"secs": int(time.time()) - 1, "nsecs": 0},
            "position": {"x": 1.0, "y": 2.0, "z": 0.0},
            "orientation": {"x": 0.0, "y": 0.0, "z": 0.0749297, "w": 0.9971888},
            "covariance_xy": 0.01,
        }
        s1, _ = validate_pose_sample(
            {**base, "seq": 100}, {"expected_frame": "map", "now": time.time()}
        )
        state.accept_location_sample(s1, "gen0:amcl_pose")
        mqtt.publish(proto.topic("location"), make_location(proto, state, config), qos=0)
        capture.wait("location")
        # seq rollback：拒绝且不发布
        s_roll, _ = validate_pose_sample(
            {**base, "seq": 90}, {"expected_frame": "map", "now": time.time()}
        )
        assert state.accept_location_sample(s_roll, "gen0:amcl_pose") == "SEQ_REGRESSION"
        # provider switch（session 变化）：旧样本失效，新 Provider 样本才发布
        carto_raw = {
            "provider": "cartographer_tracked_pose",
            "frame_id": "map",
            "stamp": {"secs": int(time.time()) - 1, "nsecs": 0},
            "seq": 1,
            "position": {"x": 1.25, "y": 2.4, "z": 0.0},
            "orientation": {"x": 0.0, "y": 0.0, "z": 0.0749297, "w": 0.9971888},
        }
        s2, _ = validate_pose_sample(carto_raw, {"expected_frame": "map", "now": time.time()})
        assert state.accept_location_sample(s2, "gen1:cartographer_tracked_pose") is None
        msg = make_location(proto, state, config)
        assert msg is not None and msg["provider"] == "cartographer_tracked_pose"
        mqtt.publish(proto.topic("location"), msg, qos=0)
        second = capture.wait("location", after=1)
        assert second["provider"] == "cartographer_tracked_pose"
    finally:
        mqtt.loop_stop()
        mqtt.disconnect()
        capture.stop()


class FakePlaceholder:
    """Fake Executor 前端：不发布任何真实 ROS topic，只模拟送达与否。"""

    def __init__(self, delivered: bool) -> None:
        self.delivered = delivered
        self.publish_count = 0

    def publish_command(self, command: dict) -> bool:
        self.publish_count += 1
        return self.delivered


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
        "source": "SIM_E2E",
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


def test_e2e_command_matrix_over_real_broker() -> None:
    ensure_broker()
    capture = Capture(["robot/R002/#"])
    config, identity, proto, state, mqtt = _chain()
    try:
        capture.wait("availability")
        placeholder = FakePlaceholder(delivered=True)
        processor = CommandProcessor(
            # 声明 stop_motion/patrol 能力（能力声明 ≠ 执行器已接）；无 ROS feedback 仍必须拒绝
            _cmd_config(supported_commands=["stop_motion", "patrol"]),
            state, identity, proto, mqtt, placeholder, trace=None,
        )
        mqtt.on_command = processor.on_command
        boot = identity.boot_id

        # 1) expired → COMMAND_EXPIRED
        expired = _command(boot, cmd="stop_motion")
        expired["expires_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 60)
        )
        mqtt.client.publish(proto.topic("command"), json.dumps(expired), qos=1)
        ack = capture.wait_ack(expired["command_id"])
        assert ack["status"] == "rejected" and ack["reason_code"] == "COMMAND_EXPIRED"

        # 2) unsupported → COMMAND_UNSUPPORTED（生产模式 supported_commands=[]）
        unsupported = _command(boot, cmd="fly")
        mqtt.client.publish(proto.topic("command"), json.dumps(unsupported), qos=1)
        ack = capture.wait_ack(unsupported["command_id"])
        assert ack["status"] == "rejected" and ack["reason_code"] == "COMMAND_UNSUPPORTED"

        # 3) wrong boot → ROBOT_BOOT_SESSION_UNKNOWN
        wrong_boot = _command(boot, cmd="stop_motion")
        wrong_boot["target_boot_id"] = str(uuid4())
        mqtt.client.publish(proto.topic("command"), json.dumps(wrong_boot), qos=1)
        ack = capture.wait_ack(wrong_boot["command_id"])
        assert ack["status"] == "rejected"
        assert ack["reason_code"] == "ROBOT_BOOT_SESSION_UNKNOWN"

        # 4) 生产 executor disabled（无 ROS feedback）：送达但无反馈 → 超时 rejected
        stop = _command(boot, cmd="stop_motion")
        mqtt.client.publish(proto.topic("command"), json.dumps(stop), qos=1)
        ack = capture.wait_ack(stop["command_id"], timeout=8)
        assert ack["status"] == "rejected"
        assert ack["reason_code"] == "BRIDGE_ADAPTER_NOT_CONNECTED"
        assert placeholder.publish_count == 1  # stop 只转发一次

        # 5) duplicate command_id → 幂等重放，不重复执行（E-13）
        dup = json.loads(json.dumps(stop))
        mqtt.client.publish(proto.topic("command"), json.dumps(dup), qos=1)
        time.sleep(1.5)
        with capture._cond:
            acks = [
                p for _, p in capture.messages
                if p.get("type") == "command_ack" and p.get("command_id") == stop["command_id"]
            ]
        assert len(acks) == 2, f"期望重放 1 次，实际 {len(acks)}"
        assert acks[1]["reason_code"] == "BRIDGE_ADAPTER_NOT_CONNECTED"
        assert placeholder.publish_count == 1  # 重放不重复转发

        # 6) task lock：第一个 patrol 占用，第二个 → ACTIVE_TASK_CONFLICT
        patrol1 = _command(boot, cmd="patrol", task_id="task-sim-1")
        patrol2 = _command(boot, cmd="patrol", task_id="task-sim-1")
        mqtt.client.publish(proto.topic("command"), json.dumps(patrol1), qos=1)
        time.sleep(0.5)  # 让 bridge 处理 patrol1 并占锁
        mqtt.client.publish(proto.topic("command"), json.dumps(patrol2), qos=1)
        ack = capture.wait_ack(patrol2["command_id"])
        assert ack["status"] == "rejected" and ack["reason_code"] == "ACTIVE_TASK_CONFLICT"
    finally:
        mqtt.loop_stop()
        mqtt.disconnect()
        capture.stop()


def test_fake_executor_lifecycle_through_real_state_machine() -> None:
    """Fake Executor：no feedback / accepted / executing / completed / failed（真实状态机）。"""
    ensure_broker()
    capture = Capture(["robot/R002/#"])
    config, identity, proto, state, mqtt = _chain()
    try:
        capture.wait("availability")
        # 长反馈超时：由本测试手动驱动 Fake feedback（真实状态机路径）
        processor = CommandProcessor(
            _cmd_config(
                bridge_stub_mode=True,
                stub_simulate_feedback=False,
                feedback_timeout_seconds=30.0,
            ),
            state, identity, proto, mqtt, FakePlaceholder(delivered=True), trace=None,
        )
        mqtt.on_command = processor.on_command
        boot = identity.boot_id
        patrol = _command(boot, cmd="patrol", task_id="task-sim-2")
        mqtt.client.publish(proto.topic("command"), json.dumps(patrol), qos=1)
        time.sleep(1.0)
        # 无 feedback 绝不 accepted（E-12）
        with capture._cond:
            acks = [
                p for _, p in capture.messages
                if p.get("type") == "command_ack" and p.get("command_id") == patrol["command_id"]
            ]
        assert acks == []
        # Fake Executor feedback：ACCEPTED → EXECUTING → COMPLETED
        processor.on_feedback(
            {"command_id": patrol["command_id"], "task_id": "task-sim-2", "state": "ACCEPTED"}
        )
        ack = capture.wait_ack(patrol["command_id"])
        assert ack["status"] == "accepted"
        ts = capture.wait_task("task-sim-2", after=0)
        assert ts["status"] == "accepted" and ts["progress"] == 0
        processor.on_feedback(
            {"command_id": patrol["command_id"], "task_id": "task-sim-2",
             "state": "EXECUTING", "phase": "NAVIGATING", "progress": 35}
        )
        ts = capture.wait_task("task-sim-2", after=1)
        assert ts["status"] == "executing" and ts["progress"] == 35
        processor.on_feedback(
            {"command_id": patrol["command_id"], "task_id": "task-sim-2",
             "state": "COMPLETED", "phase": "DONE", "progress": 100}
        )
        ts = capture.wait_task("task-sim-2", after=2)
        assert ts["status"] == "completed" and ts["progress"] == 100
        # failed 路径（LOCALIZATION_LOST）
        patrol_f = _command(boot, cmd="patrol", task_id="task-sim-3")
        mqtt.client.publish(proto.topic("command"), json.dumps(patrol_f), qos=1)
        time.sleep(0.5)
        processor.on_feedback(
            {"command_id": patrol_f["command_id"], "task_id": "task-sim-3", "state": "ACCEPTED"}
        )
        capture.wait_ack(patrol_f["command_id"])
        processor.on_feedback(
            {"command_id": patrol_f["command_id"], "task_id": "task-sim-3",
             "state": "FAILED", "phase": "LOCALIZATION_LOST", "progress": None,
             "reason_code": "LOCALIZATION_LOST"}
        )
        ts = capture.wait_task("task-sim-3", after=1)
        assert ts["status"] == "failed"
        assert ts["failure_code"] == "LOCALIZATION_LOST"
    finally:
        mqtt.loop_stop()
        mqtt.disconnect()
        capture.stop()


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
    print(f"\nE2E_SIM_CHAIN_TEST total={len(tests)} pass={len(tests) - failed} fail={failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

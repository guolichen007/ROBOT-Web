"""WEB-HARDWARE-READY-02 Phase 3｜云端模拟 E2E（ingress.process 真实代码路径）。

消息源自执行包 fixtures 的原车形状（Fake ROS→Adapter→BridgeState 已在车端 E2E 覆盖），
这里覆盖 MQTT→Ingress→Redis/DB→REST/WS：
  E-03..E-08：canonical location/sensor/status → Redis latest、DB 行、realtime event、WS
  E-09/retained：retained status 丢弃（旧事实不覆盖新事实）
  E-10：A→B→A 车辆隔离
  E-13/E-14：duplicate message_id / out-of-order seq / ended boot session 拒绝
  E-15：capabilities 空 → executor disabled
  TASK：车端自报 needs_review 被 schema 拒绝；真实 completed 流转成功（NEEDS_REVIEW 不等于成功）
"""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from app.core.events import get_redis
from app.db.models import (
    Robot,
    RobotCapability,
    SensorSample,
    Task,
    TaskEvent,
    TelemetrySample,
    User,
)
from app.db.session import SessionLocal
from app.main import app
from fastapi.testclient import TestClient
from jsonschema import ValidationError
from sqlalchemy import select

from services.protocol import validate_message

ROOT = Path(__file__).resolve().parents[3]


def _ingress():
    spec = importlib.util.spec_from_file_location(
        "firebot_r2_sim_e2e_ingress", ROOT / "services/mqtt-ingress/main.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


INGRESS = _ingress()


def _base(boot: str, msg_type: str, seq: int, vehicle: str = "R002", **extra) -> dict:
    msg = {
        "schema_version": "1.3",
        "message_id": str(uuid4()),
        "type": msg_type,
        "vehicle_id": vehicle,
        "boot_id": boot,
        "timestamp": datetime.now(UTC).isoformat(),
        "seq": seq,
    }
    msg.update(extra)
    return msg


def _publish(topic: str, msg: dict) -> None:
    INGRESS.process(topic, json.dumps(msg).encode("utf-8"))


def _establish(vehicle: str, boot: str, seq: int = 0) -> None:
    _publish(
        f"robot/{vehicle}/availability",
        _base(boot, "availability", seq, vehicle=vehicle, state="online"),
    )


def _location(boot: str, seq: int, vehicle: str = "R002", **over) -> dict:
    # x/y/theta 覆盖必须作用于 position（ingress 读取 msg["position"]）
    position = {
        "x": over.pop("x", 1.0),
        "y": over.pop("y", 2.0),
        "theta": over.pop("theta", 0.1),
    }
    msg = _base(
        boot,
        "location",
        seq,
        vehicle=vehicle,
        position=position,
        site_code="DEMO_PARKING",
        map_code="corp",
        map_version="r2-1",
        map_checksum="corp-checksum",
        frame_id="map",
        localization_status="OK",
    )
    msg.update(over)
    return msg


def _latest(vehicle: str) -> dict:
    return json.loads(get_redis().get(f"robot:{vehicle}:latest") or "{}")


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as value:
        result = value.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "Firebot-CI-Only-2026!"},
        )
        assert result.status_code == 200, result.text
        value.headers["Authorization"] = "Bearer " + result.json()["access_token"]
        yield value


@pytest.fixture(autouse=True)
def _restore_robots_after_test():
    """测试卫生：location 上行会按上报 map_code 刷新 robot.current_map_id（找不到即置 None），
    影响依赖 legacy 地图状态的后续测试（如 console_map）。每个用例后恢复 R001/R002 现场。"""
    with SessionLocal() as db:
        before = {
            r.vehicle_id: {
                "current_map_id": r.current_map_id,
                "boot_id": r.boot_id,
                "online_state": r.online_state,
                "battery": r.battery,
            }
            for r in db.scalars(select(Robot).where(Robot.vehicle_id.in_(["R001", "R002"]))).all()
        }
    yield
    with SessionLocal.begin() as db:
        for robot in db.scalars(select(Robot).where(Robot.vehicle_id.in_(["R001", "R002"]))).all():
            snap = before.get(robot.vehicle_id)
            if snap is None:
                continue
            robot.current_map_id = snap["current_map_id"]
            robot.boot_id = snap["boot_id"]
            robot.online_state = snap["online_state"]
            robot.battery = snap["battery"]
    get_redis().delete("robot:R002:latest")
    get_redis().delete("robot:R001:latest")


def test_full_chain_location_sensor_status_to_redis_db_ws(client) -> None:
    get_redis().delete("robot:R002:latest")
    # 先取事件流末位 ID 作为 WS after 游标（避免历史事件把流裁剪到 0-0 之外触发 resync）
    from app.core.events import EVENT_STREAM

    last_id = get_redis().xrevrange(EVENT_STREAM, count=1)
    after = last_id[0][0] if last_id else "0-0"
    ticket = client.post("/api/v1/auth/ws-ticket").json()["ticket"]
    socket = client.websocket_connect(f"/ws/v1/monitor?ticket={ticket}&after={after}")
    socket.__enter__()
    try:
        boot = str(uuid4())
        _establish("R002", boot)
        ros_obs = datetime.now(UTC) - timedelta(seconds=1)
        # downsample 闸是 Redis 限流状态（1 次/秒/车）：同进程内前序测试可能刚写入样本，
        # 导致本用例 location 不落 TelemetrySample。测试直接清除该 Redis 状态（产品行为不变）。
        with SessionLocal() as db:
            _robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        if _robot:
            get_redis().delete(f"downsample:location:{_robot.id}")
        # location（带 ROS 观测时间与 bridge 接收时间）
        _publish(
            "robot/R002/location",
            _location(
                boot,
                10,
                provider="amcl_pose",
                ros_observed_at=ros_obs.isoformat(),
                bridge_received_at=(datetime.now(UTC) - timedelta(milliseconds=500)).isoformat(),
            ),
        )
        latest = _latest("R002")
        assert latest["x"] == 1.0 and latest["y"] == 2.0 and latest["theta"] == 0.1
        assert latest["pose_observed_at"] == ros_obs.isoformat()
        assert latest["pose_provider"] == "amcl_pose"
        assert latest["localization_status"] == "OK"
        with SessionLocal() as db:
            row = db.scalar(
                select(TelemetrySample).where(
                    TelemetrySample.robot_id == latest["robot_id"],
                    TelemetrySample.boot_id == boot,
                )
            )
            assert row is not None and row.x == 1.0 and row.boot_id == boot
        # sensor（结构化 typed 样本）
        _publish(
            "robot/R002/sensor",
            _base(
                boot,
                "sensor",
                11,
                battery_info={
                    "battery_percentage": 86.0,
                    "battery_voltage": 48.2,
                    "battery_current": -2.1,
                    "battery_temperature": 31.0,
                    "battery_capacity": 18.4,
                    "battery_charge_state": 2,
                    "battery_cycle_count": 112,
                    "source_stamp": None,
                    "received_at": datetime.now(UTC).isoformat(),
                },
                smog_status={
                    "raw_value": 42,
                    "percentage": 0.42,
                    "alarm": False,
                    "source_stamp": ros_obs.isoformat(),
                    "received_at": datetime.now(UTC).isoformat(),
                },
                thermal={
                    "value": 28.5,
                    "source_stamp": None,
                    "received_at": datetime.now(UTC).isoformat(),
                },
                robot_status={
                    "control_mode": 3,
                    "mode_str": "ROS",
                    "source_stamp": ros_obs.isoformat(),
                    "received_at": datetime.now(UTC).isoformat(),
                },
            ),
        )
        latest = _latest("R002")
        assert latest["battery_info"]["battery_cycle_count"] == 112
        assert latest["smog_status"]["alarm"] is False
        assert latest["thermal"]["value"] == 28.5
        assert "estop_active" not in latest["robot_status"]
        with SessionLocal() as db:
            sensor = db.scalar(
                select(SensorSample).where(
                    SensorSample.robot_id == latest["robot_id"],
                    SensorSample.boot_id == boot,
                )
            )
            assert sensor is not None
            assert sensor.payload_json["battery_info"]["battery_voltage"] == 48.2
        # status → mode 投影
        _publish(
            "robot/R002/status",
            _base(boot, "status", 12, mode="MANUAL", battery=86.0),
        )
        latest = _latest("R002")
        assert latest["mode"] == "MANUAL" and latest["battery"] == 86.0
        # WS：vehicle.location event 已进入 realtime 流（连接先于发布建立，游标=发布前末位）
        seen = set()
        for _ in range(200):
            event = socket.receive_json()
            seen.add(event.get("event_type"))
            if event.get("event_type") == "vehicle.location":
                assert event["data"]["pose_provider"] == "amcl_pose"
                break
        else:
            pytest.fail(f"WS 未收到 vehicle.location（已见 {sorted(seen)}）")
    finally:
        # 任何断言失败也必须关闭 WS 上下文，避免 TestClient 会话收尾挂起
        socket.__exit__(None, None, None)


def test_duplicate_seq_and_ended_boot_rejected() -> None:
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    _establish("R002", boot)
    msg = _location(boot, 20)
    _publish("robot/R002/location", msg)
    assert _latest("R002")["seq"] == 20
    # duplicate message_id（QoS1 重放）→ 丢弃
    _publish("robot/R002/location", msg)
    assert _latest("R002")["seq"] == 20
    # out-of-order seq → 丢弃
    _publish("robot/R002/location", _location(boot, 15))
    assert _latest("R002")["seq"] == 20
    # 新 boot 建立 → 旧 boot 样本被拒（ended session）
    boot2 = str(uuid4())
    _establish("R002", boot2, seq=1)
    old = _location(boot, 21)
    _publish("robot/R002/location", old)
    latest = _latest("R002")
    assert latest["boot_id"] == boot2
    assert latest["seq"] != 21  # 旧 boot 样本未入栈
    # retained status 旧事实丢弃
    retained = _base(boot2, "status", 5, mode="ESTOP")
    INGRESS.process("robot/R002/status", json.dumps(retained).encode("utf-8"), retain=True)
    assert "mode" not in _latest("R002") or _latest("R002").get("mode") != "ESTOP"


def test_a_b_a_vehicle_isolation() -> None:
    get_redis().delete("robot:R002:latest")
    get_redis().delete("robot:R001:latest")
    boot_a = str(uuid4())
    boot_b = str(uuid4())
    _establish("R002", boot_a)
    _establish("R001", boot_b)
    _publish("robot/R002/location", _location(boot_a, 30, x=1.0, y=1.0))
    _publish("robot/R001/location", _location(boot_b, 30, vehicle="R001", x=9.0, y=9.0))
    assert _latest("R002")["x"] == 1.0
    assert _latest("R001")["x"] == 9.0
    # A 再次上报：B 不受影响
    _publish("robot/R002/location", _location(boot_a, 31, x=2.0, y=2.0))
    assert _latest("R002")["x"] == 2.0
    assert _latest("R001")["x"] == 9.0
    assert _latest("R001")["pose_boot_id"] == boot_b


def test_capabilities_empty_executor_disabled() -> None:
    boot = str(uuid4())
    _establish("R002", boot)
    _publish(
        "robot/R002/capabilities",
        _base(
            boot,
            "capabilities",
            2,
            protocol_version="1.3.0",
            supported_commands=[],
            sensors=[],
            media=[],
        ),
    )
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        capability = db.get(RobotCapability, robot.id)
        assert capability is not None
        assert capability.supported_commands_json == []  # 真实执行器默认 disabled
        assert capability.sensors_json == []


def test_vehicle_claimed_needs_review_rejected_and_task_lifecycle() -> None:
    boot = str(uuid4())
    _establish("R002", boot)
    # 车端自报 needs_review：schema 1.3 不允许（平台不接受车辆自证终态，NEEDS_REVIEW 由平台判定）
    with pytest.raises(ValidationError):
        validate_message(
            _base(
                boot,
                "task_status",
                5,
                task_id=str(uuid4()),
                status="needs_review",
                phase="WAITING_FOR_REVIEW",
                progress=0,
            )
        )
    # 真实任务生命周期：accepted → executing → completed（真实 DB 流转）
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        user = db.scalar(select(User).order_by(User.id))
        task = Task(
            task_code=f"SIM-E2E-{uuid4().hex[:10]}",
            robot_id=robot.id,
            type="PATROL",
            status="CREATED",
            phase="CREATED",
            progress=0,
            map_id_snapshot="map-x",
            map_version_snapshot="v1",
            semantic_revision_snapshot=1,
            created_by=user.id,
        )
        db.add(task)
        db.flush()
        task_id = task.id
    for seq, (status, phase, progress) in enumerate(
        (("accepted", "QUEUED", 0), ("executing", "NAVIGATING", 35), ("completed", "DONE", 100)),
        start=6,
    ):
        _publish(
            "robot/R002/task_status",
            _base(
                boot,
                "task_status",
                seq,
                task_id=task_id,
                status=status,
                phase=phase,
                progress=progress,
            ),
        )
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.status == "SUCCEEDED" and task.phase == "DONE"
        assert task.progress == 100
        assert task.completed_at is not None
        events = db.scalars(
            select(TaskEvent).where(TaskEvent.task_id == task_id).order_by(TaskEvent.created_at)
        ).all()
        assert [e.status for e in events] == ["ACCEPTED", "EXECUTING", "SUCCEEDED"]

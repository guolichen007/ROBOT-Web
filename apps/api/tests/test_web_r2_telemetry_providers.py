"""WEB-HARDWARE-READY-02 Phase 2｜ingress typed telemetry 结构化投影（R-04..R-09 云端侧）。

- battery_info（无 Header）：Redis latest 七字段 + channel last_source_timestamp=None（不伪造）
- smog_status / robot_status / thermal / odom_sample / map_meta / path_meta：latest 投影 + 独立通道
- 缺 Provider：不填 0/false（latest 不出现对应键）
"""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.core.events import get_redis
from app.db.models import Robot, RobotDataChannel
from app.db.session import SessionLocal
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[3]


def _ingress():
    spec = importlib.util.spec_from_file_location(
        "firebot_r2_telemetry_ingress", ROOT / "services/mqtt-ingress/main.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sensor(boot: str, **over) -> dict:
    msg = {"message_id": str(uuid4()), "boot_id": boot, "seq": 3}
    msg.update(over)
    return msg


def _latest() -> dict:
    return json.loads(get_redis().get("robot:R002:latest") or "{}")


def _channel(name: str):
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        return db.scalar(
            select(RobotDataChannel).where(
                RobotDataChannel.robot_id == robot.id,
                RobotDataChannel.channel == name,
            )
        )


def test_battery_info_no_header_channel_has_no_source_stamp() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    received = datetime.now(UTC)
    envelope = received - timedelta(seconds=1)
    msg = _sensor(
        boot,
        battery_info={
            "battery_percentage": 86.0,
            "battery_voltage": 48.2,
            "battery_current": -2.1,
            "battery_temperature": 31.0,
            "battery_capacity": 18.4,
            "battery_charge_state": 2,
            "battery_cycle_count": 112,
            "source_stamp": None,
            "received_at": received.isoformat(),
        },
    )
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_sensor(db, robot, msg, envelope, received, "CANONICAL_MQTT")
    latest = _latest()
    assert latest["battery_info"]["battery_percentage"] == 86.0
    assert latest["battery_info"]["battery_cycle_count"] == 112
    assert latest["battery_info"]["source_stamp"] is None
    channel = _channel("battery")
    assert channel.support_state == "CONNECTED"
    assert channel.last_source_timestamp is None  # 无 Header：绝不伪造 source stamp
    assert channel.last_received_at == received


def test_smog_robot_status_thermal_projection() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    received = datetime.now(UTC)
    envelope = received - timedelta(seconds=1)
    stamp = (received - timedelta(milliseconds=40)).isoformat()
    msg = _sensor(
        boot,
        smog_status={
            "raw_value": 42,
            "percentage": 0.42,
            "alarm": False,
            "source_stamp": stamp,
            "received_at": received.isoformat(),
        },
        robot_status={
            "control_mode": 3,
            "mode_str": "ROS",
            "odom_x": 0.42,
            "odom_y": 0.03,
            "source_stamp": stamp,
            "received_at": received.isoformat(),
        },
        thermal={"value": 28.5, "source_stamp": None, "received_at": received.isoformat()},
    )
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_sensor(db, robot, msg, envelope, received, "CANONICAL_MQTT")
    latest = _latest()
    assert latest["smog_status"]["raw_value"] == 42
    assert latest["smog_status"]["alarm"] is False
    assert latest["robot_status"]["mode_str"] == "ROS"
    assert "estop_active" not in latest["robot_status"]  # 不推断
    assert latest["thermal"]["value"] == 28.5
    smoke_channel = _channel("smoke")
    assert smoke_channel.last_source_timestamp is not None
    assert abs((received - smoke_channel.last_source_timestamp).total_seconds() - 1.0) < 1.0
    thermal_channel = _channel("thermal")
    assert thermal_channel.support_state == "CONNECTED"
    assert thermal_channel.last_source_timestamp is None
    assert _channel("robot_status").support_state == "CONNECTED"


def test_missing_provider_leaves_no_fabricated_keys() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    now = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_sensor(db, robot, _sensor(boot, smoke=0.1), now, now, "CANONICAL_MQTT")
    latest = _latest()
    for key in (
        "battery_info",
        "smog_status",
        "thermal",
        "robot_status",
        "odom_sample",
        "map_meta",
        "path_meta",
    ):
        assert key not in latest, key  # 缺 Provider：不填 0/false/空对象

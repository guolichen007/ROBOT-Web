#!/usr/bin/env python3
"""WEB-HARDWARE-READY-02 Phase 2｜原车 ROS typed providers（车端，无 rospy 依赖）。

覆盖（R-01..R-10 车端侧）：
  BatteryInfo 七字段逐值映射；无 Header → source_stamp=None（receive-time-only）
  SmogStatus raw/percentage/alarm + header stamp/frame/seq
  Thermal Float32 receive-time-only
  RobotStatus 只映射真实字段；不含 estop_active，绝不推断
  odom 只诊断、不冒充 map pose；map/path 元信息
  state：独立 freshness、独立 TTL stale 清除、child 丢失清理（clear_ros_telemetry）
  make_sensor：结构化样本与 LAN snapshot 同 DTO；schema 1.3 校验通过
  缺 Provider=无样本（不填 0/false）

运行：
  python3 integration/ros1/vehicle-edge/tests/test_typed_providers.py
  python -m pytest integration/ros1/vehicle-edge/tests/test_typed_providers.py -q
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SRC = TESTS_DIR.parent
ROOT = SRC.parent.parent.parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "bridge"))
sys.path.insert(0, str(ROOT))

from firebot_bridge.protocol import Protocol  # noqa: E402
from firebot_bridge.ros_adapter import (  # noqa: E402
    BATTERY_FIELDS,
    ROBOT_STATUS_FIELDS,
    build_battery_sample,
    build_map_meta_sample,
    build_odom_sample,
    build_path_meta_sample,
    build_robot_status_sample,
    build_smog_sample,
    build_thermal_sample,
)
from firebot_bridge.state import BridgeState  # noqa: E402
from firebot_bridge.uplink.sensor import make_sensor  # noqa: E402
from firebot_bridge.uplink.snapshot import make_snapshot  # noqa: E402

RECV = "2026-12-03T12:00:00+00:00"
HEADER = {
    "stamp": {"secs": 1796263200, "nsecs": 40000000},
    "frame_id": "smog_sensor",
    "seq": 404,
}

BATTERY_MSG = {
    "battery_percentage": 86.0,
    "battery_voltage": 48.2,
    "battery_current": -2.1,
    "battery_temperature": 31.0,
    "battery_capacity": 18.4,
    "battery_charge_state": 2,
    "battery_cycle_count": 112,
}

ROBOT_STATUS_MSG = {
    "header": {
        "stamp": {"secs": 1796263200, "nsecs": 50000000},
        "frame_id": "base_footprint",
        "seq": 505,
    },
    "control_mode": 3,
    "mode_str": "ROS",
    "odom_x": 0.42,
    "odom_y": 0.03,
    "odom_yaw": 0.04,
    "odom_vx": 0.12,
    "odom_vy": 0.01,
    "odom_wz": 0.02,
    "cmd_vx": 0.1,
    "cmd_vy": 0.0,
    "cmd_wz": 0.0,
}


def test_battery_seven_fields_mapped_no_header() -> None:
    sample = build_battery_sample(BATTERY_MSG, RECV)
    assert sample["channel"] == "battery"
    for field in BATTERY_FIELDS:
        assert sample["data"][field] == BATTERY_MSG[field], field
    assert len(sample["data"]) == 7  # 逐字段合同：不多不少
    assert sample["source_stamp"] is None  # 无 Header：只记录 receive time
    assert sample["received_at"] == RECV


def test_smog_status_fields_and_header() -> None:
    sample = build_smog_sample(
        {"header": HEADER, "raw_value": 42, "percentage": 0.42, "alarm": False}, RECV
    )
    assert sample["channel"] == "smog"
    assert sample["data"] == {"raw_value": 42, "percentage": 0.42, "alarm": False}
    assert sample["source_stamp"] is not None  # 有 Header：保留 source stamp
    assert sample["frame_id"] == "smog_sensor"
    assert sample["seq"] == 404
    # 无 Header：不伪造 source stamp
    sample2 = build_smog_sample({"raw_value": 1, "percentage": 0.01, "alarm": True}, RECV)
    assert sample2["source_stamp"] is None


def test_thermal_float32_receive_time_only() -> None:
    sample = build_thermal_sample({"data": 28.5}, RECV)
    assert sample["channel"] == "thermal"
    assert sample["data"] == {"value": 28.5}
    assert sample["source_stamp"] is None


def test_robot_status_real_fields_only_no_estop() -> None:
    sample = build_robot_status_sample(ROBOT_STATUS_MSG, RECV)
    assert sample["channel"] == "robot_status"
    for field in ROBOT_STATUS_FIELDS:
        assert sample["data"][field] == ROBOT_STATUS_MSG[field], field
    # 消息类型不含 estop_active：不推断、不填 false
    assert "estop_active" not in sample["data"]
    assert sample["frame_id"] == "base_footprint"
    assert sample["source_stamp"] is not None


def test_odom_map_path_meta() -> None:
    odom = build_odom_sample(
        {"header": HEADER, "linear": 0.12, "angular": 0.02}, RECV
    )
    assert odom["channel"] == "odom"
    assert odom["data"] == {"linear": 0.12, "angular": 0.02}
    map_meta = build_map_meta_sample(
        {"header": HEADER, "resolution": 0.05, "width": 800, "height": 600}, RECV
    )
    assert map_meta["data"] == {"resolution": 0.05, "width": 800, "height": 600}
    path = build_path_meta_sample({"header": HEADER, "pose_count": 120}, RECV)
    assert path["data"] == {"pose_count": 120}


def test_state_telemetry_samples_and_freshness() -> None:
    state = BridgeState()
    assert state.set_telemetry_sample(build_battery_sample(BATTERY_MSG, RECV)) is False
    assert state.last_battery == 86.0  # 百分比同步 legacy 数值字段
    assert state.set_telemetry_sample(
        build_smog_sample(
            {"header": HEADER, "raw_value": 1, "percentage": 0.5, "alarm": False}, RECV
        )
    ) is False
    assert state.last_smoke == 0.5
    snap = state.telemetry_snapshot()
    assert set(snap["telemetry"].keys()) == {"battery", "smog"}
    # 独立 TTL：仅 thermal 过期，battery 保留
    state.set_telemetry_sample(build_thermal_sample({"data": 28.5}, RECV))
    now = time.monotonic()
    stale = state.expire_stale_providers(
        {"battery": 100.0, "smog": 100.0, "thermal": 1.0}, now + 2.0
    )
    assert stale == ["thermal"]
    assert "thermal" not in state.telemetry_snapshot()["telemetry"]
    assert "battery" in state.telemetry_snapshot()["telemetry"]
    # TTL<=0 = 未启用，不清理
    assert state.expire_stale_providers({"battery": 0.0}, now + 1000.0) == []
    # recovered：stale 后新样本
    assert state.set_telemetry_sample(build_thermal_sample({"data": 29.0}, RECV)) is True


def test_clear_ros_telemetry_clears_typed_samples() -> None:
    state = BridgeState()
    state.set_telemetry_sample(build_battery_sample(BATTERY_MSG, RECV))
    state.set_telemetry_sample(build_robot_status_sample(ROBOT_STATUS_MSG, RECV))
    state.clear_ros_telemetry()  # child/ROS master 丢失清理
    snap = state.telemetry_snapshot()
    assert snap["telemetry"] == {}
    assert snap["battery"] is None
    assert snap["mode"] is None


def test_make_sensor_structured_schema_valid_and_shared_dto() -> None:
    from uuid import uuid4

    state = BridgeState()
    state.set_telemetry_sample(build_battery_sample(BATTERY_MSG, RECV))
    state.set_telemetry_sample(
        build_smog_sample(
            {"header": HEADER, "raw_value": 42, "percentage": 0.42, "alarm": False}, RECV
        )
    )
    state.set_telemetry_sample(build_thermal_sample({"data": 28.5}, RECV))
    state.set_telemetry_sample(build_robot_status_sample(ROBOT_STATUS_MSG, RECV))
    msg = make_sensor(Protocol("R002", str(uuid4())), state)
    assert msg is not None
    assert msg["smoke"] == 0.42
    assert msg["battery_info"]["battery_percentage"] == 86.0
    assert msg["battery_info"]["source_stamp"] is None
    assert msg["battery_info"]["received_at"] == RECV
    assert msg["smog_status"]["raw_value"] == 42
    assert msg["thermal"] == {"value": 28.5, "source_stamp": None, "received_at": RECV}
    assert "estop_active" not in msg["robot_status"]
    # schema 1.3 校验（结构合同）
    from jsonschema import Draft202012Validator, FormatChecker

    schema = json.loads(
        (ROOT / "packages/protocol-schemas/firebot-message-1.3.schema.json").read_text(
            encoding="utf-8"
        )
    )
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(msg)
    # LAN snapshot 与 cloud DTO 同源：同一份样本 dict
    from types import SimpleNamespace

    snap = make_snapshot(
        state,
        SimpleNamespace(
            location_enabled=False,
            location_provider="none",
            site_code="S",
            map_code="c",
            map_version="v",
            map_checksum="checksum-12345678",
        ),
        "R002",
        "boot-1",
    )
    assert snap["telemetry"]["battery"]["data"] == BATTERY_MSG
    assert snap["telemetry"]["battery"]["source_stamp"] is None
    assert msg["battery_info"]["battery_voltage"] == snap["telemetry"]["battery"]["data"][
        "battery_voltage"
    ]


def test_make_sensor_nothing_present_returns_none() -> None:
    from uuid import uuid4

    # 缺 Provider=不发布（不填 0/false）
    assert make_sensor(Protocol("R002", str(uuid4())), BridgeState()) is None


def test_schema_13_sensor_typed_only_valid() -> None:
    import uuid

    from jsonschema import Draft202012Validator, FormatChecker

    # 只含 battery_info 的 sensor 也合法（anyOf 已扩展结构化字段）
    schema = json.loads(
        (ROOT / "packages/protocol-schemas/firebot-message-1.3.schema.json").read_text(
            encoding="utf-8"
        )
    )
    msg = {
        "schema_version": "1.3",
        "message_id": str(uuid.uuid4()),
        "type": "sensor",
        "vehicle_id": "R002",
        "boot_id": str(uuid.uuid4()),
        "timestamp": RECV,
        "seq": 1,
        "battery_info": {
            "battery_percentage": 86.0,
            "source_stamp": None,
            "received_at": RECV,
        },
    }
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(msg)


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
    print(f"\nTYPED_PROVIDERS_TEST total={len(tests)} pass={len(tests) - failed} fail={failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

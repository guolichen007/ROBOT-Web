from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from services.protocol import validate_message


@pytest.mark.parametrize(
    "cmd",
    [
        "start_vehicle",
        "shutdown_vehicle",
        "patrol_start",
        "patrol_resume",
        "navigate_slot",
        "return_home",
        "fire_shield_open",
        "fire_shield_close",
        "fire_shield_stop",
        "voice_speak",
        "voice_stop",
        "chassis_mode",
        "mechanism_regs",
    ],
)
def test_schema_13_accepts_canonical_vehicle_actions(cmd: str) -> None:
    now = datetime.now(UTC)
    payload = {
        "schema_version": "1.3",
        "message_id": str(uuid4()),
        "type": "command",
        "vehicle_id": "firebot-vehicle-02",
        "target_boot_id": str(uuid4()),
        "command_id": f"cmd-{uuid4().hex[:8]}",
        "correlation_id": str(uuid4()),
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=30)).isoformat(),
        "ttl_ms": 30000,
        "priority": 60,
        "source": "WEB",
        "operator_id": "admin-1",
        "cmd": cmd,
        "params": {},
    }
    validate_message(payload)


def test_schema_13_accepts_command_ack_and_sensor_robot_status() -> None:
    now = datetime.now(UTC).isoformat()
    ack = {
        "schema_version": "1.3",
        "message_id": str(uuid4()),
        "type": "command_ack",
        "vehicle_id": "firebot-vehicle-02",
        "boot_id": str(uuid4()),
        "timestamp": now,
        "seq": 100001,
        "command_id": "cmd-123",
        "status": "accepted",
        "reason_code": None,
        "reason": "DISPATCHED_TO_R002",
    }
    validate_message(ack)

    sensor = {
        "schema_version": "1.3",
        "message_id": str(uuid4()),
        "type": "sensor",
        "vehicle_id": "firebot-vehicle-02",
        "boot_id": str(uuid4()),
        "timestamp": now,
        "seq": 100002,
        "robot_status": {
            "rosbridge_connected": True,
            "chassis_mode": 3,
            "wheel_faults": [0, 0, 0, 0, 0, 0, 0, 0],
            "io_inputs_4x404": 0,
        },
    }
    validate_message(sensor)

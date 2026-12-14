"""Canonical chassis-to-cloud telemetry schema & 50-vehicle adaptive throttling."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

SCHEMA_VERSION = "1.2"

# Matches autocar-2-release/web_nav/config.js Modbus registers
WHEEL_FAULT_REGS: dict[str, int] = {
    "FL_drive": 0x0144,
    "FR_drive": 0x0145,
    "RL_drive": 0x0146,
    "RR_drive": 0x0147,
    "FL_steer": 0x0148,
    "FR_steer": 0x0149,
    "RL_steer": 0x014A,
    "RR_steer": 0x014B,
}

LIMIT_IO_BITS: dict[str, int] = {
    "lift_lower": 0x0001,
    "lift_upper": 0x0002,
    "door_closed": 0x0010,
    "door_open": 0x0020,
    "winch_retract": 0x0040,
    "winch_extend": 0x0080,
    "boom_rear": 0x4000,
    "boom_front": 0x8000,
}


@dataclass
class ChassisSnapshot:
    vehicle_id: str
    boot_id: str
    seq: int
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    chassis_mode: str = "UNKNOWN"  # AUTO | MANUAL | UNKNOWN
    avoidance_mode: str | None = None  # AUTO_AVOID | OBSTACLE_STOP | None
    estop_active: bool | None = None
    battery: dict[str, Any] = field(default_factory=dict)
    thermal: dict[str, Any] = field(default_factory=dict)
    smog: dict[str, Any] = field(default_factory=dict)
    wheel_faults: dict[str, int] = field(default_factory=dict)
    wheel_speeds: dict[str, float] = field(default_factory=dict)
    limit_io_mask: int | None = None
    host: dict[str, Any] = field(default_factory=dict)
    programs: dict[str, bool] = field(default_factory=dict)

    def to_mqtt_payload(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "message_id": str(uuid4()),
            "type": "chassis",
            "vehicle_id": self.vehicle_id,
            "boot_id": self.boot_id,
            "seq": self.seq,
            "timestamp": self.timestamp,
            "chassis_mode": self.chassis_mode,
            "avoidance_mode": self.avoidance_mode,
            "estop_active": self.estop_active,
            "battery": dict(self.battery),
            "thermal": dict(self.thermal),
            "smog": dict(self.smog),
            "wheel_faults": dict(self.wheel_faults),
            "wheel_speeds": dict(self.wheel_speeds),
            "limit_io_mask": self.limit_io_mask,
            "host": dict(self.host),
            "programs": dict(self.programs),
        }


def decode_limit_switches(mask: int | None) -> dict[str, bool]:
    if mask is None:
        return {}
    return {name: bool(mask & bit) for name, bit in LIMIT_IO_BITS.items()}


def active_wheel_faults(wheel_faults: dict[str, Any] | None) -> dict[str, Any]:
    if not wheel_faults:
        return {}
    return {
        k: v for k, v in wheel_faults.items() if v not in (0, None, "0", "0x0000", False)
    }


def validate_chassis_payload(payload: dict[str, Any], expected_vehicle_id: str) -> dict[str, Any]:
    """Validate and sanitize an incoming robot/{vehicle_id}/chassis MQTT payload."""
    if not isinstance(payload, dict):
        raise ValueError("chassis payload must be an object")
    if payload.get("type") != "chassis":
        raise ValueError("type must be 'chassis'")
    if payload.get("vehicle_id") != expected_vehicle_id:
        raise ValueError("vehicle_id mismatch with MQTT topic")
    seq = payload.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ValueError("seq must be a non-negative integer")
    boot_id = str(payload.get("boot_id") or "").strip()
    if not boot_id:
        raise ValueError("boot_id is required")
    mode = str(payload.get("chassis_mode") or "UNKNOWN").upper()
    if mode not in {"AUTO", "MANUAL", "UNKNOWN"}:
        mode = "UNKNOWN"
    out = dict(payload)
    out["chassis_mode"] = mode
    return out


class AdaptivePublishGate:
    """Deadband & tiered rate gate keeping 50 vehicles under ~1.2 Mbps total MQTT traffic.

    - Moving pose: up to 5 Hz (min_interval=0.2s) when displaced >= 0.05 m or yaw >= 0.03 rad.
    - Stationary pose: 0.5 Hz (idle_interval=2.0s).
    - Chassis hardware snapshot: every 2.0s, or immediately on fault/alarm/mode transition.
    """

    def __init__(
        self,
        *,
        moving_pose_interval_s: float = 0.2,
        idle_pose_interval_s: float = 2.0,
        chassis_interval_s: float = 2.0,
    ) -> None:
        self.moving_pose_interval_s = moving_pose_interval_s
        self.idle_pose_interval_s = idle_pose_interval_s
        self.chassis_interval_s = chassis_interval_s
        self._last_pose: tuple[float, float, float, float] | None = None
        self._last_chassis_at: float = 0.0
        self._last_chassis_sig: tuple[Any, ...] | None = None

    def should_publish_pose(self, x: float, y: float, yaw: float, now_s: float) -> bool:
        if self._last_pose is None:
            self._last_pose = (x, y, yaw, now_s)
            return True
        lx, ly, lyaw, lt = self._last_pose
        dt = now_s - lt
        dist = math.hypot(x - lx, y - ly)
        dyaw = abs(math.atan2(math.sin(yaw - lyaw), math.cos(yaw - lyaw)))
        moved = dist >= 0.05 or dyaw >= 0.03
        min_dt = self.moving_pose_interval_s if moved else self.idle_pose_interval_s
        if dt >= min_dt:
            self._last_pose = (x, y, yaw, now_s)
            return True
        return False

    def should_publish_chassis(self, snapshot: ChassisSnapshot, now_s: float) -> bool:
        sig = (
            snapshot.chassis_mode,
            snapshot.avoidance_mode,
            snapshot.estop_active,
            snapshot.limit_io_mask,
            bool(snapshot.smog.get("alarm")),
            tuple(sorted(active_wheel_faults(snapshot.wheel_faults).items())),
        )
        urgent_change = self._last_chassis_sig is not None and sig != self._last_chassis_sig
        if urgent_change or (now_s - self._last_chassis_at) >= self.chassis_interval_s:
            self._last_chassis_at = now_s
            self._last_chassis_sig = sig
            return True
        return False

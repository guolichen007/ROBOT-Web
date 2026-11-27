"""WEB-R2 pose provenance in the realtime projection (mqtt-ingress handle_location).

server_received_at / source_timestamp are shared by every uplink kind (sensor, odom, status), so
they say nothing about the age of the POSE. The location handler stamps pose-specific keys that
teach and the console map rely on; a later sensor sample must not refresh them.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.core.events import get_redis
from app.db.models import Robot
from app.db.session import SessionLocal
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[3]


def _ingress():
    spec = importlib.util.spec_from_file_location(
        "firebot_r2_pose_ingress", ROOT / "services/mqtt-ingress/main.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _location(boot: str) -> dict:
    return {
        "message_id": str(uuid4()),
        "position": {"x": 28.854, "y": -0.197483, "theta": -0.0451},
        "site_code": "DEMO_PARKING",
        "map_code": "corp",
        "map_version": "r2-1",
        "map_checksum": "corp-checksum",
        "frame_id": "map",
        "localization_status": "OK",
        "boot_id": boot,
        "seq": 7,
    }


def _latest() -> dict:
    return json.loads(get_redis().get("robot:R002:latest") or "{}")


def test_location_stamps_pose_provenance_and_sensor_does_not_refresh_it():
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    observed = datetime.now(UTC) - timedelta(seconds=1)
    received = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_location(db, robot, _location(boot), observed, received, source_kind="MOCK")
    latest = _latest()
    assert latest["pose_observed_at"] == observed.isoformat()
    assert latest["pose_received_at"] == received.isoformat()
    assert latest["pose_boot_id"] == boot
    assert latest["pose_source"] == "MOCK:location"
    later = received + timedelta(seconds=30)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_sensor(
            db,
            robot,
            {"smoke": 0.1, "boot_id": boot, "seq": 8},
            later,
            later,
            "MOCK",
        )
    latest = _latest()
    assert latest["server_received_at"] == later.isoformat()  # link freshness moves on ...
    assert latest["pose_received_at"] == received.isoformat()  # ... the pose age does not


def test_unverified_map_pose_drops_coordinates_and_provenance():
    ingress = _ingress()
    boot = str(uuid4())
    now = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_location(db, robot, _location(boot), now, now, source_kind="MOCK")
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_location(
            db, robot, _location(boot), now, now, map_contract_verified=False, source_kind="ROS"
        )
    latest = _latest()
    for key in ("x", "y", "pose_received_at", "pose_observed_at", "pose_boot_id", "pose_source"):
        assert key not in latest, key

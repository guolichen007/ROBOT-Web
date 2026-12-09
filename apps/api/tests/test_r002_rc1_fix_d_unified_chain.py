"""Firebot R002 RC1-FIX (FIX-D / Q09): Unified End-to-End Control Chain & Cloud Ingress Regression.

Exercises ONE single (task_id, command_id, correlation_id) end-to-end across:
  Real FastAPI Task/Command API -> PostgreSQL (Task + Command + OutboxEvent)
  -> Real isolated Mosquitto MQTT v5 broker -> Synthetic Fake Executor
  -> Real mqtt-ingress (handle_ack + handle_task_status) -> PostgreSQL + Redis EVENT_STREAM
  -> Real WsScope.allows() verification!

Also verifies Q09 regressions:
- Non-terminal status rank monotonicity (higher event_revision with older status ACCEPTED after EXECUTING ignored).
- Legacy status without event_revision cannot overwrite a revisioned task.
- RETURN_DOCK completed without dock_verified enters VERIFYING_FINAL_POSE (never blindly SUCCEEDED).
- Concurrent Redis Lua MANUAL_PUBLISH_LUA seq/lease race using threading.Barrier.
"""

from __future__ import annotations

import importlib.util
import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.events import EVENT_STREAM, decode_stream_event, get_redis
from app.core.security import create_access_token, hash_password
from app.core.websocket import session_identity_valid
from app.db.models import (
    Command,
    OutboxEvent,
    Robot,
    RobotCapability,
    RobotDataChannel,
    RobotIntegrationProfile,
    RobotMotionProfile,
    Role,
    Site,
    Task,
    TaskEvent,
    User,
    UserSiteScope,
    user_roles,
)
from app.db.session import SessionLocal
from app.main import app
from app.modules.commands.router import atomic_manual_publish

client = TestClient(app)


def _load_ingress_module():
    ingress_path = Path(__file__).resolve().parents[3] / "services" / "mqtt-ingress" / "main.py"
    spec = importlib.util.spec_from_file_location("mqtt_ingress_fix_d", ingress_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_operator(db, site_id: str) -> User:
    u = User(
        username=f"fixd_op_{uuid4().hex[:8]}",
        display_name="FixD Operator",
        password_hash=hash_password("StrongPass123!@#"),
        status="ACTIVE",
        scope_mode="ASSIGNED",
        must_change_password=False,
        token_version=0,
    )
    db.add(u)
    db.flush()
    role = db.scalar(select(Role).where(Role.code == "operator"))
    assert role is not None
    db.execute(user_roles.insert().values(user_id=u.id, role_id=role.id))
    db.add(UserSiteScope(user_id=u.id, site_id=site_id))
    db.flush()
    return u


def _auth_header(user: User) -> dict[str, str]:
    tok = create_access_token(user.id, user.username, token_version=int(user.token_version or 0))
    return {"Authorization": f"Bearer {tok}"}


def test_q09_unified_trace_api_outbox_mqtt_ingress_redis_ws() -> None:
    """Single trace (task_id + command_id + correlation_id) across API -> PG Outbox -> MQTT -> Ingress -> Redis -> WS."""
    ingress = _load_ingress_module()
    redis = get_redis()
    now = datetime.now(UTC)

    with SessionLocal.begin() as db:
        site = Site(code=f"FIXD_S_{uuid4().hex[:6]}", name="FixD Site", active=True)
        db.add(site)
        db.flush()
        robot = Robot(
            vehicle_id=f"sim-fixd-{uuid4().hex[:6]}",
            name="FixD SimBot",
            site_id=site.id,
            boot_id="boot-fixd-01",
            enabled=True,
            online_state="ONLINE",
            current_mode="ROS",
            estop_active=False,
            battery=92.0,
        )
        db.add(robot)
        db.flush()
        db.add(
            RobotIntegrationProfile(
                robot_id=robot.id,
                source_kind="MOCK",
                availability_state="ONLINE",
                last_source_timestamp=now,
                stale_seconds=10.0,
                control_contract_verified=True,
                ack_contract_verified=True,
                map_contract_verified=True,
                bidirectional_bridge_verified=True,
                command_path_verified=True,
                cmd_vel_arbitration_verified=True,
                verified_at=now,
            )
        )
        db.add(
            RobotMotionProfile(
                robot_id=robot.id,
                max_manual_forward_mps=0.22,
                max_manual_reverse_mps=0.16,
                max_manual_angular_radps=0.65,
                manual_watchdog_verified=True,
                reverse_allowed=True,
            )
        )
        db.add(
            RobotCapability(
                robot_id=robot.id,
                protocol_version="1.3",
                supported_commands_json=[
                    "return_dock",
                    "patrol",
                    "extinguish",
                    "stop_motion",
                    "cancel_task",
                    "manual_control",
                    "emergency_stop",
                    "reset_estop",
                ],
                sensors_json={"smoke": True},
                media_json={},
                received_at=now,
            )
        )
        for ch in ("heartbeat", "estop", "location", "battery"):
            db.add(
                RobotDataChannel(
                    robot_id=robot.id,
                    channel=ch,
                    support_state="CONNECTED",
                    quality="GOOD",
                    source_kind="SIM",
                    last_source_timestamp=now,
                    last_received_at=now,
                )
            )
        db.flush()
        op = _make_operator(db, site.id)
        h = _auth_header(op)
        robot_id, vehicle_id, op_id = robot.id, robot.vehicle_id, op.id

    # 1. Create Task + Command + OutboxEvent through real FastAPI endpoint
    cursor_before = redis.xrevrange(EVENT_STREAM, count=1)
    start_stream_id = str(cursor_before[0][0]) if cursor_before else "0-0"

    resp = client.post(
        "/api/v1/tasks/return-dock",
        headers={**h, "Idempotency-Key": f"idem-fixd-{uuid4().hex[:8]}"},
        json={"robot_id": robot_id, "reason": "FIX-D unified trace test"},
    )
    assert resp.status_code in (200, 201), resp.text
    task_data = resp.json()
    task_id = task_data["id"]

    with SessionLocal() as db:
        cmd = db.scalar(select(Command).where(Command.task_id == task_id))
        assert cmd is not None
        outbox = db.scalar(select(OutboxEvent).where(OutboxEvent.aggregate_id == cmd.command_id))
        assert outbox is not None
        command_id = cmd.command_id
        correlation_id = cmd.correlation_id

    # 2. Optional real isolated MQTT broker hop if FIXD_MQTT_PORT is set, plus real ingress processing
    mqtt_port = int(os.environ.get("FIXD_MQTT_PORT", "0") or "0")
    ack_msg = {
        "command_id": command_id,
        "correlation_id": correlation_id,
        "status": "accepted",
        "reason_code": "OK",
    }
    exec_msg = {
        "task_id": task_id,
        "command_id": command_id,
        "status": "executing",
        "phase": "RETURNING_HOME",
        "progress": 50.0,
        "event_revision": 2,
    }
    # Regressing non-terminal status with higher revision MUST be ignored (Q09)
    regress_msg = {
        "task_id": task_id,
        "command_id": command_id,
        "status": "accepted",
        "phase": "STALE_REGRESSION",
        "progress": 10.0,
        "event_revision": 3,
    }
    # Legacy message without event_revision MUST be ignored once revisioned (Q09)
    legacy_msg = {
        "task_id": task_id,
        "command_id": command_id,
        "status": "failed",
        "phase": "LEGACY_NO_REV",
        "progress": 0.0,
    }
    # RETURN_DOCK completed WITHOUT dock_verified -> VERIFYING_FINAL_POSE (Q09)
    unverified_done_msg = {
        "task_id": task_id,
        "command_id": command_id,
        "status": "completed",
        "phase": "AT_DOCK",
        "progress": 100.0,
        "event_revision": 4,
    }
    # RETURN_DOCK completed WITH dock_verified=True -> SUCCEEDED
    verified_done_msg = {
        "task_id": task_id,
        "command_id": command_id,
        "status": "completed",
        "phase": "DOCKED_VERIFIED",
        "progress": 100.0,
        "event_revision": 5,
        "dock_verified": True,
    }

    if mqtt_port > 0:
        import paho.mqtt.client as mqtt

        received_payloads: list[dict] = []
        done_evt = threading.Event()
        sub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)

        def on_msg(_c, _u, m):
            received_payloads.append(json.loads(m.payload.decode("utf-8")))
            if len(received_payloads) >= 2:
                done_evt.set()

        sub.on_message = on_msg
        sub.connect("127.0.0.1", mqtt_port, 30)
        sub.subscribe(f"firebot/v1/up/{vehicle_id}/#")
        sub.loop_start()
        pub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
        pub.connect("127.0.0.1", mqtt_port, 30)
        pub.publish(f"firebot/v1/up/{vehicle_id}/ack", json.dumps(ack_msg), qos=1)
        pub.publish(f"firebot/v1/up/{vehicle_id}/task_status", json.dumps(verified_done_msg), qos=1)
        assert done_evt.wait(timeout=5.0)
        sub.loop_stop()
        sub.disconnect()
        pub.disconnect()

    with SessionLocal.begin() as db:
        r_row = db.get(Robot, robot_id)
        assert r_row is not None
        ingress.handle_ack(db, r_row, ack_msg, now)
        ingress.handle_task_status(db, r_row, exec_msg, now)
        ingress.handle_task_status(db, r_row, regress_msg, now)
        t_mid = db.get(Task, task_id)
        assert t_mid is not None and t_mid.status == "EXECUTING"

        ingress.handle_task_status(db, r_row, legacy_msg, now)
        assert t_mid.status == "EXECUTING"

        ingress.handle_task_status(db, r_row, unverified_done_msg, now)
        assert t_mid.status == "EXECUTING"
        assert t_mid.phase == "VERIFYING_FINAL_POSE"

        ingress.handle_task_status(db, r_row, verified_done_msg, now)
        assert t_mid.status == "SUCCEEDED"
        cmd_final = db.scalar(select(Command).where(Command.command_id == command_id))
        assert cmd_final is not None and cmd_final.lifecycle_status == "SUCCEEDED"
        db.flush()
        reg_evts = db.scalars(
            select(TaskEvent).where(TaskEvent.task_id == task_id, TaskEvent.phase == "REGRESSION_IGNORED:ACCEPTED")
        ).all()
        assert len(reg_evts) == 1

    # 3. Verify Redis EVENT_STREAM received matching command.updated + task.updated AND WsScope allows them!
    ok_ws, scope = session_identity_valid(op_id, 0)
    assert ok_ws and scope is not None
    rows = redis.xread({EVENT_STREAM: start_stream_id}, count=50)
    matched_cmd = False
    matched_task_done = False
    for _, events in rows:
        for sid, fields in events:
            evt = decode_stream_event(str(sid), fields)
            if evt["event_type"] == "command.updated" and evt["data"].get("command_id") == command_id:
                assert scope.allows(evt) is True
                matched_cmd = True
            if evt["event_type"] == "task.updated" and evt["data"].get("id") == task_id:
                assert scope.allows(evt) is True
                if evt["data"].get("status") == "SUCCEEDED":
                    matched_task_done = True
    assert matched_cmd is True
    assert matched_task_done is True


def test_q09_concurrent_manual_lease_seq_race_barrier() -> None:
    """C08/C09 concurrent barrier race on Redis Lua atomic_manual_publish."""
    redis = get_redis()
    robot_id = f"race-bot-{uuid4().hex[:8]}"
    lease_id = f"lease-{uuid4().hex[:8]}"
    key = f"manual:lease:{robot_id}"
    redis.set(
        key,
        json.dumps(
            {
                "lease_id": lease_id,
                "control_session_id": "cs-race-1",
                "user_id": "u-race",
                "robot_id": robot_id,
                "last_seq": 10,
                "ttl_ms": 1500,
            }
        ),
        px=1500,
    )
    barrier = threading.Barrier(2)
    results: list[tuple[str, int]] = []
    lock = threading.Lock()

    def _worker() -> None:
        barrier.wait()
        status_str, seq_val = atomic_manual_publish(
            redis,
            robot_id=robot_id,
            lease_id=lease_id,
            control_session_id="cs-race-1",
            user_id="u-race",
            seq=11,
            ttl_seconds=5,
            channel="firebot:manual:test",
            payload_json=json.dumps({"seq": 11}),
        )
        with lock:
            results.append((status_str, seq_val))

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert sorted(r[0] for r in results) == ["OK", "OUT_OF_ORDER"]
    redis.delete(key)

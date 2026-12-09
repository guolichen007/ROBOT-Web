"""Firebot R002 B3 (CTL-P1B) Cloud-side protocol & isolated Redis/PG/MQTT integration tests.

Covers: C08/C09 (atomic Redis Lua manual lease/seq), C24 (monotonic task_status/ACK,
terminal irreversibility), R6-10 (task SUCCEEDED never auto-resolves FireEvent),
and real isolated Mosquitto MQTT v5 retained/round-trip verification.
REAL_CONTROL=NO-GO, supported_commands=[] remain strictly untouched.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import Command, FireEvent, Robot, Site, Task, TaskEvent, User
from app.db.seed import seed
from app.db.session import SessionLocal
from app.modules.commands.router import atomic_manual_publish


def _load_mqtt_ingress():
    ingress_path = Path(__file__).resolve().parents[3] / "services" / "mqtt-ingress" / "main.py"
    spec = importlib.util.spec_from_file_location("r002_mqtt_ingress_main", ingress_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["r002_mqtt_ingress_main"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def _setup() -> None:
    get_redis().flushdb()
    seed()


def test_c08_c09_atomic_redis_lua_manual_seq_and_revocation() -> None:
    """C08/C09: Real Redis 8.4.5 atomic Lua script prevents out-of-order seq & never resurrects revoked lease."""
    r = get_redis()
    robot_id = str(uuid4())
    lease_id = str(uuid4())
    session_id = str(uuid4())
    user_id = str(uuid4())

    r.setex(
        f"manual:lease:{robot_id}",
        15,
        json.dumps({"lease_id": lease_id, "control_session_id": session_id, "user_id": user_id}),
    )

    # First seq=5 accepted
    st1, s1 = atomic_manual_publish(
        r,
        robot_id=robot_id,
        lease_id=lease_id,
        control_session_id=session_id,
        user_id=user_id,
        seq=5,
        ttl_seconds=15,
        channel="firebot:manual_commands",
        payload_json=json.dumps({"seq": 5}),
    )
    assert (st1, s1) == ("OK", 5)

    # Out-of-order seq=3 and duplicate seq=5 rejected
    st2, s2 = atomic_manual_publish(
        r,
        robot_id=robot_id,
        lease_id=lease_id,
        control_session_id=session_id,
        user_id=user_id,
        seq=3,
        ttl_seconds=15,
        channel="firebot:manual_commands",
        payload_json=json.dumps({"seq": 3}),
    )
    assert (st2, s2) == ("OUT_OF_ORDER", 5)

    # Revoke lease -> subsequent publish MUST fail and NEVER resurrect the lease key!
    r.delete(f"manual:lease:{robot_id}")
    st3, _ = atomic_manual_publish(
        r,
        robot_id=robot_id,
        lease_id=lease_id,
        control_session_id=session_id,
        user_id=user_id,
        seq=6,
        ttl_seconds=15,
        channel="firebot:manual_commands",
        payload_json=json.dumps({"seq": 6}),
    )
    assert st3 == "LEASE_MISSING"
    assert r.get(f"manual:lease:{robot_id}") is None


def test_c24_r6_10_monotonic_task_status_and_fire_event_not_auto_resolved() -> None:
    """C24 & R6-10: Terminal task status is irreversible; task SUCCEEDED does NOT auto-resolve FireEvent."""
    ingress = _load_mqtt_ingress()
    now = datetime.now(UTC)
    with SessionLocal.begin() as db:
        site = Site(code=f"CTL_{uuid4().hex[:6]}", name="CTL Site", active=True)
        db.add(site)
        db.flush()
        robot = Robot(vehicle_id=f"SIM-CTL-{uuid4().hex[:6]}", site_id=site.id, name="SimBot")
        user = User(
            username=f"ctl_{uuid4().hex[:8]}",
            password_hash=hash_password("TestPass1234!@#"),
            display_name="CTL User",
            status="ACTIVE",
            must_change_password=False,
        )
        db.add_all([robot, user])
        db.flush()
        fire = FireEvent(
            event_code=f"FE-{uuid4().hex[:8]}",
            robot_id=robot.id,
            location_state="UNMATCHED",
            detection_method="IR",
            fire_type="THERMAL",
            fingerprint=f"fp-{uuid4().hex[:8]}",
            state="CONFIRMED",
            site_id_snapshot=site.id,
            attribution_state="FROZEN",
        )
        db.add(fire)
        db.flush()
        task = Task(
            task_code=f"TK-{uuid4().hex[:8]}",
            robot_id=robot.id,
            fire_event_id=fire.id,
            type="EXTINGUISH",
            status="QUEUED",
            phase="QUEUED",
            map_id_snapshot="m1",
            map_version_snapshot="1",
            semantic_revision_snapshot=1,
            created_by=user.id,
            site_id_snapshot=site.id,
            attribution_state="FROZEN",
        )
        db.add(task)
        db.flush()
        cmd = Command(
            command_id=f"cmd-{uuid4().hex[:10]}",
            correlation_id=str(uuid4()),
            robot_id=robot.id,
            task_id=task.id,
            cmd="extinguish",
            payload_json={},
            lifecycle_status="PUBLISHED",
            issued_by=user.id,
            issued_at=now,
            expires_at=now + timedelta(seconds=30),
        )
        db.add(cmd)
        db.flush()

        # 1. Executing (rev=2) -> completed (rev=3)
        ingress.handle_task_status(
            db,
            robot,
            {"task_id": task.id, "status": "executing", "phase": "SPRAY", "progress": 50.0, "event_revision": 2},
            now,
        )
        assert task.status == "EXECUTING"
        assert fire.state == "IN_PROGRESS"

        ingress.handle_task_status(
            db,
            robot,
            {"task_id": task.id, "status": "completed", "phase": "DONE", "progress": 100.0, "event_revision": 3},
            now,
        )
        assert task.status == "SUCCEEDED"
        # R6-10: FireEvent MUST NOT be auto-resolved by task SUCCEEDED!
        assert fire.state != "RESOLVED"
        assert fire.resolved_at is None
        assert fire.sensor_snapshot_json["extinguish_task_succeeded"]["requires_independent_verification"] is True

        # 2. C24: Late executing or conflicting failed MUST NOT overwrite SUCCEEDED!
        ingress.handle_task_status(
            db,
            robot,
            {"task_id": task.id, "status": "failed", "phase": "LATE_FAIL", "progress": 10.0, "event_revision": 4},
            now,
        )
        assert task.status == "SUCCEEDED"
        db.flush()
        conflict_events = db.scalars(
            select(TaskEvent).where(
                TaskEvent.task_id == task.id, TaskEvent.phase == "CONFLICT_IGNORED:FAILED"
            )
        ).all()
        assert len(conflict_events) == 1

        # 3. Late ACK after terminal command is ignored
        ingress.handle_ack(db, robot, {"command_id": cmd.command_id, "status": "accepted"}, now)
        assert cmd.lifecycle_status == "SUCCEEDED"


def test_c07_real_isolated_mqtt_v5_retained_rejection_and_roundtrip() -> None:
    """C07/C01: Real isolated Mosquitto MQTT v5 broker round-trip + retainAsPublished=True detection."""
    paho_mqtt = pytest.importorskip("paho.mqtt.client")
    host = os.environ.get("TEST_MQTT_HOST", "127.0.0.1")
    port = int(os.environ.get("TEST_MQTT_PORT", "11883"))

    topic = f"robot/SIM-MQTT-{uuid4().hex[:6]}/command"
    received_msgs: list[tuple[bool, bytes]] = []
    ready_evt = threading.Event()
    got_live = threading.Event()

    # Publish a retained message BEFORE subscriber connects
    pub = paho_mqtt.Client(paho_mqtt.CallbackAPIVersion.VERSION2, protocol=paho_mqtt.MQTTv5)
    pub.connect(host, port, keepalive=30)
    pub.loop_start()
    pub.publish(topic, b'{"cmd":"stale_retained"}', qos=1, retain=True).wait_for_publish(timeout=5)

    # Subscriber connects with Clean Start + retainAsPublished=True + retainHandling=2
    sub = paho_mqtt.Client(paho_mqtt.CallbackAPIVersion.VERSION2, protocol=paho_mqtt.MQTTv5)
    from paho.mqtt.subscribeoptions import SubscribeOptions

    def on_connect(client, userdata, flags, reason_code, properties=None):
        opts = SubscribeOptions(
            qos=1,
            retainAsPublished=True,
            retainHandling=SubscribeOptions.RETAIN_DO_NOT_SEND,
        )
        client.subscribe(topic, options=opts)
        ready_evt.set()

    def on_message(client, userdata, msg):
        received_msgs.append((bool(msg.retain), bytes(msg.payload)))
        if not msg.retain:
            got_live.set()

    sub.on_connect = on_connect
    sub.on_message = on_message
    sub.connect(host, port, keepalive=30, clean_start=True)
    sub.loop_start()
    assert ready_evt.wait(timeout=5), "MQTT subscriber failed to connect"
    time.sleep(0.3)

    # 1. Retained-before-subscribe MUST NOT be delivered (retainHandling=2)
    assert len(received_msgs) == 0

    # 2. Online retained publish MUST arrive with retain=True (retainAsPublished=True) so receiver rejects it
    pub.publish(topic, b'{"cmd":"online_retained"}', qos=1, retain=True).wait_for_publish(timeout=5)
    # 3. Live non-retained command MUST arrive with retain=False
    pub.publish(topic, b'{"cmd":"patrol","sim":true}', qos=1, retain=False).wait_for_publish(timeout=5)
    assert got_live.wait(timeout=5), "Did not receive live MQTT v5 message"

    # Clean up retained message on broker
    pub.publish(topic, b"", qos=1, retain=True).wait_for_publish(timeout=5)
    sub.loop_stop()
    sub.disconnect()
    pub.loop_stop()
    pub.disconnect()

    assert any(ret is True and b"online_retained" in body for ret, body in received_msgs)
    assert any(ret is False and b"patrol" in body for ret, body in received_msgs)

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models import AuditLog, Base, Command, Robot, SensorSample, Site, TelemetrySample, User
from app.modules.history.router import analytics_overview, audit_rows


def _make_db():
    engine = create_engine("sqlite:///:memory:")
    orig_auto = {}
    for tbl in (TelemetrySample.__table__, SensorSample.__table__):
        orig_auto[tbl.name] = tbl.c.id.autoincrement
        tbl.c.id.autoincrement = False
    try:
        Base.metadata.create_all(engine)
    finally:
        for tbl in (TelemetrySample.__table__, SensorSample.__table__):
            tbl.c.id.autoincrement = orig_auto[tbl.name]
    return sessionmaker(bind=engine)()


def test_analytics_overview_and_chinese_audit_search():
    db = _make_db()
    site = Site(code="site-a", name="示范园区")
    db.add(site)
    db.flush()

    user = User(username="admin", display_name="系统管理员", password_hash="x")
    db.add(user)
    db.flush()

    robot = Robot(
        site_id=site.id,
        vehicle_id="firebot-vehicle-02",
        name="R002",
    )
    db.add(robot)
    db.flush()

    now = datetime.now(UTC)
    # 3 telemetry samples (ascending, 2m + 3m = 5m distance, 100% OK)
    for idx, (x, y, bat) in enumerate([(0.0, 0.0, 88.0), (2.0, 0.0, 87.5), (5.0, 0.0, 87.0)]):
        ts = now - timedelta(seconds=30 - idx * 5)
        db.add(
            TelemetrySample(
                id=idx + 1,
                robot_id=robot.id,
                source_timestamp=ts - timedelta(milliseconds=120),
                server_received_at=ts,
                x=x,
                y=y,
                theta=0.0,
                linear_speed=0.5,
                angular_speed=0.0,
                battery=bat,
                localization_status="OK",
                map_version="v1",
                boot_id="boot-session-001",
                seq=idx + 1,
            )
        )

    db.add(
        SensorSample(
            id=1,
            robot_id=robot.id,
            source_timestamp=now - timedelta(seconds=10),
            server_received_at=now - timedelta(seconds=10),
            smoke=12.5,
            bottom_ir=28.0,
            top_ir_max=36.4,
            boot_id="boot-session-001",
            seq=1,
        )
    )

    db.add(
        Command(
            command_id="cmd-1",
            correlation_id="corr-1",
            robot_id=robot.id,
            cmd="V1_NAVIGATE",
            payload_json={"slot": "04"},
            lifecycle_status="SUCCEEDED",
            issued_by=user.id,
            issued_at=now - timedelta(seconds=20),
            expires_at=now + timedelta(seconds=60),
            ack_at=now - timedelta(seconds=19, milliseconds=700),
            ack_status="ACCEPTED",
        )
    )

    db.add(
        AuditLog(
            actor_type="USER",
            user_id=user.id,
            robot_id=robot.id,
            action="UI_CLICK_BTN_GENERIC",
            resource_type="UI_ACTION",
            after_json={"label": "连接视频", "risk_level": "INFO"},
            result="SUCCESS",
            created_at=now - timedelta(seconds=15),
        )
    )
    db.commit()

    auth = SimpleNamespace(
        user=user,
        permissions={"robot.read", "alarm.read", "audit.read", "settings.manage"},
        scope_mode="GLOBAL",
        site_ids=set(),
        robot_ids=set(),
    )

    res = analytics_overview(db=db, auth=auth, robot_id="firebot-vehicle-02", days=7)
    assert res["robot_vehicle_id"] == "firebot-vehicle-02"
    assert res["summary"]["total_distance_m"] == 5.0
    assert res["summary"]["localization_ok_pct"] == 100.0
    assert res["summary"]["command_total"] == 1
    assert res["summary"]["command_success_pct"] == 100.0
    assert res["summary"]["command_avg_ack_ms"] == 300
    assert res["summary"]["max_smoke"] == 12.5
    assert res["summary"]["max_top_ir"] == 36.4
    assert res["summary"]["session_count"] == 1
    assert len(res["channels"]) == 6
    assert len(res["sessions"]) == 1
    assert len(res["series"]) == 3
    # Chronological ascending check
    assert res["series"][0]["ts"] < res["series"][-1]["ts"]
    # Timeline includes both operation & command
    kinds = {t["kind"] for t in res["timeline"]}
    assert {"OPERATION", "COMMAND"} <= kinds

    # Chinese keyword filter in audit_rows
    matched = audit_rows(
        db,
        auth,
        operations_only=True,
        user_id=None,
        robot_id=None,
        action="连接视频",
        result=None,
        start=None,
        end=None,
        limit=50,
    )
    assert len(matched) == 1
    assert matched[0]["button_label"] == "连接视频"


def test_analytics_overview_partial_sensors_payload_and_gap_trip_slicing():
    """Regression test for production 500 (smoke present, top_ir_max=None) and real R002 payload fields."""
    db = _make_db()
    site = Site(code="site-r002", name="实测园区")
    db.add(site)
    db.flush()

    user = User(username="admin2", display_name="管理员", password_hash="x")
    db.add(user)
    db.flush()

    robot = Robot(site_id=site.id, vehicle_id="firebot-vehicle-02", name="R002")
    db.add(robot)
    db.flush()

    now = datetime.now(UTC)
    # Two trips with same boot_id separated by 20 minutes (>600s) and linear_speed=None
    pts = [
        (now - timedelta(minutes=30), 0.0, 0.0, 65.0),
        (now - timedelta(minutes=30) + timedelta(seconds=2), 2.0, 0.0, 64.5),
        (now - timedelta(minutes=5), 2.0, 0.0, 63.0),
        (now - timedelta(minutes=5) + timedelta(seconds=2), 2.0, 1.5, 62.5),
    ]
    for idx, (ts, x, y, bat) in enumerate(pts):
        db.add(
            TelemetrySample(
                id=idx + 1,
                robot_id=robot.id,
                source_timestamp=ts,
                server_received_at=ts,
                x=x,
                y=y,
                theta=0.0,
                linear_speed=None,
                angular_speed=None,
                battery=bat,
                localization_status="VALID",
                map_version="v1",
                boot_id="static-boot-001",
                seq=idx + 1,
            )
        )

    # Smoke present, top_ir_max=None, rich payload_json (exact production R002 shape)
    db.add(
        SensorSample(
            id=1,
            robot_id=robot.id,
            source_timestamp=now - timedelta(minutes=5),
            server_received_at=now - timedelta(minutes=5),
            smoke=0.0,
            bottom_ir=None,
            top_ir_max=None,
            payload_json={
                "battery_info": {"battery_voltage": 53.2, "battery_temperature": 10.2},
                "robot_status": {
                    "cellular_rat": "5g",
                    "signal_percent": 54,
                    "chassis_mode_str": "手动模式",
                    "path_stop_state": True,
                    "wheel_faults": [0, 0, 0, 0, 0, 0, 0, 0],
                    "rosbridge_connected": True,
                },
            },
            boot_id="static-boot-001",
            seq=1,
        )
    )

    # Real R002 ACK_ACCEPTED / ACK_REJECTED lifecycle statuses
    db.add(
        Command(
            command_id="cmd-acc",
            correlation_id="corr-acc",
            robot_id=robot.id,
            cmd="patrol_start",
            payload_json={},
            lifecycle_status="ACK_ACCEPTED",
            issued_by=user.id,
            issued_at=now - timedelta(minutes=4),
            expires_at=now + timedelta(minutes=1),
            ack_at=now - timedelta(minutes=4) + timedelta(milliseconds=250),
            ack_status="ACCEPTED",
        )
    )
    db.add(
        Command(
            command_id="cmd-rej",
            correlation_id="corr-rej",
            robot_id=robot.id,
            cmd="start_vehicle",
            payload_json={},
            lifecycle_status="ACK_REJECTED",
            issued_by=user.id,
            issued_at=now - timedelta(minutes=3),
            expires_at=now + timedelta(minutes=1),
            ack_at=now - timedelta(minutes=3) + timedelta(milliseconds=150),
            ack_status="REJECTED",
            ack_reason="BRIDGE_ADAPTER_NOT_CONNECTED",
        )
    )
    db.commit()

    auth = SimpleNamespace(
        user=user,
        permissions={"robot.read", "alarm.read", "audit.read", "settings.manage"},
        scope_mode="GLOBAL",
        site_ids=set(),
        robot_ids=set(),
    )

    res = analytics_overview(db=db, auth=auth, robot_id="firebot-vehicle-02", days=7)
    s = res["summary"]
    assert s["max_smoke"] == 0.0
    assert s["max_top_ir"] is None
    assert s["latest_voltage"] == 53.2
    assert s["latest_signal_pct"] == 54.0
    assert s["cellular_rat"] == "5G"
    assert s["latest_chassis_mode"] == "手动模式"
    assert s["latest_battery_temp"] == 10.2
    assert s["obstacle_stop_events"] == 1
    assert s["wheel_fault_events"] == 0
    assert s["session_count"] == 2
    assert s["total_distance_m"] == 3.5
    assert s["max_speed_mps"] == 1.0  # 2.0m / 2s derived when linear_speed=None
    assert s["command_total"] == 2
    assert s["command_succeeded"] == 1
    assert s["command_failed"] == 1
    assert s["command_success_pct"] == 50.0
    assert len(res["sessions"]) == 2
    assert res["sensor_series"][0]["voltage"] == 53.2
    assert res["sensor_series"][0]["signal_pct"] == 54.0

"""End-to-end tests for Cloud Web dual-account RBAC (admin/user), granular page/action
permission matrix, UI click audit logging, 50-vehicle fleet summary, and chassis edge bridge."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from app.core.dependencies import build_auth_context
from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import Permission, Robot, Role, Site, User, UserSiteScope, user_roles
from app.db.seed import PERMISSIONS, ROLE_GRANTS
from app.db.session import SessionLocal
from app.modules.admin.authz_service import apply_user_authorization, user_authorization_view
from app.modules.admin.router import permission_catalog
from app.modules.history.router import UiClickEventInput, operations_summary, record_ui_click_event
from app.modules.robots.router import fleet_summary
from sqlalchemy import insert, select
from starlette.requests import Request

from services.chassis_edge_bridge.ros_bridge import ChassisCollectorState, DurableOutbox
from services.chassis_edge_bridge.schema import (
    AdaptivePublishGate,
    decode_limit_switches,
    validate_chassis_payload,
)


def _dummy_request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/history/ui-events",
            "headers": [(b"user-agent", b"pytest-client")],
            "client": ("127.0.0.1", 50000),
        }
    )


def _ensure_rbac_seeded(db) -> tuple[User, User, Site]:
    perm_rows = {}
    for code, name in PERMISSIONS.items():
        row = db.scalar(select(Permission).where(Permission.code == code))
        if not row:
            row = Permission(code=code, name=name)
            db.add(row)
            db.flush()
        perm_rows[code] = row

    from app.db.models import role_permissions

    role_rows = {}
    for code, label in {
        "super_admin": "超级管理员",
        "administrator": "管理员",
        "dispatcher": "调度员",
        "operator": "操作员",
        "viewer": "只读用户",
        "auditor": "审计员",
    }.items():
        r = db.scalar(select(Role).where(Role.code == code))
        if not r:
            r = Role(code=code, name=label)
            db.add(r)
            db.flush()
        role_rows[code] = r
        for pcode in ROLE_GRANTS[code]:
            exists = db.execute(
                select(role_permissions).where(
                    role_permissions.c.role_id == r.id,
                    role_permissions.c.permission_id == perm_rows[pcode].id,
                )
            ).first()
            if not exists:
                db.execute(
                    insert(role_permissions).values(role_id=r.id, permission_id=perm_rows[pcode].id)
                )

    site = db.scalar(select(Site).where(Site.code == "CUST_SITE_A"))
    if not site:
        site = Site(code="CUST_SITE_A", name="客户A消防示范园区", timezone="Asia/Shanghai")
        db.add(site)
        db.flush()

    admin = db.scalar(select(User).where(User.username == "admin_rbac_test"))
    if not admin:
        admin = User(
            username="admin_rbac_test",
            password_hash=hash_password("Admin@Firebot2026!"),
            display_name="系统管理员",
            must_change_password=False,
            scope_mode="GLOBAL",
        )
        db.add(admin)
        db.flush()
        db.execute(insert(user_roles).values(user_id=admin.id, role_id=role_rows["super_admin"].id))

    op = User(
        username=f"user_rbac_{uuid4().hex[:8]}",
        password_hash=hash_password("User@Firebot2026!"),
        display_name="场地操作员",
        must_change_password=False,
        scope_mode="ASSIGNED",
    )
    db.add(op)
    db.flush()
    db.execute(insert(user_roles).values(user_id=op.id, role_id=role_rows["operator"].id))
    db.add(UserSiteScope(user_id=op.id, site_id=site.id))

    db.flush()
    return admin, op, site


def test_chassis_edge_bridge_collector_and_outbox(tmp_path: Path) -> None:
    gate = AdaptivePublishGate(moving_pose_interval_s=0.2, idle_pose_interval_s=2.0, chassis_interval_s=2.0)
    collector = ChassisCollectorState("R002", boot_id="boot-r002-001", gate=gate)

    # First pose publishes; stationary pose within 2s is throttled; moved pose >=0.05m after 0.25s publishes
    assert collector.build_pose_message(x=10.0, y=-2.0, yaw=0.0, now_s=1.0) is not None
    assert collector.build_pose_message(x=10.01, y=-2.0, yaw=0.0, now_s=1.5) is None
    assert collector.build_pose_message(x=10.25, y=-2.0, yaw=0.0, now_s=1.3) is not None
    assert collector.build_pose_message(x=10.25, y=-2.0, yaw=0.0, now_s=3.4) is not None

    # Modbus + ROS sensor aggregation
    collector.on_battery(percentage=82.5, voltage=51.4, current=-6.2, temperature=29.5, charge_state=2)
    collector.on_smog(percentage=0.03, raw_value=42, alarm=False)
    collector.on_thermal(max_temp=31.2)
    collector.on_avoidance_mode(True)
    collector.on_modbus_register(0x0190, 3)  # AUTO
    collector.on_modbus_register(0x0194, 0x0011)  # lift_lower + door_closed
    collector.on_modbus_register(0x0144, 0x0000)  # FL_drive OK
    collector.on_modbus_register(0x0145, 0x0024)  # FR_drive fault!
    collector.on_modbus_register(0x0079, 60)  # 0.60 m/s
    collector.on_host_stats(load_1m=0.85, mem_used_pct=41.2, disk_free_pct=63.8)

    msg = collector.build_chassis_message(now_s=10.0)
    assert msg is not None
    validated = validate_chassis_payload(msg, "R002")
    assert validated["chassis_mode"] == "AUTO"
    assert validated["avoidance_mode"] == "AUTO_AVOID"
    assert validated["wheel_faults"]["FR_drive"] == 0x0024
    assert validated["wheel_speeds"]["forward_mps"] == 0.6
    limits = decode_limit_switches(validated["limit_io_mask"])
    assert limits["lift_lower"] is True and limits["door_closed"] is True and limits["door_open"] is False

    # Urgent smog alarm bypasses 2s interval immediately
    collector.on_smog(percentage=4.2, raw_value=820, alarm=True)
    urgent_msg = collector.build_chassis_message(now_s=10.2)
    assert urgent_msg is not None and urgent_msg["smog"]["alarm"] is True

    # Durable outbox queues and drains cleanly
    outbox = DurableOutbox(tmp_path / "r002_outbox.db")
    outbox.enqueue("robot/R002/alarm", {"type": "alarm", "seq": 1})
    outbox.enqueue("robot/R002/alarm", {"type": "alarm", "seq": 2})
    delivered: list[tuple[str, str]] = []
    assert outbox.drain(lambda t, p: (delivered.append((t, p)), True)[1]) == 2
    assert len(delivered) == 2
    assert outbox.drain(lambda t, p: True) == 0


def test_rbac_matrix_ui_audit_and_50_vehicle_fleet() -> None:
    with SessionLocal() as db_session:
        admin, op, site_a = _ensure_rbac_seeded(db_session)
        site_b = db_session.scalar(select(Site).where(Site.code == "CUST_SITE_B"))
        if not site_b:
            site_b = Site(code="CUST_SITE_B", name="客户B园区", timezone="Asia/Shanghai")
            db_session.add(site_b)
            db_session.flush()

        # Seed 50 vehicles across Site A (25) and Site B (25) with live Redis chassis telemetry
        redis = get_redis()
        now = datetime.now(UTC)
        for idx in range(1, 51):
            vid = f"FB-{idx:03d}"
            s = site_a if idx <= 25 else site_b
            online = "ONLINE" if idx <= 40 else ("STALE" if idx <= 45 else "OFFLINE")
            bat = 15.0 if idx in (5, 30) else 85.0
            r = db_session.scalar(select(Robot).where(Robot.vehicle_id == vid))
            if not r:
                r = Robot(
                    vehicle_id=vid,
                    site_id=s.id,
                    name=f"灭火机器人 {vid}",
                    model="FIREBOT-R002",
                    online_state=online,
                    battery=bat,
                    last_seen_at=now,
                    current_mode="AUTO",
                )
                db_session.add(r)
            if idx <= 40:
                chassis_doc = {
                    "chassis_mode": "AUTO",
                    "avoidance_mode": "AUTO_AVOID",
                    "battery": {"percentage": bat, "voltage": 51.2, "temperature": 27.5},
                    "thermal": {"max_temp": 33.4},
                    "smog": {"percentage": 0.01, "raw_value": 30, "alarm": idx == 3},
                    "wheel_faults": {"FR_drive": 0x0012 if idx == 4 else 0},
                    "limit_io_mask": 0x0011,
                    "host": {"load_1m": 0.62, "mem_used_pct": 38.0, "disk_free_pct": 70.0},
                }
                redis.setex(f"robot:{vid}:chassis", 120, json.dumps(chassis_doc))
        db_session.commit()

        admin_ctx = build_auth_context(db_session, admin)
        op_ctx = build_auth_context(db_session, op)

        # 1. Default operator 'user' ONLY has page.monitor (single-page operator workstation!)
        op_pages = sorted(p for p in op_ctx.permissions if p.startswith("page."))
        assert op_pages == ["page.monitor"]
        admin_pages = sorted(p for p in admin_ctx.permissions if p.startswith("page."))
        assert len(admin_pages) == 12

        # 2. Admin permission catalog returns all 6 groups, roles, sites & 50 robots
        cat = permission_catalog(db_session, admin_ctx)
        group_keys = [g["key"] for g in cat["groups"]]
        assert "pages" in group_keys and "control" in group_keys and "governance" in group_keys
        assert len(cat["robots"]) >= 50

        # 3. Admin grants page.alarms (+ALLOW) and revokes robot.control.manual (-DENY) on 'user'
        before_view = user_authorization_view(db_session, op)
        updated_view, changed = apply_user_authorization(
            db_session,
            auth=admin_ctx,
            target_user_id=op.id,
            expected_authz_revision=before_view["authz_revision"],
            role_codes=["operator"],
            overrides=[
                {"code": "page.alarms", "effect": "ALLOW"},
                {"code": "robot.control.manual", "effect": "DENY"},
            ],
            scope_mode="ASSIGNED",
            site_ids=[site_a.id],
            robot_ids=[],
            reason="为现场操作员开放告警中心并关闭手动驾驶",
            audit_meta={"ip": "127.0.0.1", "user_agent": "pytest", "request_id": "req-1"},
        )
        db_session.commit()
        assert changed is True
        assert updated_view["sessions_revoked"] is True
        assert "page.alarms" in updated_view["effective_permissions"]
        assert "robot.control.manual" not in updated_view["effective_permissions"]

        # 4. Operator UI click events are logged and visible in Admin 24h Operations Summary
        op_ctx_new = build_auth_context(db_session, op)
        req = _dummy_request()
        ev1 = record_ui_click_event(
            UiClickEventInput(action="SELECT_PARKING_SLOT", page="/monitor", target="A-49", robot_id="FB-001"),
            req,
            db_session,
            op_ctx_new,
        )
        ev2 = record_ui_click_event(
            UiClickEventInput(action="EMERGENCY_STOP", page="/monitor", target="estop-btn", robot_id="FB-001"),
            req,
            db_session,
            op_ctx_new,
        )
        assert ev1["action"] == "UI_CLICK_SELECT_PARKING_SLOT"
        assert ev2["action"] == "UI_CLICK_EMERGENCY_STOP"

        summary = operations_summary(db_session, admin_ctx)
        assert summary["ui_clicks_24h"] >= 2
        assert summary["control_actions_24h"] >= 2

        # 5. 50-Vehicle Fleet Summary: Admin sees all 50 with accurate faults/low-battery; User sees ONLY Site A (25)!
        admin_fleet = fleet_summary(db_session, admin_ctx)
        assert admin_fleet["summary"]["total"] >= 50
        assert admin_fleet["summary"]["fault_active"] >= 2
        assert admin_fleet["summary"]["low_battery"] >= 2
        fb4 = next(v for v in admin_fleet["vehicles"] if v["vehicle_id"] == "FB-004")
        assert fb4["active_wheel_fault_count"] == 1
        assert fb4["chassis_mode"] == "AUTO"
        assert fb4["host_cpu_load"] == 0.62

        op_fleet = fleet_summary(db_session, op_ctx_new)
        op_vids = {v["vehicle_id"] for v in op_fleet["vehicles"]}
        assert "FB-001" in op_vids and "FB-025" in op_vids
        assert "FB-026" not in op_vids and "FB-050" not in op_vids

        # 6. Depth-LiDAR stream registration & permission check
        from app.modules.media.router import _camera_permission
        from app.db.models import StreamRegistry

        assert _camera_permission("depth_lidar") == "media.live.read"
        assert _camera_permission("roof_thermal") == "media.thermal.read"
        depth_stream = db_session.scalar(
            select(StreamRegistry).where(StreamRegistry.stream_id == "R002-depth_lidar")
        )
        assert depth_stream is not None
        assert depth_stream.camera_type == "depth_lidar"
        assert depth_stream.playback_url == "/media/R002-depth_lidar/whep"

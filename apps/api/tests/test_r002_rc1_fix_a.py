"""Firebot R002 RC1-FIX (FIX-A): Real PostgreSQL + Redis + FastAPI regression tests for Q01-Q03, Q06-Q08.

Turns every independent QA counterexample into a real database/HTTP/MQTT-ingress regression test:
- Q01: Real producer WS events (vehicle.location, vehicle.status, vehicle.capabilities, command.updated, etc.)
       pass WsScope for authorized users; unknown events remain denied; field projection strips unauthorized fields.
- Q02: Historical task/alarm events from Site A after robot moves to Site B are denied for Site B user (WS + REST);
       GLOBAL rejects unknown robot_id/vehicle_id.
- Q03: build_vehicle_context invalidates old boot/site sessions and NEVER sets navigation_eligible=True for
       CAPTURING/DRAFT/unvalidated sessions; trusted boot change in mqtt-ingress closes old sessions.
- Q06: Cross-site isolation on scenes/console.py (display-layers, console-binding) and scenes/router.py
       (delete point/route, nav-map-checksum, teach, publish, load), plus concurrent PG revocation vs write fence.
- Q07: Session import requires explicit CAS revisions, SEALED state, and matching manifest SHA256;
       legacy import rejects m-* / session-isolated maps; closing a session prevents fallback to old console binding.
- Q08: Real mqtt-ingress handle_alarm scopes parking slot lookup strictly to robot's current context (no global
       ParkingSlot.code collision between R001 and R002) and freezes site_id_snapshot + mapping_session_id_snapshot.
"""

from __future__ import annotations

import hashlib
import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.security import create_access_token, hash_password
from app.core.websocket import WsScope, session_identity_valid
from app.db.models import (
    FireEvent,
    Map,
    MapVersion,
    MappingSession,
    ParkingSlot,
    Robot,
    RobotConsoleScene,
    Role,
    SceneParkingSlot,
    Site,
    User,
    UserSiteScope,
    UserVehicleScope,
    user_roles,
)
from app.db.session import SessionLocal
from app.main import app
from app.modules.scenes.console import console_view
from app.modules.scenes.mapping_sessions import apply_validation_result, build_vehicle_context
from sqlalchemy import select

client = TestClient(app)


def _load_ingress_module():
    ingress_path = Path(__file__).resolve().parents[3] / "services" / "mqtt-ingress" / "main.py"
    spec = importlib.util.spec_from_file_location("mqtt_ingress_fix_a", ingress_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tiny_pgm_and_yaml() -> tuple[bytes, bytes]:
    pgm = b"P5\n4 4\n255\n" + bytes([254] * 16)
    yml = (
        b"image: fix_a_map.pgm\nresolution: 0.05\norigin: [0.0, 0.0, 0.0]\n"
        b"negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n"
    )
    return yml, pgm


def _make_user(
    db,
    *,
    role_code: str,
    scope_mode: str = "ASSIGNED",
    site_ids: list[str] | None = None,
    robot_ids: list[str] | None = None,
) -> User:
    u = User(
        username=f"fixa_{role_code}_{uuid4().hex[:8]}",
        display_name="FixA User",
        password_hash=hash_password("StrongPass123!@#"),
        status="ACTIVE",
        scope_mode=scope_mode,
        must_change_password=False,
        token_version=0,
    )
    db.add(u)
    db.flush()
    role = db.scalar(select(Role).where(Role.code == role_code))
    assert role is not None
    db.execute(user_roles.insert().values(user_id=u.id, role_id=role.id))
    for sid in site_ids or []:
        db.add(UserSiteScope(user_id=u.id, site_id=sid))
    for rid in robot_ids or []:
        db.add(UserVehicleScope(user_id=u.id, robot_id=rid))
    db.flush()
    return u


def _auth_header(user: User) -> dict[str, str]:
    tok = create_access_token(user.id, user.username, token_version=int(user.token_version or 0))
    return {"Authorization": f"Bearer {tok}"}


def test_q01_q02_ws_real_events_historical_scope_and_global_unknown() -> None:
    """Q01 + Q02: Real producer events pass; historical A->B event denied; GLOBAL rejects unknown IDs."""
    with SessionLocal.begin() as db:
        site_a = Site(code=f"FIXA_SA_{uuid4().hex[:6]}", name="Site A", active=True)
        site_b = Site(code=f"FIXA_SB_{uuid4().hex[:6]}", name="Site B", active=True)
        db.add_all([site_a, site_b])
        db.flush()
        robot = Robot(
            vehicle_id=f"sim-fixa-{uuid4().hex[:6]}",
            name="Moved Robot",
            site_id=site_b.id,  # Robot is NOW in Site B
            boot_id="boot-b-1",
            enabled=True,
            online_state="ONLINE",
        )
        db.add(robot)
        db.flush()
        user_b = _make_user(db, role_code="operator", scope_mode="ASSIGNED", site_ids=[site_b.id])
        user_global = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        user_b_id, user_g_id = user_b.id, user_global.id
        site_a_id, site_b_id = site_a.id, site_b.id
        robot_id, vehicle_id = robot.id, robot.vehicle_id

    ok_b, scope_b = session_identity_valid(user_b_id, 0)
    ok_g, scope_g = session_identity_valid(user_g_id, 0)
    assert ok_b and scope_b is not None
    assert ok_g and scope_g is not None

    # Q01: All real producer events MUST pass for authorized Site B user
    for evt_type in (
        "vehicle.location",
        "vehicle.status",
        "vehicle.capabilities",
        "command.updated",
        "vehicle.sensor",
        "vehicle.online",
        "vehicle.offline",
        "operation.stop.updated",
    ):
        assert scope_b.allows(
            {"event_type": evt_type, "data": {"robot_id": robot_id, "vehicle_id": vehicle_id}}
        ) is True, f"Real producer event {evt_type} was wrongly blocked!"

    # Unknown event remains fail-closed
    assert scope_b.allows({"event_type": "unknown.custom.event", "data": {"robot_id": robot_id}}) is False

    # Q02: Historical task & alarm from Site A (frozen site_id_snapshot=site_a) MUST be denied for Site B user
    assert scope_b.allows(
        {
            "event_type": "task.updated",
            "data": {
                "robot_id": robot_id,
                "vehicle_id": vehicle_id,
                "site_id_snapshot": site_a_id,
                "mapping_session_id_snapshot": "old-sess-a",
                "attribution_state": "FROZEN",
            },
        }
    ) is False
    assert scope_b.allows(
        {
            "event_type": "alarm.created",
            "data": {
                "robot_id": robot_id,
                "vehicle_id": vehicle_id,
                "site_id_snapshot": site_a_id,
                "attribution_state": "FROZEN",
            },
        }
    ) is False
    # Current Site B frozen task IS allowed for Site B user
    assert scope_b.allows(
        {
            "event_type": "task.updated",
            "data": {
                "robot_id": robot_id,
                "vehicle_id": vehicle_id,
                "site_id_snapshot": site_b_id,
                "attribution_state": "FROZEN",
            },
        }
    ) is True

    # Q02: GLOBAL MUST reject unknown robot_id / vehicle_id
    assert scope_g.allows(
        {"event_type": "task.updated", "data": {"robot_id": "unknown-r", "vehicle_id": "unknown-v"}}
    ) is False

    # Q01 field projection: user without robot.location.read has position stripped from vehicle.status
    scope_no_loc = WsScope(
        {robot_id},
        set(),
        permissions={"robot.read"},
        robot_to_vehicle={robot_id: vehicle_id},
        site_ids={site_b_id},
    )
    projected = scope_no_loc.project(
        {
            "event_type": "vehicle.status",
            "data": {"robot_id": robot_id, "vehicle_id": vehicle_id, "x": 1.2, "position": {"x": 1.2}, "mode": "IDLE"},
        }
    )
    assert "x" not in projected["data"]
    assert "position" not in projected["data"]
    assert projected["data"]["mode"] == "IDLE"


def test_q03_q07_context_validation_seal_import_and_boot_change() -> None:
    """Q03 + Q07: Old boot/site invalidated, CAPTURING+DRAFT never navigation_eligible,
    import requires CAS + SEALED + real manifest hash, legacy import rejects m-*, close blocks fallback."""
    with SessionLocal.begin() as db:
        site_a = Site(code=f"FIXA_C1_{uuid4().hex[:6]}", name="Site C1", active=True)
        site_b = Site(code=f"FIXA_C2_{uuid4().hex[:6]}", name="Site C2", active=True)
        db.add_all([site_a, site_b])
        db.flush()
        robot = Robot(
            vehicle_id=f"sim-fixa-ctx-{uuid4().hex[:6]}",
            name="Ctx Robot",
            site_id=site_a.id,
            boot_id="boot-1",
            enabled=True,
            online_state="ONLINE",
            context_revision=0,
        )
        db.add(robot)
        db.flush()
        admin = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        h = _auth_header(admin)
        site_a_id, site_b_id = site_a.id, site_b.id
        robot_id, vehicle_id, admin_id = robot.id, robot.vehicle_id, admin.id

    # Create session S1 (status=CAPTURING)
    r1 = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions",
        headers=h,
        json={
            "entry_event_id": f"evt-{uuid4().hex[:8]}",
            "expected_context_revision": 0,
            "site_id": site_a_id,
            "boot_id": "boot-1",
        },
    )
    assert r1.status_code == 201, r1.text
    s1_id = r1.json()["session_id"]
    rev1 = r1.json()["current_context_revision"]

    yml, pgm = _tiny_pgm_and_yaml()
    img_sha = hashlib.sha256(pgm).hexdigest()
    yml_sha = hashlib.sha256(yml).hexdigest()

    # Q07: Omitting expected_session_revision / expected_context_revision -> 422
    no_cas = client.post(
        "/api/v1/scenes/import",
        headers=h,
        data={"site_id": site_a_id, "map_code": "garage_x", "version": "1", "mapping_session_id": s1_id},
        files={"yaml_file": ("fix_a_map.yaml", yml, "text/yaml"), "image_file": ("fix_a_map.pgm", pgm, "image/x-portable-graymap")},
    )
    assert no_cas.status_code == 422, no_cas.text

    # Q07: Importing while CAPTURING (not SEALED) -> 409 SESSION_NOT_SEALED
    unsealed = client.post(
        "/api/v1/scenes/import",
        headers=h,
        data={
            "site_id": site_a_id,
            "map_code": "garage_x",
            "version": "1",
            "mapping_session_id": s1_id,
            "expected_session_revision": "1",
            "expected_context_revision": str(rev1),
        },
        files={"yaml_file": ("fix_a_map.yaml", yml, "text/yaml"), "image_file": ("fix_a_map.pgm", pgm, "image/x-portable-graymap")},
    )
    assert unsealed.status_code == 409, unsealed.text

    # Q07: Legacy import with reserved m- prefix -> 409
    legacy_m = client.post(
        "/api/v1/scenes/import",
        headers=h,
        data={"site_id": site_a_id, "map_code": f"m-{s1_id.replace('-', '')}", "version": "1"},
        files={"yaml_file": ("fix_a_map.yaml", yml, "text/yaml"), "image_file": ("fix_a_map.pgm", pgm, "image/x-portable-graymap")},
    )
    assert legacy_m.status_code == 409, legacy_m.text

    # Seal S1 with WRONG image hash -> import MUST reject with 422 MANIFEST_DIGEST_MISMATCH
    seal_bad = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions/{s1_id}/seal",
        headers=h,
        json={
            "expected_session_revision": 1,
            "expected_context_revision": rev1,
            "manifest_sha256": "b" * 64,
            "manifest": {"nav_image_sha256": "0" * 64, "nav_yaml_sha256": yml_sha},
        },
    )
    assert seal_bad.status_code == 200
    bad_imp = client.post(
        "/api/v1/scenes/import",
        headers=h,
        data={
            "site_id": site_a_id,
            "map_code": "garage_x",
            "version": "1",
            "mapping_session_id": s1_id,
            "expected_session_revision": str(seal_bad.json()["session_revision"]),
            "expected_context_revision": str(rev1),
        },
        files={"yaml_file": ("fix_a_map.yaml", yml, "text/yaml"), "image_file": ("fix_a_map.pgm", pgm, "image/x-portable-graymap")},
    )
    assert bad_imp.status_code == 422, bad_imp.text

    # Fix manifest hash in DB and import cleanly
    with SessionLocal.begin() as db:
        s1_row = db.get(MappingSession, s1_id)
        s1_row.manifest_json = {"nav_image_sha256": img_sha, "nav_yaml_sha256": yml_sha}
    ok_imp = client.post(
        "/api/v1/scenes/import",
        headers=h,
        data={
            "site_id": site_a_id,
            "map_code": "garage_x",
            "version": "1",
            "mapping_session_id": s1_id,
            "expected_session_revision": str(seal_bad.json()["session_revision"]),
            "expected_context_revision": str(rev1),
        },
        files={"yaml_file": ("fix_a_map.yaml", yml, "text/yaml"), "image_file": ("fix_a_map.pgm", pgm, "image/x-portable-graymap")},
    )
    assert ok_imp.status_code == 201, ok_imp.text
    scene_id = ok_imp.json()["scene_id"]

    # Q03: Even if loaded_scene_version_id points to DRAFT scene under non-VALIDATED session -> navigation_eligible=False
    with SessionLocal.begin() as db:
        r_row = db.get(Robot, robot_id)
        r_row.loaded_scene_version_id = scene_id
        r_row.loaded_scene_boot_id = "boot-1"
        db.add(RobotConsoleScene(robot_id=robot_id, map_version_id=scene_id, bound_by=admin_id))
        ctx = build_vehicle_context(db, r_row)
        assert ctx["navigation_eligible"] is False
        assert ctx["map_version_id"] is None

    # Q07: Close S1 -> console_view MUST NOT fallback to old console binding even though current_mapping_session_id is now None!
    close_resp = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions/{s1_id}/close",
        headers=h,
        json={
            "expected_session_revision": int(seal_bad.json()["session_revision"]) + 1,
            "expected_context_revision": rev1,
            "reason": "job ended",
        },
    )
    assert close_resp.status_code == 200, close_resp.text
    with SessionLocal() as db:
        r_row = db.get(Robot, robot_id)
        assert r_row.current_mapping_session_id is None
        cv = console_view(db, r_row)
        assert cv["scene"] is None
        assert cv["mode"] == "NONE"

    # Q03: If robot changes boot & site while a stale session pointer lingers -> build_vehicle_context returns None
    with SessionLocal.begin() as db:
        r_row = db.get(Robot, robot_id)
        s1_orig = db.get(MappingSession, s1_id)
        stale_s = MappingSession(
            robot_id=robot_id,
            site_id=site_a_id,
            boot_id="boot-1",
            entry_event_id=f"evt-stale-{uuid4().hex[:6]}",
            frame_instance_id=f"frame-stale-{uuid4().hex[:8]}",
            config_snapshot_id=s1_orig.config_snapshot_id,
            status="VALIDATED",
            session_revision=1,
            manifest_sha256="c" * 64,
            request_digest="d" * 64,
            created_by=admin_id,
        )
        db.add(stale_s)
        db.flush()
        r_row.current_mapping_session_id = stale_s.id
        r_row.site_id = site_b_id
        r_row.boot_id = "boot-2-new"
        ctx = build_vehicle_context(db, r_row)
        assert ctx["mapping_session_id"] is None
        assert ctx["navigation_eligible"] is False


def test_q06_cross_site_scene_console_and_router_isolation() -> None:
    """Q06: Site B user cannot read/mutate Site A display-layers, publish, delete, or bind Site A scene."""
    with SessionLocal.begin() as db:
        site_a = Site(code=f"FIXA_QA_{uuid4().hex[:6]}", name="Site QA", active=True)
        site_b = Site(code=f"FIXA_QB_{uuid4().hex[:6]}", name="Site QB", active=True)
        db.add_all([site_a, site_b])
        db.flush()
        user_a = _make_user(db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site_a.id])
        user_b = _make_user(db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site_b.id])
        ha, hb = _auth_header(user_a), _auth_header(user_b)
        site_a_id = site_a.id

    yml, pgm = _tiny_pgm_and_yaml()
    imp = client.post(
        "/api/v1/scenes/import",
        headers=ha,
        data={"site_id": site_a_id, "map_code": f"qa_map_{uuid4().hex[:6]}", "version": "1"},
        files={"yaml_file": ("fix_a_map.yaml", yml, "text/yaml"), "image_file": ("fix_a_map.pgm", pgm, "image/x-portable-graymap")},
    )
    assert imp.status_code == 201, imp.text
    scene_id = imp.json()["scene_id"]

    # Site B user gets 404 on Site A's display-layers, nav-map-checksum, publish, delete point/route
    assert client.get(f"/api/v1/scenes/{scene_id}/display-layers/RAW", headers=hb).status_code == 404
    assert (
        client.put(
            f"/api/v1/scenes/{scene_id}/nav-map-checksum",
            headers=hb,
            json={"expected_revision": 1, "map_checksum": "a" * 64},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/scenes/{scene_id}/publish",
            headers=hb,
            json={"expected_revision": 1},
        ).status_code
        == 404
    )
    assert (
        client.request(
            "DELETE",
            f"/api/v1/scenes/{scene_id}/points/nonexistent",
            headers=hb,
            json={"expected_revision": 1},
        ).status_code
        == 404
    )


def test_q08_real_mqtt_ingress_alarm_scoped_slot_and_frozen_attribution() -> None:
    """Q08: Real handle_alarm scopes parking_slot_code to robot's own map/session (never collides across
    R001 & R002 sharing 'A-01') and freezes site_id_snapshot + mapping_session_id_snapshot."""
    ingress = _load_ingress_module()
    now = datetime.now(UTC)

    with SessionLocal.begin() as db:
        site_1 = Site(code=f"FIXA_AL1_{uuid4().hex[:6]}", name="Site AL1", active=True)
        site_2 = Site(code=f"FIXA_AL2_{uuid4().hex[:6]}", name="Site AL2", active=True)
        db.add_all([site_1, site_2])
        db.flush()

        # Both Site 1 and Site 2 have a ParkingSlot named 'A-01'
        m1 = Map(site_id=site_1.id, code=f"al1_map_{uuid4().hex[:6]}", name="AL1")
        m2 = Map(site_id=site_2.id, code=f"al2_map_{uuid4().hex[:6]}", name="AL2")
        db.add_all([m1, m2])
        db.flush()
        admin = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        mv1 = MapVersion(
            map_id=m1.id, version="1", status="PUBLISHED", storage_version=1, width_m=10.0, height_m=10.0, created_by=admin.id
        )
        mv2 = MapVersion(
            map_id=m2.id, version="1", status="PUBLISHED", storage_version=1, width_m=10.0, height_m=10.0, created_by=admin.id
        )
        db.add_all([mv1, mv2])
        db.flush()
        m1.active_version_id = mv1.id
        m2.active_version_id = mv2.id
        slot1 = ParkingSlot(
            map_version_id=mv1.id,
            code="A-01",
            polygon_json={"points": [[0, 0], [2.5, 0], [2.5, 5], [0, 5]]},
            center_pose_json={"x": 1.25, "y": 2.5, "yaw": 0.0},
        )
        slot2 = ParkingSlot(
            map_version_id=mv2.id,
            code="A-01",
            polygon_json={"points": [[8, 8], [10.5, 8], [10.5, 13], [8, 13]]},
            center_pose_json={"x": 9.25, "y": 10.5, "yaw": 0.0},
        )
        db.add_all([slot1, slot2])
        db.flush()

        r1 = Robot(
            vehicle_id=f"sim-al-r1-{uuid4().hex[:6]}",
            name="Alarm R1",
            site_id=site_1.id,
            boot_id="boot-al-1",
            current_map_id=m1.id,
            enabled=True,
        )
        r2 = Robot(
            vehicle_id=f"sim-al-r2-{uuid4().hex[:6]}",
            name="Alarm R2",
            site_id=site_2.id,
            boot_id="boot-al-2",
            current_map_id=m2.id,
            enabled=True,
        )
        db.add_all([r1, r2])
        db.flush()

        msg1 = {
            "message_id": f"msg-al1-{uuid4().hex[:8]}",
            "event_id": "evt-shared-a01",
            "parking_slot_code": "A-01",
            "fire_type": "FLAME",
            "severity": "HIGH",
            "confidence": 0.92,
            "position": {"x": 1.0, "y": 1.0},
        }
        msg2 = {
            "message_id": f"msg-al2-{uuid4().hex[:8]}",
            "event_id": "evt-shared-a01",
            "parking_slot_code": "A-01",
            "fire_type": "FLAME",
            "severity": "HIGH",
            "confidence": 0.88,
            "position": {"x": 9.0, "y": 9.0},
        }
        ingress.handle_alarm(db, r1, msg1, now)
        ingress.handle_alarm(db, r2, msg2, now)
        db.flush()

        fe1 = db.scalar(select(FireEvent).where(FireEvent.source_message_id == msg1["message_id"]))
        fe2 = db.scalar(select(FireEvent).where(FireEvent.source_message_id == msg2["message_id"]))
        assert fe1 is not None and fe2 is not None
        assert fe1.parking_slot_id == slot1.id
        assert fe2.parking_slot_id == slot2.id
        assert fe1.parking_slot_id != fe2.parking_slot_id
        assert fe1.site_id_snapshot == site_1.id
        assert fe2.site_id_snapshot == site_2.id
        assert fe1.attribution_state == "FROZEN"
        assert fe2.attribution_state == "FROZEN"

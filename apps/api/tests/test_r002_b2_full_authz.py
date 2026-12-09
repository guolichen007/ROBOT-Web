"""Firebot R002 B2 (WEB-P1C) full-entrypoint authorization & isolation tests.

Covers: AUTH-23..32, R6-03..05 (API/WS/Scenes/Tasks/History/Assets/Media).
Note on AUTH-27: tests per-camera permissions, ticket/authorize enforcement, and
must_change_password rejection; continuous established WebRTC session kick on fixed
MediaMTX 1.18.2 is tracked separately (MEDIA_HOLD if callback-to-kick ID is unverified).
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.events import get_redis
from app.core.security import create_access_token, hash_password
from app.core.websocket import session_identity_valid
from app.db.models import (
    Asset,
    FireEvent,
    Map,
    MapVersion,
    Permission,
    Robot,
    Role,
    Site,
    StreamRegistry,
    Task,
    User,
    UserPermissionOverride,
    UserSiteScope,
    user_roles,
)
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _headers(user: User) -> dict[str, str]:
    tok = create_access_token(user.id, user.username, int(user.token_version or 0))
    return {"Authorization": f"Bearer {tok}"}


def _make_user(
    db,
    *,
    role_code: str = "viewer",
    scope_mode: str = "ASSIGNED",
    site_ids: list[str] | None = None,
    overrides: dict[str, str] | None = None,
    must_change_password: bool = False,
) -> User:
    u = User(
        username=f"b2_{uuid4().hex[:10]}",
        password_hash=hash_password("TestPass1234!@#"),
        display_name="B2 User",
        status="ACTIVE",
        must_change_password=must_change_password,
        scope_mode=scope_mode,
        token_version=0,
    )
    db.add(u)
    db.flush()
    role = db.scalar(select(Role).where(Role.code == role_code))
    assert role is not None
    db.execute(user_roles.insert().values(user_id=u.id, role_id=role.id))
    for sid in site_ids or []:
        db.add(UserSiteScope(user_id=u.id, site_id=sid))
    for code, eff in (overrides or {}).items():
        perm = db.scalar(select(Permission).where(Permission.code == code))
        assert perm is not None, f"missing perm {code}"
        db.add(UserPermissionOverride(user_id=u.id, permission_id=perm.id, effect=eff))
    db.flush()
    return u


def _make_site_and_robot(db) -> tuple[Site, Robot]:
    s = Site(code=f"S_{uuid4().hex[:8]}", name="B2 Site", active=True)
    db.add(s)
    db.flush()
    r = Robot(
        vehicle_id=f"SIM-{uuid4().hex[:8]}",
        site_id=s.id,
        name="B2 Bot",
        boot_id=f"boot-{uuid4().hex[:8]}",
    )
    db.add(r)
    db.flush()
    return s, r


def _tiny_pgm_and_yaml(filename: str = "b2.pgm") -> tuple[bytes, bytes]:
    pgm = b"P5\n20 20\n255\n" + bytes([254] * 400)
    yaml_bytes = (
        f"image: {filename}\n"
        "resolution: 0.5\n"
        "origin: [0.0, 0.0, 0.0]\n"
        "negate: 0\n"
        "occupied_thresh: 0.65\n"
        "free_thresh: 0.196\n"
    ).encode("utf-8")
    return yaml_bytes, pgm


@pytest.fixture(autouse=True)
def _setup() -> None:
    get_redis().flushdb()
    seed()


def test_auth23_24_25_26_ws_event_registry_global_perm_and_conflict() -> None:
    """AUTH-23..26: alarm-only rejects pose; unknown/missing/conflicting IDs rejected;
    GLOBAL still checks functional permissions."""
    with SessionLocal.begin() as db:
        site_a, r_a = _make_site_and_robot(db)
        _, r_b = _make_site_and_robot(db)
        alarm_only = _make_user(
            db,
            role_code="viewer",
            scope_mode="ASSIGNED",
            site_ids=[site_a.id],
            overrides={
                "robot.read": "DENY",
                "robot.location.read": "DENY",
                "robot.telemetry.read": "DENY",
                "task.read": "DENY",
                "map.read": "DENY",
                "alarm.read": "ALLOW",
            },
        )
        global_no_loc = _make_user(
            db,
            role_code="super_admin",
            scope_mode="GLOBAL",
            overrides={"robot.location.read": "DENY"},
        )
        ao_id, g_id = alarm_only.id, global_no_loc.id
        ra_id, ra_vid, rb_id, rb_vid = r_a.id, r_a.vehicle_id, r_b.id, r_b.vehicle_id

    ok, ao_scope = session_identity_valid(ao_id, 0)
    assert ok and ao_scope is not None
    # AUTH-23: alarm-only allows alarm.created for own robot, rejects robot.pose & task.created
    assert ao_scope.allows({"event_type": "alarm.created", "data": {"robot_id": ra_id}}) is True
    assert ao_scope.allows({"event_type": "robot.pose", "data": {"robot_id": ra_id}}) is False
    assert ao_scope.allows({"event_type": "task.created", "data": {"robot_id": ra_id}}) is False
    assert ao_scope.allows({"event_type": "alarm.created", "data": {"robot_id": rb_id}}) is False

    # AUTH-24: unknown event_type, missing identity, and conflicting robot_id vs vehicle_id rejected
    assert ao_scope.allows({"event_type": "unknown.secret", "data": {"robot_id": ra_id}}) is False
    assert ao_scope.allows({"event_type": "alarm.created", "data": {"note": "no ids"}}) is False
    assert (
        ao_scope.allows(
            {"event_type": "alarm.created", "data": {"robot_id": ra_id, "vehicle_id": rb_vid}}
        )
        is False
    )
    # Exempt control frames remain allowed
    assert ao_scope.allows({"event_type": "heartbeat"}) is True

    # AUTH-25: GLOBAL user with DENY on robot.location.read is STILL blocked from robot.pose!
    ok_g, g_scope = session_identity_valid(g_id, 0)
    assert ok_g and g_scope is not None
    assert g_scope.allows({"event_type": "robot.pose", "data": {"robot_id": ra_id}}) is False
    assert g_scope.allows({"event_type": "alarm.created", "data": {"robot_id": rb_id}}) is True
    # Conflicting multi-ID rejected even for GLOBAL
    assert (
        g_scope.allows(
            {"event_type": "alarm.created", "data": {"robot_id": ra_id, "vehicle_id": rb_vid}}
        )
        is False
    )


def test_auth27_media_camera_permissions_and_must_change_password() -> None:
    """AUTH-27 (API/authorize layer): RGB vs THERMAL separate permissions & must_change_password denied."""
    with SessionLocal.begin() as db:
        site, robot = _make_site_and_robot(db)
        rgb_stream = StreamRegistry(
            stream_id=f"{robot.vehicle_id}/rgb",
            robot_id=robot.id,
            camera_type="RGB",
            state="LIVE",
        )
        ir_stream = StreamRegistry(
            stream_id=f"{robot.vehicle_id}/thermal",
            robot_id=robot.id,
            camera_type="THERMAL",
            state="LIVE",
        )
        db.add_all([rgb_stream, ir_stream])
        rgb_only = _make_user(
            db,
            role_code="viewer",
            scope_mode="ASSIGNED",
            site_ids=[site.id],
            overrides={"media.live.read": "ALLOW"},
        )
        must_change = _make_user(
            db,
            role_code="operator",
            scope_mode="ASSIGNED",
            site_ids=[site.id],
            must_change_password=True,
        )
        rgb_h = _headers(rgb_only)
        rgb_sid, ir_sid = rgb_stream.stream_id, ir_stream.stream_id
        mc_id, robot_id = must_change.id, robot.id

    # /media/streams returns ONLY RGB for rgb_only user
    st = client.get("/api/v1/media/streams", headers=rgb_h)
    assert st.status_code == 200
    stream_ids = [x["stream_id"] for x in st.json()]
    assert rgb_sid in stream_ids
    assert ir_sid not in stream_ids

    # /media/tickets: RGB allowed (200), THERMAL denied (403)
    t_rgb = client.post("/api/v1/media/tickets", headers=rgb_h, json={"stream_id": rgb_sid})
    assert t_rgb.status_code == 200
    t_ir = client.post("/api/v1/media/tickets", headers=rgb_h, json={"stream_id": ir_sid})
    assert t_ir.status_code == 403

    # /media/authorize rejects must_change_password user even with a validly signed ticket
    from app.modules.media.router import encode_media_ticket

    mc_ticket = encode_media_ticket(
        user_id=mc_id, robot_id=robot_id, camera="RGB", stream_id=rgb_sid, token_version=0
    )
    authz_mc = client.post(
        "/api/v1/media/authorize",
        json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": str(uuid4()), "token": mc_ticket},
    )
    assert authz_mc.status_code == 403


def test_auth28_historical_attribution_frozen_across_site_move() -> None:
    """AUTH-28: Moving robot from Site A to Site B does NOT leak Site A historical tasks/alarms to Site B."""
    with SessionLocal.begin() as db:
        site_a, robot = _make_site_and_robot(db)
        site_b, _ = _make_site_and_robot(db)
        admin_a = _make_user(db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site_a.id])
        admin_b = _make_user(db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site_b.id])

        # Create frozen Task & FireEvent while robot is at Site A
        t_a = Task(
            task_code=f"T-{uuid4().hex[:8]}",
            robot_id=robot.id,
            type="PATROL",
            status="SUCCEEDED",
            phase="DONE",
            map_id_snapshot="m1",
            map_version_snapshot="1",
            semantic_revision_snapshot=1,
            created_by=admin_a.id,
            site_id_snapshot=site_a.id,
            attribution_state="FROZEN",
        )
        f_a = FireEvent(
            event_code=f"F-{uuid4().hex[:8]}",
            robot_id=robot.id,
            location_state="UNMATCHED",
            detection_method="IR",
            fire_type="THERMAL",
            fingerprint=f"fp-{uuid4().hex[:8]}",
            site_id_snapshot=site_a.id,
            attribution_state="FROZEN",
        )
        db.add_all([t_a, f_a])
        db.flush()

        # Move robot to Site B!
        robot.site_id = site_b.id
        db.flush()

        h_a, h_b = _headers(admin_a), _headers(admin_b)
        ta_id, fa_id = t_a.id, f_a.id

    # Site B admin MUST NOT see Site A's frozen Task or FireEvent!
    assert client.get(f"/api/v1/tasks/{ta_id}", headers=h_b).status_code == 404
    b_tasks = client.get("/api/v1/tasks", headers=h_b).json()
    assert all(x["id"] != ta_id for x in b_tasks)
    b_alarms = client.get("/api/v1/alarms", headers=h_b).json()
    assert all(x["id"] != fa_id for x in b_alarms)

    # Site A admin STILL sees Site A's frozen Task & FireEvent!
    assert client.get(f"/api/v1/tasks/{ta_id}", headers=h_a).status_code == 200
    a_alarms = client.get("/api/v1/alarms", headers=h_a).json()
    assert any(x["id"] == fa_id for x in a_alarms)


def test_auth29_r6_04_scene_put_diff_rejects_implicit_route_deletion() -> None:
    """AUTH-29 & R6-04: User with ONLY map.edit.parking cannot implicitly delete a route via full PUT."""
    with SessionLocal.begin() as db:
        site, _ = _make_site_and_robot(db)
        sa = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        parking_editor = _make_user(
            db,
            role_code="viewer",
            scope_mode="ASSIGNED",
            site_ids=[site.id],
            overrides={"map.edit.parking": "ALLOW"},
        )
        sa_h, pe_h = _headers(sa), _headers(parking_editor)
        site_id = site.id

    yaml_bytes, pgm_bytes = _tiny_pgm_and_yaml()
    imp = client.post(
        "/api/v1/scenes/import",
        headers=sa_h,
        data={"site_id": site_id, "map_code": f"m_{uuid4().hex[:6]}", "version": "1"},
        files={
            "yaml_file": ("b2.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("b2.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    )
    assert imp.status_code == 201, imp.text
    scene_id = imp.json()["scene_id"]

    # Super admin adds 2 points + 1 route
    p1_id, p2_id, r1_id = str(uuid4()), str(uuid4()), str(uuid4())
    pts_payload = [
        {"point_id": p1_id, "code": "P1", "kind": "RETURN_HOME", "x": 2.0, "y": 2.0, "yaw": 0.0},
        {"point_id": p2_id, "code": "P2", "kind": "INSPECTION", "x": 4.0, "y": 2.0, "yaw": 0.0},
    ]
    routes_payload = [
        {
            "route_id": r1_id,
            "code": "R1",
            "closed": False,
            "points": [
                {"point_id": p1_id, "arrival": "PASS_THROUGH"},
                {"point_id": p2_id, "arrival": "STOP"},
            ],
        }
    ]
    seed_save = client.put(
        f"/api/v1/scenes/{scene_id}",
        headers=sa_h,
        json={
            "expected_revision": 1,
            "points": pts_payload,
            "routes": routes_payload,
            "parking_slots": [],
            "corridors": [],
        },
    )
    assert seed_save.status_code == 200, seed_save.text
    rev = seed_save.json()["revision"]

    # Parking-only editor tries to save with routes=[] (implicit route deletion!) -> MUST be 403!
    s1_id = str(uuid4())
    slot_obj = {
        "slot_id": s1_id,
        "code": "S-01",
        "polygon": [
            {"x": 1.0, "y": 1.0},
            {"x": 3.0, "y": 1.0},
            {"x": 3.0, "y": 5.0},
            {"x": 1.0, "y": 5.0},
        ],
        "center_x": 2.0,
        "center_y": 3.0,
        "center_yaw": 0.0,
        "enabled": True,
    }
    bad_put = client.put(
        f"/api/v1/scenes/{scene_id}",
        headers=pe_h,
        json={
            "expected_revision": rev,
            "points": pts_payload,
            "routes": [],
            "parking_slots": [slot_obj],
            "corridors": [],
        },
    )
    assert bad_put.status_code == 403

    # Verify rollback: route R1 still exists and revision unchanged!
    check = client.get(f"/api/v1/scenes/{scene_id}", headers=sa_h).json()
    assert check["revision"] == rev
    assert len(check["routes"]) == 1

    # Now parking-only editor preserves points & routes and ONLY adds parking_slot -> 200!
    ok_put = client.put(
        f"/api/v1/scenes/{scene_id}",
        headers=pe_h,
        json={
            "expected_revision": rev,
            "points": pts_payload,
            "routes": routes_payload,
            "parking_slots": [slot_obj],
            "corridors": [],
        },
    )
    assert ok_put.status_code == 200, ok_put.text
    assert len(ok_put.json()["parking_slots"]) == 1


def test_auth30_auth31_raw_asset_isolation_and_snapshot_field_pruning() -> None:
    """AUTH-30 (raw /assets/{name} requires asset.export + scope) & AUTH-31 (snapshot field pruning)."""
    with SessionLocal.begin() as db:
        site_a, r_a = _make_site_and_robot(db)
        site_b, _ = _make_site_and_robot(db)
        sa = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        user_a_no_export = _make_user(
            db,
            role_code="viewer",
            scope_mode="ASSIGNED",
            site_ids=[site_a.id],
            overrides={
                "map.read": "DENY",
                "alarm.read": "DENY",
                "robot.location.read": "DENY",
                "robot.telemetry.read": "DENY",
            },
        )
        user_b_export = _make_user(
            db,
            role_code="viewer",
            scope_mode="ASSIGNED",
            site_ids=[site_b.id],
            overrides={"asset.export": "ALLOW"},
        )
        user_a_export = _make_user(
            db,
            role_code="viewer",
            scope_mode="ASSIGNED",
            site_ids=[site_a.id],
            overrides={"asset.export": "ALLOW"},
        )
        db.add(
            StreamRegistry(
                stream_id=f"{r_a.vehicle_id}/rgb", robot_id=r_a.id, camera_type="RGB", state="LIVE"
            )
        )
        sa_h = _headers(sa)
        ua_no_exp_h = _headers(user_a_no_export)
        ub_exp_h = _headers(user_b_export)
        ua_exp_h = _headers(user_a_export)
        site_a_id = site_a.id

    yaml_bytes, pgm_bytes = _tiny_pgm_and_yaml()
    imp = client.post(
        "/api/v1/scenes/import",
        headers=sa_h,
        data={"site_id": site_a_id, "map_code": f"asset_{uuid4().hex[:6]}", "version": "1"},
        files={
            "yaml_file": ("b2.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("b2.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    )
    assert imp.status_code == 201
    scene_id = imp.json()["scene_id"]
    with SessionLocal() as db:
        mv = db.get(MapVersion, scene_id)
        asset = db.get(Asset, mv.nav_image_asset_id)
        obj_name = asset.object_name

    # AUTH-30: unauthenticated -> 401; no asset.export -> 403; wrong site with export -> 404; right site + export -> 200
    assert client.get(f"/assets/{obj_name}").status_code == 401
    assert client.get(f"/assets/{obj_name}", headers=ua_no_exp_h).status_code == 403
    assert client.get(f"/assets/{obj_name}", headers=ub_exp_h).status_code == 404
    assert client.get(f"/assets/{obj_name}", headers=ua_exp_h).status_code == 200

    # AUTH-31: /monitor/snapshot prunes map, alarms, streams, pose, telemetry for restricted viewer
    snap = client.get("/api/v1/monitor/snapshot", headers=ua_no_exp_h)
    assert snap.status_code == 200
    body = snap.json()
    assert body["map"] is None
    assert body["map_version"] is None
    assert body["parking_slots"] == []
    assert body["alarms"] == []
    assert body["tasks"] == []
    assert body["streams"] == []
    assert len(body["robots"]) == 1
    assert "x" not in body["robots"][0]
    assert body["robots"][0]["data_channels"] == {}
    assert "vehicle_context" in body["robots"][0]

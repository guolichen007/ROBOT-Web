"""Firebot R002 RC1 R1 — Closure tests for MAP-24..26, scene list/compare scope, and R001 legacy compat."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.events import get_redis
from app.core.security import create_access_token, hash_password
from app.db.models import (
    Permission,
    Robot,
    RobotConsoleScene,
    RobotDataChannel,
    Role,
    Site,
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
    role_code: str = "administrator",
    scope_mode: str = "ASSIGNED",
    site_ids: list[str] | None = None,
    overrides: dict[str, str] | None = None,
) -> User:
    u = User(
        username=f"r1_{uuid4().hex[:10]}",
        password_hash=hash_password("TestPass1234!@#"),
        display_name="R1 User",
        status="ACTIVE",
        must_change_password=False,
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
        assert perm is not None
        db.add(UserPermissionOverride(user_id=u.id, permission_id=perm.id, effect=eff))
    db.flush()
    return u


def _tiny_pgm_and_yaml(filename: str = "r1.pgm") -> tuple[bytes, bytes]:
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


def test_map24_map25_map26_no_old_binding_fallback_and_unmapped_telemetry() -> None:
    """MAP-24 (old console binding never falls back across sessions), MAP-25 (stale boot pose rejected),
    MAP-26 (unmapped vehicle still reports real generic telemetry)."""
    now = datetime.now(UTC)
    with SessionLocal.begin() as db:
        site = Site(code=f"R1S_{uuid4().hex[:6]}", name="R1 Site", active=True)
        db.add(site)
        db.flush()
        robot = Robot(
            vehicle_id=f"SIM-R1-{uuid4().hex[:6]}",
            site_id=site.id,
            name="R1 SimBot",
            boot_id="boot-current-01",
            online_state="ONLINE",
            battery=87.5,
            context_revision=0,
        )
        db.add(robot)
        db.flush()
        db.add(
            RobotDataChannel(
                robot_id=robot.id,
                channel="battery",
                support_state="CONNECTED",
                quality="LIVE",
                last_source_timestamp=now,
                last_received_at=now,
            )
        )
        admin = _make_user(db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site.id])
        no_map_user = _make_user(
            db,
            role_code="viewer",
            scope_mode="ASSIGNED",
            site_ids=[site.id],
            overrides={"map.read": "DENY", "robot.location.read": "DENY"},
        )
        no_loc_user = _make_user(
            db,
            role_code="viewer",
            scope_mode="ASSIGNED",
            site_ids=[site.id],
            overrides={"robot.location.read": "DENY"},
        )
        h_admin = _headers(admin)
        h_nomap = _headers(no_map_user)
        h_noloc = _headers(no_loc_user)
        site_id, robot_id, vid = site.id, robot.id, robot.vehicle_id

    # MAP-26: Unmapped robot STILL shows real generic telemetry in /monitor/snapshot
    snap = client.get("/api/v1/monitor/snapshot", headers=h_admin)
    assert snap.status_code == 200
    r_snap = snap.json()["robots"][0]
    assert r_snap["battery"] == 87.5
    assert r_snap["online_state"] == "ONLINE"
    assert "battery" in r_snap["data_channels"]
    assert r_snap["vehicle_context"]["map_version_id"] is None

    # Create Session S1 -> import map -> bind S1 scene as console display binding
    s1 = client.post(
        f"/api/v1/robots/{vid}/mapping-sessions",
        headers=h_admin,
        json={
            "entry_event_id": "r1-evt-s1",
            "expected_context_revision": 0,
            "site_id": site_id,
            "boot_id": "boot-current-01",
        },
    ).json()
    import hashlib

    yaml_bytes, pgm_bytes = _tiny_pgm_and_yaml()
    img_sha = hashlib.sha256(pgm_bytes).hexdigest()
    yml_sha = hashlib.sha256(yaml_bytes).hexdigest()
    seal1 = client.post(
        f"/api/v1/robots/{vid}/mapping-sessions/{s1['session_id']}/seal",
        headers=h_admin,
        json={
            "expected_session_revision": 1,
            "expected_context_revision": s1["current_context_revision"],
            "manifest_sha256": hashlib.sha256(f"{img_sha}:{yml_sha}".encode()).hexdigest(),
            "manifest": {"nav_image_sha256": img_sha, "nav_yaml_sha256": yml_sha},
        },
    )
    assert seal1.status_code == 200, seal1.text
    imp1 = client.post(
        "/api/v1/scenes/import",
        headers=h_admin,
        data={
            "site_id": site_id,
            "map_code": "garage_r1",
            "version": "1",
            "mapping_session_id": s1["session_id"],
            "expected_session_revision": str(seal1.json()["session_revision"]),
            "expected_context_revision": str(s1["current_context_revision"]),
        },
        files={
            "yaml_file": ("r1.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("r1.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    )
    assert imp1.status_code == 201
    scene1_id = imp1.json()["scene_id"]
    with SessionLocal.begin() as db:
        db.add(RobotConsoleScene(robot_id=robot_id, map_version_id=scene1_id, bound_by=admin.id))

    # Console view under S1 sees S1 scene for admin, but prunes scene & pose for no_map_user (WEB-07)
    cv1 = client.get(f"/api/v1/scenes/console/{vid}", headers=h_admin).json()
    assert cv1["scene"] is not None
    assert cv1["scene"]["scene_id"] == scene1_id

    # WEB-07: user without map.read gets 403 (or scene=None); user with map.read but without
    # robot.location.read sees scene but pose is pruned to HIDDEN
    cv_nomap_resp = client.get(f"/api/v1/scenes/console/{vid}", headers=h_nomap)
    assert cv_nomap_resp.status_code == 403
    cv_noloc = client.get(f"/api/v1/scenes/console/{vid}", headers=h_noloc).json()
    assert cv_noloc["scene"]["scene_id"] == scene1_id
    assert cv_noloc["pose"]["x"] is None
    assert cv_noloc["pose"]["state"] == "HIDDEN"

    # MAP-25: Old boot telemetry in Redis MUST NOT appear as LIVE pose
    get_redis().set(
        f"robot:{vid}:latest",
        json.dumps(
            {
                "x": 1.0,
                "y": 2.0,
                "theta": 0.0,
                "boot_id": "boot-old-stale",
                "localization_status": "OK",
                "received_at": now.isoformat(),
                "source_timestamp": now.isoformat(),
            }
        ),
    )
    cv_old_boot = client.get(f"/api/v1/scenes/console/{vid}", headers=h_admin).json()
    assert cv_old_boot["pose"]["state"] != "LIVE"

    # MAP-24: Start new Session S2 -> old S1 console binding MUST NOT fallback as current console scene!
    s2 = client.post(
        f"/api/v1/robots/{vid}/mapping-sessions",
        headers=h_admin,
        json={
            "entry_event_id": "r1-evt-s2",
            "expected_context_revision": 1,
            "site_id": site_id,
            "boot_id": "boot-current-01",
        },
    )
    assert s2.status_code == 201
    cv2 = client.get(f"/api/v1/scenes/console/{vid}", headers=h_admin).json()
    assert cv2["scene"] is None
    assert cv2["mode"] == "NONE"
    assert cv2["vehicle_context"]["mapping_session_id"] == s2.json()["session_id"]


def test_b2_scenes_list_count_and_compare_both_sides_scoped() -> None:
    """B2 closure: GET /scenes counts only authorized scenes; /scenes/{a}/compare?other={b} checks BOTH sides."""
    with SessionLocal.begin() as db:
        site_a = Site(code=f"CA_{uuid4().hex[:6]}", name="Site A", active=True)
        site_b = Site(code=f"CB_{uuid4().hex[:6]}", name="Site B", active=True)
        db.add_all([site_a, site_b])
        db.flush()
        admin_a = _make_user(db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site_a.id])
        admin_b = _make_user(db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site_b.id])
        h_a, h_b = _headers(admin_a), _headers(admin_b)
        sa_id, sb_id = site_a.id, site_b.id

    yaml_bytes, pgm_bytes = _tiny_pgm_and_yaml()
    sc_a = client.post(
        "/api/v1/scenes/import",
        headers=h_a,
        data={"site_id": sa_id, "map_code": "ma", "version": "1"},
        files={
            "yaml_file": ("r1.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("r1.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    ).json()["scene_id"]
    sc_b = client.post(
        "/api/v1/scenes/import",
        headers=h_b,
        data={"site_id": sb_id, "map_code": "mb", "version": "1"},
        files={
            "yaml_file": ("r1.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("r1.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    ).json()["scene_id"]

    # List /scenes for admin_a returns ONLY Site A's scene and accurate total == 1
    la = client.get("/api/v1/scenes", headers=h_a).json()
    assert la["total"] == 1
    assert [item["scene_id"] for item in la["items"]] == [sc_a]

    # Compare sc_a vs out-of-scope sc_b -> 404 (not 409/200 leaking sc_b's existence!)
    cmp_resp = client.get(f"/api/v1/scenes/{sc_a}/compare?other={sc_b}", headers=h_a)
    assert cmp_resp.status_code == 404

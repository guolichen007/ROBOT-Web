"""Firebot R002 B1 (WEB-P1A/B) real PostgreSQL contract & concurrency tests.

Covers: AUTH-17..22, MAP-16..20, R6-01..03 (applicable), D01..06.
Runs strictly against isolated test PostgreSQL & Redis; zero production or vehicle access.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.dependencies import AuthContext, build_auth_context, load_permissions
from app.core.events import get_redis
from app.core.scope import scoped_robot_ids
from app.core.security import create_access_token, hash_password
from app.db.models import (
    Map,
    MapVersion,
    MappingSession,
    Permission,
    Robot,
    RobotBootSession,
    RobotConsoleScene,
    Role,
    Site,
    Task,
    User,
    UserPermissionOverride,
    UserSiteScope,
    user_roles,
)
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app
from app.modules.admin.authz_service import apply_user_authorization
from app.modules.scenes.mapping_sessions import apply_validation_result, build_vehicle_context

client = TestClient(app)


def _token_for(user: User) -> str:
    return create_access_token(user.id, user.username, int(user.token_version or 0))


def _auth_header(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token_for(user)}"}


def _make_user(
    db,
    *,
    role_code: str = "viewer",
    scope_mode: str = "ASSIGNED",
    site_ids: list[str] | None = None,
) -> User:
    u = User(
        username=f"u_{uuid4().hex[:10]}",
        password_hash=hash_password("TestPass1234!@#"),
        display_name="Test User",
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
    db.flush()
    return u


def _make_site_and_robot(db, *, boot_id: str | None = None) -> tuple[Site, Robot]:
    s = Site(code=f"SITE_{uuid4().hex[:8]}", name="Test Site", active=True)
    db.add(s)
    db.flush()
    r = Robot(
        vehicle_id=f"SIM-{uuid4().hex[:8]}",
        site_id=s.id,
        name="Synthetic Bot",
        boot_id=boot_id or f"boot-{uuid4().hex[:8]}",
        context_revision=0,
    )
    db.add(r)
    db.flush()
    return s, r


def _tiny_pgm_and_yaml(filename: str = "b1_map.pgm") -> tuple[bytes, bytes]:
    # Valid 4x4 P5 PGM + ROS map YAML
    pgm = b"P5\n4 4\n255\n" + bytes([254] * 16)
    yaml_bytes = (
        f"image: {filename}\n"
        "resolution: 0.05\n"
        "origin: [0.0, 0.0, 0.0]\n"
        "negate: 0\n"
        "occupied_thresh: 0.65\n"
        "free_thresh: 0.196\n"
    ).encode("utf-8")
    return yaml_bytes, pgm


@pytest.fixture(autouse=True)
def _ensure_seeded() -> None:
    get_redis().flushdb()
    seed()


def test_auth17_auth18_seed_twice_preserves_explicit_deny_and_allow_overrides() -> None:
    """AUTH-17 & AUTH-18: seed() twice never resurrects DENY; explicit ALLOW/DENY survives; 422 on invalid effect."""
    with SessionLocal.begin() as db:
        super_admin = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        target = _make_user(db, role_code="viewer", scope_mode="ASSIGNED")
        sa_headers = _auth_header(super_admin)
        target_id = target.id

    # Invalid override effect -> 422
    bad = client.put(
        f"/api/v1/admin/users/{target_id}/authorization",
        headers=sa_headers,
        json={
            "expected_authz_revision": 0,
            "role_codes": ["viewer"],
            "overrides": [{"code": "map.read", "effect": "GRANT"}],
            "scope_mode": "ASSIGNED",
            "site_ids": [],
            "robot_ids": [],
            "reason": "bad effect test",
        },
    )
    assert bad.status_code == 422

    # Unknown permission code -> 422
    bad2 = client.put(
        f"/api/v1/admin/users/{target_id}/authorization",
        headers=sa_headers,
        json={
            "expected_authz_revision": 0,
            "role_codes": ["viewer"],
            "overrides": [{"code": "nonexistent.perm", "effect": "ALLOW"}],
            "scope_mode": "ASSIGNED",
            "site_ids": [],
            "robot_ids": [],
            "reason": "unknown perm test",
        },
    )
    assert bad2.status_code == 422

    # Apply explicit DENY on map.read (from viewer template) + explicit ALLOW on asset.export
    resp = client.put(
        f"/api/v1/admin/users/{target_id}/authorization",
        headers=sa_headers,
        json={
            "expected_authz_revision": 0,
            "role_codes": ["viewer"],
            "overrides": [
                {"code": "map.read", "effect": "DENY"},
                {"code": "asset.export", "effect": "ALLOW"},
            ],
            "scope_mode": "ASSIGNED",
            "site_ids": [],
            "robot_ids": [],
            "reason": "explicit overrides",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "map.read" not in data["effective_permissions"]
    assert "asset.export" in data["effective_permissions"]
    assert data["authz_revision"] == 1

    # Run seed() TWICE: explicit DENY must NOT be resurrected and ALLOW must survive
    seed()
    seed()
    with SessionLocal() as db:
        eff = load_permissions(db, target_id)
        assert "map.read" not in eff
        assert "asset.export" in eff


def test_auth19_auth20_auth21_d03_d06_governance_and_settings_manage_not_global() -> None:
    """AUTH-19 (409 stale rev), AUTH-20 (escalation), AUTH-21 (old target out of scope),
    D03 (revoked token rejected), D06 (legacy endpoint bypass blocked), settings.manage != GLOBAL."""
    with SessionLocal.begin() as db:
        site_a, robot_a = _make_site_and_robot(db)
        site_b, robot_b = _make_site_and_robot(db)
        super_admin = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        site_a_admin = _make_user(
            db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site_a.id]
        )
        # User with settings.manage but ASSIGNED + empty scope MUST see 0 robots!
        empty_settings_user = _make_user(db, role_code="administrator", scope_mode="ASSIGNED")
        target_b = _make_user(
            db, role_code="viewer", scope_mode="ASSIGNED", site_ids=[site_b.id]
        )
        target_a = _make_user(
            db, role_code="viewer", scope_mode="ASSIGNED", site_ids=[site_a.id]
        )

        # Verify settings.manage no longer grants GLOBAL
        ctx_empty = build_auth_context(db, empty_settings_user)
        assert "settings.manage" in ctx_empty.permissions
        assert scoped_robot_ids(db, ctx_empty) == set()

        sa_h = _auth_header(super_admin)
        admin_a_h = _auth_header(site_a_admin)
        target_a_old_h = _auth_header(target_a)
        target_a_id, target_b_id = target_a.id, target_b.id
        site_a_id, site_b_id, robot_b_id = site_a.id, site_b.id, robot_b.id

    # AUTH-19: stale expected_authz_revision -> 409
    stale = client.put(
        f"/api/v1/admin/users/{target_a_id}/authorization",
        headers=sa_h,
        json={
            "expected_authz_revision": 99,
            "role_codes": ["viewer"],
            "overrides": [],
            "scope_mode": "ASSIGNED",
            "site_ids": [site_a_id],
            "robot_ids": [],
            "reason": "stale rev",
        },
    )
    assert stale.status_code == 409

    # AUTH-20: scoped admin cannot grant GLOBAL or cross-site vehicle scope
    esc_global = client.put(
        f"/api/v1/admin/users/{target_a_id}/authorization",
        headers=admin_a_h,
        json={
            "expected_authz_revision": 0,
            "role_codes": ["viewer"],
            "overrides": [],
            "scope_mode": "GLOBAL",
            "site_ids": [],
            "robot_ids": [],
            "reason": "escalate global",
        },
    )
    assert esc_global.status_code == 403

    esc_robot_b = client.put(
        f"/api/v1/admin/users/{target_a_id}/authorization",
        headers=admin_a_h,
        json={
            "expected_authz_revision": 0,
            "role_codes": ["viewer"],
            "overrides": [],
            "scope_mode": "ASSIGNED",
            "site_ids": [site_a_id],
            "robot_ids": [robot_b_id],
            "reason": "cross site robot",
        },
    )
    assert esc_robot_b.status_code == 403

    # AUTH-21: site_a_admin cannot manage target_b (whose OLD scope is site_b)
    oob = client.put(
        f"/api/v1/admin/users/{target_b_id}/authorization",
        headers=admin_a_h,
        json={
            "expected_authz_revision": 0,
            "role_codes": ["viewer"],
            "overrides": [],
            "scope_mode": "ASSIGNED",
            "site_ids": [site_a_id],
            "robot_ids": [],
            "reason": "hijack site b user",
        },
    )
    assert oob.status_code == 403

    # D06: legacy endpoints (/status, /reset-password, /roles) also block out-of-scope target_b!
    assert (
        client.put(
            f"/api/v1/admin/users/{target_b_id}/status",
            headers=admin_a_h,
            json={"status": "DISABLED", "reason": "bypass attempt"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/admin/users/{target_b_id}/reset-password",
            headers=admin_a_h,
            json={"new_password": "NewStrongPass999!@#"},
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"/api/v1/admin/users/{target_b_id}/roles",
            headers=admin_a_h,
            json={"role_codes": ["viewer"]},
        ).status_code
        == 403
    )

    # D03: after target_a's authorization changes, old JWT is immediately rejected (401)
    ok = client.put(
        f"/api/v1/admin/users/{target_a_id}/authorization",
        headers=sa_h,
        json={
            "expected_authz_revision": 0,
            "role_codes": ["viewer"],
            "overrides": [{"code": "robot.read", "effect": "DENY"}],
            "scope_mode": "ASSIGNED",
            "site_ids": [site_a_id],
            "robot_ids": [],
            "reason": "revoke robot.read",
        },
    )
    assert ok.status_code == 200
    assert client.get("/api/v1/robots", headers=target_a_old_h).status_code == 401


def test_auth22_concurrent_last_recoverable_super_admin_pg_barrier() -> None:
    """AUTH-22: Two concurrent PostgreSQL transactions trying to demote the last two
    recoverable GLOBAL super_admins -> exactly ONE succeeds and ONE fails with 409."""
    # Disable any other GLOBAL super_admins temporarily so only sa1 & sa2 are recoverable
    saved_ids: list[str] = []
    with SessionLocal.begin() as db:
        existing_globals = db.scalars(
            select(User).where(User.scope_mode == "GLOBAL", User.status == "ACTIVE")
        ).all()
        for u in existing_globals:
            u.status = "DISABLED"
            saved_ids.append(u.id)
        sa1 = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        sa2 = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        sa1_id, sa2_id = sa1.id, sa2.id

    barrier = threading.Barrier(2)
    results: list[tuple[str, int]] = []
    lock = threading.Lock()

    def _demote(actor_id: str, target_id: str) -> None:
        barrier.wait(timeout=10)
        try:
            with SessionLocal.begin() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                ctx = build_auth_context(db, actor)
                apply_user_authorization(
                    db,
                    auth=ctx,
                    target_user_id=target_id,
                    expected_authz_revision=0,
                    role_codes=["viewer"],
                    overrides=[],
                    scope_mode="ASSIGNED",
                    site_ids=[],
                    robot_ids=[],
                    reason="concurrent demote",
                    audit_meta={},
                )
            with lock:
                results.append((target_id, 200))
        except Exception as exc:
            code = getattr(exc, "status_code", 500)
            with lock:
                results.append((target_id, code))

    try:
        t1 = threading.Thread(target=_demote, args=(sa1_id, sa2_id))
        t2 = threading.Thread(target=_demote, args=(sa2_id, sa1_id))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)
        statuses = sorted(code for _, code in results)
        # Either (200, 409) or (200, 401/403) if the loser was demoted before recheck;
        # critically, NEVER (200, 200) — at least one recoverable super_admin MUST survive!
        assert statuses[0] == 200
        assert statuses[1] in (401, 403, 409)
    finally:
        with SessionLocal.begin() as db:
            for uid in saved_ids:
                u = db.get(User, uid)
                if u:
                    u.status = "ACTIVE"


def test_map16_to_map20_d01_d02_d04_d05_r6_01_02_mapping_sessions_and_map_identity() -> None:
    """MAP-16..20, D01, D02, D04, D05, R6-01, R6-02 with real PostgreSQL concurrency."""
    with SessionLocal.begin() as db:
        site, robot = _make_site_and_robot(db, boot_id="boot-live-001")
        # Record an older ended boot session (for D04)
        db.add(
            RobotBootSession(
                robot_id=robot.id,
                boot_id="boot-old-ended",
                ended_at=datetime.now(UTC),
            )
        )
        admin = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        headers = _auth_header(admin)
        site_id, robot_id, vehicle_id = site.id, robot.id, robot.vehicle_id

    # D04: stale/ended boot_id rejected with 409
    stale_boot = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions",
        headers=headers,
        json={
            "entry_event_id": "evt-stale-boot",
            "expected_context_revision": 0,
            "site_id": site_id,
            "boot_id": "boot-old-ended",
        },
    )
    assert stale_boot.status_code == 409

    # MAP-16: Concurrent different entry_event_ids under PostgreSQL barrier -> 1x201, 1x409
    barrier = threading.Barrier(2)
    conc_results: list[int] = []
    rlock = threading.Lock()

    def _create_evt(evt_id: str) -> None:
        barrier.wait(timeout=10)
        r = client.post(
            f"/api/v1/robots/{vehicle_id}/mapping-sessions",
            headers=headers,
            json={
                "entry_event_id": evt_id,
                "expected_context_revision": 0,
                "site_id": site_id,
                "boot_id": "boot-live-001",
            },
        )
        with rlock:
            conc_results.append(r.status_code)

    t1 = threading.Thread(target=_create_evt, args=("evt-race-1",))
    t2 = threading.Thread(target=_create_evt, args=("evt-race-2",))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert sorted(conc_results) == [201, 409]

    # Identify winning session
    with SessionLocal() as db:
        r_row = db.get(Robot, robot_id)
        assert r_row is not None and r_row.current_mapping_session_id is not None
        s1 = db.get(MappingSession, r_row.current_mapping_session_id)
        assert s1 is not None
        s1_id, s1_evt, s1_frame = s1.id, s1.entry_event_id, s1.frame_instance_id
        rev1 = int(r_row.context_revision)

    # MAP-17: Same entry_event_id with different params -> 409; same params -> replay
    conflict = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions",
        headers=headers,
        json={
            "entry_event_id": s1_evt,
            "expected_context_revision": rev1,
            "site_id": site_id,
            "boot_id": "boot-live-001",
            "config_json": {"mutated": True},
        },
    )
    assert conflict.status_code == 409

    replay = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions",
        headers=headers,
        json={
            "entry_event_id": s1_evt,
            "expected_context_revision": 0,
            "site_id": site_id,
            "boot_id": "boot-live-001",
        },
    )
    assert replay.status_code == 201
    assert replay.json()["replayed"] is True
    assert replay.json()["is_current"] is True
    assert replay.json()["session_id"] == s1_id

    # Seal S1 with real manifest hashes of PGM/YAML bytes and import map with user map_code="garage_main"
    import hashlib

    yaml_bytes, pgm_bytes = _tiny_pgm_and_yaml()
    real_img_sha = hashlib.sha256(pgm_bytes).hexdigest()
    real_yaml_sha = hashlib.sha256(yaml_bytes).hexdigest()
    seal1 = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions/{s1_id}/seal",
        headers=headers,
        json={
            "expected_session_revision": 1,
            "expected_context_revision": rev1,
            "manifest_sha256": hashlib.sha256(f"{real_img_sha}:{real_yaml_sha}".encode()).hexdigest(),
            "manifest": {
                "roles": ["pgm", "yaml"],
                "nav_image_sha256": real_img_sha,
                "nav_yaml_sha256": real_yaml_sha,
            },
        },
    )
    assert seal1.status_code == 200, seal1.text
    s1_rev_after_seal = seal1.json()["session_revision"]

    imp1 = client.post(
        "/api/v1/scenes/import",
        headers=headers,
        data={
            "site_id": site_id,
            "map_code": "garage_main",
            "version": "1",
            "mapping_session_id": s1_id,
            "expected_session_revision": str(s1_rev_after_seal),
            "expected_context_revision": str(rev1),
        },
        files={
            "yaml_file": ("b1_map.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("b1_map.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    )
    assert imp1.status_code == 201, imp1.text
    imp1_data = imp1.json()
    assert imp1_data["map_code"] == f"m-{s1_id.replace('-', '')}"
    assert imp1_data["source_map_code"] == "garage_main"
    assert imp1_data["mapping_session_id"] == s1_id

    # D05: Bind imp1 as console display scene; VehicleContext.map_version_id MUST stay None!
    with SessionLocal.begin() as db:
        db.add(
            RobotConsoleScene(
                robot_id=robot_id,
                map_version_id=imp1_data["scene_id"],
                bound_by=admin.id,
            )
        )
    with SessionLocal() as db:
        r_row = db.get(Robot, robot_id)
        ctx = build_vehicle_context(db, r_row)
        assert ctx["display_scene_id"] == imp1_data["scene_id"]
        assert ctx["map_version_id"] is None
        assert ctx["navigation_eligible"] is False

    # Create Session S2 on the SAME robot & site (closes S1)
    s2_resp = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions",
        headers=headers,
        json={
            "entry_event_id": "evt-new-entry-s2",
            "expected_context_revision": rev1,
            "site_id": site_id,
            "boot_id": "boot-live-001",
        },
    )
    assert s2_resp.status_code == 201, s2_resp.text
    s2_id = s2_resp.json()["session_id"]
    rev2 = s2_resp.json()["current_context_revision"]
    assert rev2 == rev1 + 1

    # R6-01: Replaying old closed S1 entry_event returns original S1 with is_current=False (never reopens!)
    old_replay = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions",
        headers=headers,
        json={
            "entry_event_id": s1_evt,
            "expected_context_revision": 0,
            "site_id": site_id,
            "boot_id": "boot-live-001",
        },
    )
    assert old_replay.status_code == 201
    assert old_replay.json()["session_id"] == s1_id
    assert old_replay.json()["status"] == "CLOSED"
    assert old_replay.json()["is_current"] is False
    assert old_replay.json()["replayed"] is True

    # MAP-19: Importing into closed S1 is rejected with 409
    imp_closed = client.post(
        "/api/v1/scenes/import",
        headers=headers,
        data={
            "site_id": site_id,
            "map_code": "garage_main",
            "version": "2",
            "mapping_session_id": s1_id,
        },
        files={
            "yaml_file": ("b1_map.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("b1_map.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    )
    assert imp_closed.status_code == 409

    # MAP-18 & R6-02: Late async validation for closed S1 records diagnostic only, NEVER activates S1
    with SessionLocal.begin() as db:
        val_res = apply_validation_result(
            db,
            robot_id=robot_id,
            session_id=s1_id,
            frame_instance_id=s1_frame,
            expected_session_revision=s1_rev_after_seal + 1,
            expected_context_revision=rev1,
            manifest_sha256="a" * 64,
            passed=True,
        )
        assert val_res["applied"] is False
        assert val_res["reason"] == "SESSION_ALREADY_TERMINAL"
        r_check = db.get(Robot, robot_id)
        assert r_check.current_mapping_session_id == s2_id

    # MAP-20, D01, D02: Seal S2 first, then import IDENTICAL PGM/YAML bytes with SAME map_code="garage_main" ->
    # MUST create a brand-new Map.id and brand-new internal Map.code (m-<s2_hex>)!
    seal2 = client.post(
        f"/api/v1/robots/{vehicle_id}/mapping-sessions/{s2_id}/seal",
        headers=headers,
        json={
            "expected_session_revision": 1,
            "expected_context_revision": rev2,
            "manifest_sha256": hashlib.sha256(f"{real_img_sha}:{real_yaml_sha}".encode()).hexdigest(),
            "manifest": {
                "roles": ["pgm", "yaml"],
                "nav_image_sha256": real_img_sha,
                "nav_yaml_sha256": real_yaml_sha,
            },
        },
    )
    assert seal2.status_code == 200, seal2.text
    s2_rev_after_seal = seal2.json()["session_revision"]

    imp2 = client.post(
        "/api/v1/scenes/import",
        headers=headers,
        data={
            "site_id": site_id,
            "map_code": "garage_main",
            "version": "1",
            "mapping_session_id": s2_id,
            "expected_session_revision": str(s2_rev_after_seal),
            "expected_context_revision": str(rev2),
        },
        files={
            "yaml_file": ("b1_map.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("b1_map.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    )
    assert imp2.status_code == 201, imp2.text
    imp2_data = imp2.json()
    assert imp2_data["map_id"] != imp1_data["map_id"]
    assert imp2_data["map_code"] == f"m-{s2_id.replace('-', '')}"
    assert imp2_data["map_code"] != imp1_data["map_code"]
    assert imp2_data["source_map_code"] == "garage_main"
    assert imp2_data["mapping_session_id"] == s2_id

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from app.core.dependencies import (
    assert_user_enterprise_active,
    build_auth_context,
    load_user_scopes,
)
from app.core.errors import PlatformError
from app.core.scope import map_visible, robot_visible, scoped_robot_ids
from app.core.security import hash_password
from app.db.models import (
    Base,
    Map,
    Permission,
    Robot,
    Role,
    SensorSample,
    Site,
    TelemetrySample,
    User,
    UserVehicleScope,
    role_permissions,
    user_roles,
)
from app.db.seed import PERMISSIONS, ROLE_GRANTS
from app.modules.admin.router import (
    UserAuthorizationInput,
    UserInput,
    create_user,
    permission_catalog,
    update_user_authorization,
)
from app.modules.admin.router import (
    users as list_users,
)
from app.modules.auth.router import LoginRequest
from app.modules.auth.router import login as auth_login
from app.modules.enterprises.router import (
    EnterpriseAdminCreateInput,
    EnterpriseCreateInput,
    EnterpriseRobotsInput,
    EnterpriseStatusInput,
    assign_enterprise_robots,
    create_enterprise,
    create_enterprise_admin,
    list_enterprises,
    my_enterprise,
    set_enterprise_status,
)
from app.modules.robots.router import find_robot, list_robots
from fastapi import HTTPException
from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import sessionmaker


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
    db = sessionmaker(bind=engine)()

    # Seed permissions and roles
    perm_map = {}
    for code, name in PERMISSIONS.items():
        p = Permission(code=code, name=name)
        db.add(p)
        perm_map[code] = p
    db.flush()

    role_map = {}
    for rcode, grants in ROLE_GRANTS.items():
        r = Role(code=rcode, name=rcode)
        db.add(r)
        db.flush()
        role_map[rcode] = r
        for pcode in grants:
            db.execute(insert(role_permissions).values(role_id=r.id, permission_id=perm_map[pcode].id))

    db.commit()
    return db, role_map


def _fake_request():
    return SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"user-agent": "pytest"},
        state=SimpleNamespace(request_id="req-test-1"),
    )


def test_enterprise_isolation_email_delegation_and_cascade_revocation():
    db, role_map = _make_db()
    req = _fake_request()

    # Shared site with 3 robots: R1, R2 (Enterprise A), R3 (Enterprise B)
    site = Site(code="SITE_SHARED", name="共享示范园区")
    db.add(site)
    db.flush()

    shared_map = Map(site_id=site.id, code="shared_map", name="园区地图")
    db.add(shared_map)
    db.flush()

    r1 = Robot(site_id=site.id, vehicle_id="R001", name="一号车", current_map_id=shared_map.id)
    r2 = Robot(site_id=site.id, vehicle_id="R002", name="二号车", current_map_id=shared_map.id)
    r3 = Robot(site_id=site.id, vehicle_id="R003", name="三号车", current_map_id=shared_map.id)
    db.add_all([r1, r2, r3])
    db.flush()

    # Platform super admin
    super_admin = User(
        username="admin",
        display_name="平台超管",
        password_hash=hash_password("Admin@1234"),
        must_change_password=False,
        status="ACTIVE",
        scope_mode="GLOBAL",
    )
    db.add(super_admin)
    db.flush()
    db.execute(insert(user_roles).values(user_id=super_admin.id, role_id=role_map["super_admin"].id))
    db.commit()

    super_ctx = build_auth_context(db, super_admin)

    # 1. Create Enterprise A and Enterprise B
    ent_a = create_enterprise(
        EnterpriseCreateInput(
            code="CUST_A",
            name="甲客户园区",
            email_domains=["cust-a.com"],
            max_robots=2,
            max_users=2,
            contact_name="张经理",
        ),
        req,
        db,
        super_ctx,
    )
    ent_b = create_enterprise(
        EnterpriseCreateInput(
            code="CUST_B",
            name="乙客户园区",
            email_domains=["cust-b.com"],
            max_robots=2,
            max_users=5,
        ),
        req,
        db,
        super_ctx,
    )
    assert len(list_enterprises(db, super_ctx)) == 2

    # 2. Allocate R1 & R2 to Enterprise A; R3 to Enterprise B
    with patch("app.modules.enterprises.router.release_user_leases"), patch(
        "app.modules.enterprises.router.reconcile_media_sessions"
    ):
        assign_enterprise_robots(
            ent_a["id"], EnterpriseRobotsInput(robot_ids=[r1.id, r2.id]), req, db, super_ctx
        )
        # Conflict: R1 already belongs to Enterprise A without transfer_existing
        with pytest.raises(PlatformError) as conflict_exc:
            assign_enterprise_robots(
                ent_b["id"], EnterpriseRobotsInput(robot_ids=[r1.id, r3.id]), req, db, super_ctx
            )
        assert conflict_exc.value.code == "ROBOT_ALREADY_ASSIGNED"

        # Quota exceeded (> max_robots=2)
        with pytest.raises(PlatformError) as quota_exc:
            assign_enterprise_robots(
                ent_a["id"], EnterpriseRobotsInput(robot_ids=[r1.id, r2.id, r3.id]), req, db, super_ctx
            )
        assert quota_exc.value.code == "ENTERPRISE_ROBOT_QUOTA_EXCEEDED"

        assign_enterprise_robots(
            ent_b["id"], EnterpriseRobotsInput(robot_ids=[r3.id]), req, db, super_ctx
        )

    # 3. Provision Enterprise A Admin — wrong email domain rejected
    with pytest.raises(PlatformError) as dom_exc:
        create_enterprise_admin(
            ent_a["id"],
            EnterpriseAdminCreateInput(
                email="boss@wrong-domain.com",
                display_name="非法邮箱",
                password="EntAdmin@123",
            ),
            req,
            db,
            super_ctx,
        )
    assert dom_exc.value.code == "EMAIL_DOMAIN_NOT_ALLOWED"

    # Valid corporate email succeeds
    ent_a_admin_view = create_enterprise_admin(
        ent_a["id"],
        EnterpriseAdminCreateInput(
            email="Admin@Cust-A.com",
            display_name="甲企业管理员",
            password="EntAdmin@123",
        ),
        req,
        db,
        super_ctx,
    )
    assert ent_a_admin_view["email"] == "admin@cust-a.com"
    assert ent_a_admin_view["enterprise_id"] == ent_a["id"]
    assert set(ent_a_admin_view["robot_ids"]) == {r1.id, r2.id}

    ent_a_admin = db.get(User, ent_a_admin_view["id"])
    assert ent_a_admin is not None
    ent_a_admin.must_change_password = False
    db.commit()

    # 4. Enterprise A Admin sees ONLY R1 & R2 (NOT R3 even though on same Site!), can view map
    ent_a_ctx = build_auth_context(db, ent_a_admin)
    assert ent_a_ctx.enterprise_id == ent_a["id"]
    assert ent_a_ctx.scope_mode == "ASSIGNED"
    assert scoped_robot_ids(db, ent_a_ctx) == {r1.id, r2.id}
    assert robot_visible(db, ent_a_ctx, r1) is True
    assert robot_visible(db, ent_a_ctx, r3) is False
    assert map_visible(db, ent_a_ctx, shared_map) is True
    assert {row["vehicle_id"] for row in list_robots(db, ent_a_ctx)} == {"R001", "R002"}
    with pytest.raises(HTTPException) as not_found_exc:
        find_robot(db, r3.id, ent_a_ctx)
    assert not_found_exc.value.status_code == 404

    # Enterprise A Admin can read own enterprise summary via /my
    mine = my_enterprise(db, ent_a_ctx)
    assert mine["enterprise"]["code"] == "CUST_A"
    assert mine["enterprise"]["robot_count"] == 2

    # Permission catalog for Enterprise A Admin excludes super_admin/administrator and only lists R1/R2
    cat = permission_catalog(db, ent_a_ctx)
    cat_roles = {r["code"] for r in cat["roles"]}
    assert "super_admin" not in cat_roles and "administrator" not in cat_roles
    assert {r["id"] for r in cat["robots"]} == {r1.id, r2.id}
    assert cat["sites"] == []
    assert cat["enterprise"]["code"] == "CUST_A"

    # 5. Enterprise A Admin provisions sub-user op1@cust-a.com with ONLY R1
    # Cannot assign R3 (Enterprise B's car)
    with pytest.raises(PlatformError) as oob_exc:
        create_user(
            UserInput(
                email="op1@cust-a.com",
                display_name="操作员一",
                password="Operator@123",
                role_codes=["operator"],
                robot_ids=[r3.id],
            ),
            req,
            db,
            ent_a_ctx,
            idempotency_key=None,
        )
    assert oob_exc.value.code == "TARGET_SCOPE_OUT_OF_BOUNDS"

    # Cannot grant super_admin / administrator
    with pytest.raises(PlatformError) as role_exc:
        create_user(
            UserInput(
                email="op1@cust-a.com",
                display_name="操作员一",
                password="Operator@123",
                role_codes=["administrator"],
                robot_ids=[r1.id],
            ),
            req,
            db,
            ent_a_ctx,
            idempotency_key=None,
        )
    assert role_exc.value.code == "ROLE_GRANT_FORBIDDEN"

    op1_view = create_user(
        UserInput(
            email="op1@cust-a.com",
            display_name="操作员一",
            password="Operator@123",
            role_codes=["operator"],
            robot_ids=[r1.id],
        ),
        req,
        db,
        ent_a_ctx,
        idempotency_key=None,
    )
    assert op1_view["enterprise_id"] == ent_a["id"]
    assert op1_view["robot_ids"] == [r1.id]

    # User quota check (max_users=2 already reached: admin + op1)
    with pytest.raises(PlatformError) as uquota_exc:
        create_user(
            UserInput(
                email="op2@cust-a.com",
                display_name="操作员二",
                password="Operator@123",
                role_codes=["operator"],
                robot_ids=[r2.id],
            ),
            req,
            db,
            ent_a_ctx,
            idempotency_key=None,
        )
    assert uquota_exc.value.code == "ENTERPRISE_USER_QUOTA_EXCEEDED"

    # Corporate email login (case-insensitive) succeeds while enterprise is ACTIVE
    class _FakeRedis:
        def __init__(self):
            self.kv = {}

        def get(self, k):
            return self.kv.get(k)

        def incr(self, k):
            self.kv[k] = int(self.kv.get(k, 0)) + 1
            return self.kv[k]

        def expire(self, k, s):
            return True

        def delete(self, k):
            self.kv.pop(k, None)

    class _FakeResponse:
        def set_cookie(self, *a, **kw):
            pass

    fake_redis = _FakeRedis()
    with patch("app.modules.auth.router.get_redis", return_value=fake_redis):
        login_res = auth_login(
            LoginRequest(username="ADMIN@CUST-A.COM", password="EntAdmin@123"),
            req,
            _FakeResponse(),
            db,
        )
        assert login_res["user"]["email"] == "admin@cust-a.com"
        assert login_res["user"]["enterprise_code"] == "CUST_A"
        assert set(login_res["user"]["robot_ids"]) == {r1.id, r2.id}

    # Enterprise A Admin only sees Enterprise A users (never platform admin)
    visible_users = list_users(db, ent_a_ctx)
    assert {u["email"] for u in visible_users} == {"admin@cust-a.com", "op1@cust-a.com"}

    # Enterprise A Admin can delegate R2 to op1, but NEVER GLOBAL or R3
    with patch("app.modules.admin.router.release_user_leases"), patch(
        "app.modules.admin.router.reconcile_media_sessions"
    ):
        updated_op1 = update_user_authorization(
            op1_view["id"],
            UserAuthorizationInput(
                expected_authz_revision=0,
                role_codes=["operator"],
                overrides=[],
                scope_mode="ASSIGNED",
                site_ids=[],
                robot_ids=[r1.id, r2.id],
                reason="增派二号车",
            ),
            req,
            db,
            ent_a_ctx,
        )
        assert set(updated_op1["robot_ids"]) == {r1.id, r2.id}

        with pytest.raises(PlatformError) as esc_exc:
            update_user_authorization(
                op1_view["id"],
                UserAuthorizationInput(
                    expected_authz_revision=updated_op1["authz_revision"],
                    role_codes=["operator"],
                    overrides=[],
                    scope_mode="GLOBAL",
                    site_ids=[],
                    robot_ids=[],
                ),
                req,
                db,
                ent_a_ctx,
            )
        assert esc_exc.value.code == "SCOPE_ESCALATION_FORBIDDEN"

    # 6. Cascade revocation: Platform removes R1 from Enterprise A -> op1 immediately loses R1!
    op1 = db.get(User, op1_view["id"])
    assert op1 is not None
    rev_before = int(op1.token_version or 0)
    with patch("app.modules.enterprises.router.release_user_leases"), patch(
        "app.modules.enterprises.router.reconcile_media_sessions"
    ):
        assign_enterprise_robots(
            ent_a["id"], EnterpriseRobotsInput(robot_ids=[r2.id], reason="收回 R001"), req, db, super_ctx
        )
    db.refresh(op1)
    assert int(op1.token_version or 0) == rev_before + 1
    _, _, op1_robots_after = load_user_scopes(db, op1)
    assert op1_robots_after == {r2.id}
    assert db.scalar(select(UserVehicleScope).where(UserVehicleScope.user_id == op1.id, UserVehicleScope.robot_id == r1.id)) is None

    # 7. Suspending Enterprise A immediately blocks all its members
    with patch("app.modules.enterprises.router.release_user_leases"), patch(
        "app.modules.enterprises.router.reconcile_media_sessions"
    ):
        set_enterprise_status(
            ent_a["id"], EnterpriseStatusInput(status="SUSPENDED", reason="到期停服"), req, db, super_ctx
        )
    db.refresh(ent_a_admin)
    with pytest.raises(PlatformError) as susp_exc:
        assert_user_enterprise_active(db, ent_a_admin)
    assert susp_exc.value.code == "ENTERPRISE_SUSPENDED"

    with patch("app.modules.auth.router.get_redis", return_value=fake_redis):
        with pytest.raises(HTTPException) as login_susp_exc:
            auth_login(
                LoginRequest(username="admin@cust-a.com", password="EntAdmin@123"),
                req,
                _FakeResponse(),
                db,
            )
        assert login_susp_exc.value.status_code == 403

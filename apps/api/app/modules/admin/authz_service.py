"""R002 B1: Single authoritative authorization governance & atomic update service.

All user authorization mutations (PUT /admin/users/{id}/authorization as well as
legacy /roles, /status, /reset-password, PATCH /users/{id}) MUST pass through this
service so that:
- Lock order is deterministic (users ordered by id FOR UPDATE on PostgreSQL).
- Actor's latest DB authz_revision, permissions, and scope are re-read inside the tx.
- Both OLD and NEW target effective permissions & scope are checked against the actor's
  management ceiling (AUTH-20, AUTH-21).
- Explicit ALLOW/DENY overrides are validated strictly (422 on unknown code/invalid effect).
- GLOBAL scope & super_admin & cross-site vehicle scopes require a protected GLOBAL super_admin.
- The last ACTIVE recoverable GLOBAL super-admin (effective user.manage + role.manage +
  permission.assign + scope.manage + GLOBAL scope) can never be removed/disabled/locked
  under concurrent PostgreSQL transactions (AUTH-22).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.dependencies import (
    AuthContext,
    build_auth_context,
    load_permission_overrides,
    load_permissions,
    load_role_permissions,
    load_user_scopes,
    recheck_authz_in_tx,
)
from app.core.errors import PlatformError
from app.db.models import (
    Enterprise,
    Permission,
    RefreshSession,
    Robot,
    Role,
    Site,
    User,
    UserPermissionOverride,
    UserSiteScope,
    UserVehicleScope,
    user_roles,
)

ROLE_CODES = (
    "super_admin",
    "administrator",
    "enterprise_admin",
    "dispatcher",
    "operator",
    "viewer",
    "auditor",
)
RECOVERY_PERMISSIONS = frozenset({"user.manage", "role.manage", "permission.assign", "scope.manage"})
VALID_OVERRIDE_EFFECTS = frozenset({"ALLOW", "DENY"})
VALID_SCOPE_MODES = frozenset({"ASSIGNED", "GLOBAL"})


def lock_authz_governance(db: Session) -> None:
    """Acquire deterministic row lock on users ordered by id (PostgreSQL) to serialize
    last-recoverable-admin and concurrent authorization changes."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(User.id).order_by(User.id).with_for_update())


def user_roles_of(db: Session, user_id: str) -> list[str]:
    return sorted(
        db.scalars(
            select(Role.code)
            .join(user_roles, user_roles.c.role_id == Role.id)
            .where(user_roles.c.user_id == user_id)
        ).all()
    )


def invalidate_user_sessions(db: Session, user: User) -> None:
    """Increment authz_revision (token_version) and revoke all active refresh sessions."""
    user.token_version = int(user.token_version or 0) + 1
    db.execute(
        update(RefreshSession)
        .where(RefreshSession.user_id == user.id, RefreshSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )


def _is_recoverable_super_admin_state(
    *,
    status: str,
    scope_mode: str,
    effective_permissions: set[str],
    roles: set[str],
) -> bool:
    return (
        status == "ACTIVE"
        and scope_mode == "GLOBAL"
        and "super_admin" in roles
        and RECOVERY_PERMISSIONS <= effective_permissions
    )


def count_other_recoverable_super_admins(db: Session, exclude_user_id: str) -> int:
    """Count ACTIVE GLOBAL users (other than exclude_user_id) who hold super_admin and
    all effective recovery permissions (after ALLOW/DENY overrides)."""
    candidates = db.scalars(
        select(User).where(
            User.id != exclude_user_id,
            User.status == "ACTIVE",
            User.scope_mode == "GLOBAL",
        )
    ).all()
    count = 0
    for candidate in candidates:
        roles = set(user_roles_of(db, candidate.id))
        if "super_admin" not in roles:
            continue
        perms = load_permissions(db, candidate.id)
        if RECOVERY_PERMISSIONS <= perms:
            count += 1
    return count


def _robot_site_map(db: Session, robot_ids: set[str]) -> dict[str, str]:
    if not robot_ids:
        return {}
    rows = db.execute(select(Robot.id, Robot.site_id).where(Robot.id.in_(robot_ids))).all()
    return {str(rid): str(sid) for rid, sid in rows}


def _scope_within_actor(
    db: Session,
    actor_ctx: AuthContext,
    target_scope_mode: str,
    target_site_ids: set[str],
    target_robot_ids: set[str],
) -> bool:
    if actor_ctx.scope_mode == "GLOBAL":
        return True
    if target_scope_mode == "GLOBAL":
        return False
    if not (target_site_ids <= actor_ctx.site_ids):
        return False
    if target_robot_ids:
        robot_sites = _robot_site_map(db, target_robot_ids)
        for rid in target_robot_ids:
            if rid in actor_ctx.robot_ids:
                continue
            sid = robot_sites.get(rid)
            if not sid or sid not in actor_ctx.site_ids:
                return False
    return True


def assert_actor_can_manage_target_state(
    db: Session,
    actor_ctx: AuthContext,
    actor_roles: set[str],
    *,
    target_roles: set[str],
    target_perms: set[str],
    target_scope_mode: str,
    target_site_ids: set[str],
    target_robot_ids: set[str],
    target_enterprise_id: str | None = None,
    label: str = "目标账号",
) -> None:
    """Verify actor has authority over a target state (checked for BOTH old and proposed states)."""
    actor_is_global_super = "super_admin" in actor_roles and actor_ctx.scope_mode == "GLOBAL"
    actor_ent_id = getattr(actor_ctx, "enterprise_id", None)

    # Enterprise-level isolation: an enterprise admin can ONLY manage users inside their own enterprise
    # and can NEVER grant platform roles (super_admin/administrator) or out-of-enterprise robots.
    if actor_ent_id:
        if target_enterprise_id != actor_ent_id:
            raise PlatformError(
                "ENTERPRISE_SCOPE_FORBIDDEN",
                f"企业管理员仅可管理本企业账号，无权操作{label}",
                status_code=403,
            )
        if target_roles & {"super_admin", "administrator"}:
            raise PlatformError(
                "ROLE_GRANT_FORBIDDEN",
                "企业管理员无权管理平台级管理员角色",
                status_code=403,
            )
        if target_scope_mode == "GLOBAL":
            raise PlatformError(
                "SCOPE_ESCALATION_FORBIDDEN",
                "企业账号不允许设置为 GLOBAL 全局范围",
                status_code=403,
            )
        ent_robots = getattr(actor_ctx, "enterprise_robot_ids", set())
        if not (target_robot_ids <= ent_robots):
            raise PlatformError(
                "TARGET_SCOPE_OUT_OF_BOUNDS",
                f"{label}的车辆范围超出本企业已分配车辆",
                status_code=403,
            )
        if not (target_perms <= actor_ctx.permissions):
            raise PlatformError(
                "PERMISSION_CEILING_EXCEEDED",
                f"{label}的有效权限超出操作者授权上限",
                status_code=403,
            )
        return

    if "super_admin" in target_roles and not actor_is_global_super:
        raise PlatformError(
            "USER_MANAGE_FORBIDDEN",
            f"只有全局超级管理员可以管理包含 super_admin 的{label}",
            status_code=403,
        )
    if target_scope_mode == "GLOBAL" and not actor_is_global_super:
        raise PlatformError(
            "SCOPE_ESCALATION_FORBIDDEN",
            f"只有全局超级管理员可以管理 GLOBAL 数据范围的{label}",
            status_code=403,
        )
    if not _scope_within_actor(db, actor_ctx, target_scope_mode, target_site_ids, target_robot_ids):
        raise PlatformError(
            "TARGET_SCOPE_OUT_OF_BOUNDS",
            f"{label}的数据范围超出操作者可管理范围",
            status_code=403,
        )
    if not actor_is_global_super and not (target_perms <= actor_ctx.permissions):
        raise PlatformError(
            "PERMISSION_CEILING_EXCEEDED",
            f"{label}的有效权限超出操作者授权上限",
            status_code=403,
        )


def assert_can_manage_existing_user(db: Session, auth: AuthContext, target: User) -> AuthContext:
    """Unified governance check for legacy admin endpoints (/roles, /status, /reset-password, PATCH)."""
    actor_ctx = recheck_authz_in_tx(db, auth)
    actor_roles = set(user_roles_of(db, actor_ctx.user.id))
    target_roles = set(user_roles_of(db, target.id))
    target_perms = load_permissions(db, target.id)
    target_scope_mode, target_sites, target_robots = load_user_scopes(db, target)
    assert_actor_can_manage_target_state(
        db,
        actor_ctx,
        actor_roles,
        target_roles=target_roles,
        target_perms=target_perms,
        target_scope_mode=target_scope_mode,
        target_site_ids=target_sites,
        target_robot_ids=target_robots,
        target_enterprise_id=getattr(target, "enterprise_id", None),
        label="目标账号当前授权",
    )
    return actor_ctx


def is_user_visible_to_admin(db: Session, actor_ctx: AuthContext, target: User) -> bool:
    """Filter GET /admin/users so scoped/enterprise admins never see out-of-scope users."""
    actor_ent_id = getattr(actor_ctx, "enterprise_id", None)
    if actor_ent_id:
        return getattr(target, "enterprise_id", None) == actor_ent_id
    if actor_ctx.scope_mode == "GLOBAL":
        return True
    target_scope_mode, target_sites, target_robots = load_user_scopes(db, target)
    return _scope_within_actor(db, actor_ctx, target_scope_mode, target_sites, target_robots)


def user_authorization_view(db: Session, user: User) -> dict[str, Any]:
    """Full public + authorization view for GET /admin/users/{id} (never exposes secrets)."""
    roles = user_roles_of(db, user.id)
    template_perms = sorted(load_role_permissions(db, user.id))
    overrides_map = load_permission_overrides(db, user.id)
    effective_perms = sorted(load_permissions(db, user.id))
    scope_mode, site_ids, robot_ids = load_user_scopes(db, user)
    ent_id = getattr(user, "enterprise_id", None)
    ent = db.get(Enterprise, ent_id) if ent_id else None
    return {
        "id": user.id,
        "username": user.username,
        "email": getattr(user, "email", None),
        "display_name": user.display_name,
        "enterprise_id": ent.id if ent else None,
        "enterprise_code": ent.code if ent else None,
        "enterprise_name": ent.name if ent else None,
        "employee_code": user.employee_code,
        "department_label": user.department_label,
        "contact": user.contact,
        "status": user.status,
        "must_change_password": user.must_change_password,
        "roles": roles,
        "template_permissions": template_perms,
        "overrides": [
            {"code": code, "effect": effect} for code, effect in sorted(overrides_map.items())
        ],
        "effective_permissions": effective_perms,
        "scope_mode": scope_mode,
        "site_ids": sorted(site_ids),
        "robot_ids": sorted(robot_ids),
        "authz_revision": int(user.token_version or 0),
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "locked_until": user.locked_until.isoformat() if user.locked_until else None,
        "deactivated_at": user.deactivated_at.isoformat() if user.deactivated_at else None,
        "deactivated_by": user.deactivated_by,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "updated_at": user.updated_at.isoformat() if user.updated_at else None,
    }


def apply_user_authorization(
    db: Session,
    *,
    auth: AuthContext,
    target_user_id: str,
    expected_authz_revision: int,
    role_codes: list[str],
    overrides: list[dict[str, str]],
    scope_mode: str,
    site_ids: list[str],
    robot_ids: list[str],
    reason: str,
    audit_meta: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Atomically update a user's roles, overrides, and data scopes with strict governance."""
    # 1. Input validation (422) before locking
    if scope_mode not in VALID_SCOPE_MODES:
        raise PlatformError("INVALID_SCOPE_MODE", "非法的 scope_mode", status_code=422)
    if not role_codes:
        raise PlatformError("ROLE_REQUIRED", "至少保留一个角色", status_code=422)
    wanted_roles = set(role_codes)
    unknown_roles = wanted_roles - set(ROLE_CODES)
    if unknown_roles:
        raise PlatformError(
            "ROLE_UNKNOWN",
            "包含未知角色",
            status_code=422,
            details={"roles": sorted(unknown_roles)},
        )

    seen_override_codes: set[str] = set()
    parsed_overrides: dict[str, str] = {}
    for item in overrides:
        code = str(item.get("code", "")).strip()
        effect = str(item.get("effect", "")).strip().upper()
        if not code or effect not in VALID_OVERRIDE_EFFECTS:
            raise PlatformError(
                "INVALID_OVERRIDE",
                "权限覆盖项必须包含有效 code 与 ALLOW/DENY effect",
                status_code=422,
                details={"item": item},
            )
        if code in seen_override_codes:
            raise PlatformError(
                "DUPLICATE_OVERRIDE",
                "存在重复的权限覆盖项",
                status_code=422,
                details={"code": code},
            )
        seen_override_codes.add(code)
        parsed_overrides[code] = effect

    wanted_sites = {s.strip() for s in site_ids if s and s.strip()}
    wanted_robots = {r.strip() for r in robot_ids if r and r.strip()}
    if len(wanted_sites) != len(site_ids) or len(wanted_robots) != len(robot_ids):
        raise PlatformError("INVALID_SCOPE_ID", "site_ids/robot_ids 不能包含空值或重复项", status_code=422)

    # Validate permission codes exist in DB
    perm_rows_by_code: dict[str, Permission] = {}
    if parsed_overrides:
        found_perms = db.scalars(
            select(Permission).where(Permission.code.in_(parsed_overrides.keys()))
        ).all()
        perm_rows_by_code = {p.code: p for p in found_perms}
        unknown_perms = set(parsed_overrides.keys()) - set(perm_rows_by_code.keys())
        if unknown_perms:
            raise PlatformError(
                "PERMISSION_UNKNOWN",
                "包含未知权限码",
                status_code=422,
                details={"permissions": sorted(unknown_perms)},
            )

    # Validate site_ids and robot_ids exist in DB
    if wanted_sites:
        existing_sites = set(db.scalars(select(Site.id).where(Site.id.in_(wanted_sites))).all())
        missing_sites = wanted_sites - existing_sites
        if missing_sites:
            raise PlatformError(
                "SITE_NOT_FOUND",
                "包含不存在的站点 ID",
                status_code=422,
                details={"site_ids": sorted(missing_sites)},
            )
    if wanted_robots:
        existing_robots = set(db.scalars(select(Robot.id).where(Robot.id.in_(wanted_robots))).all())
        missing_robots = wanted_robots - existing_robots
        if missing_robots:
            raise PlatformError(
                "ROBOT_NOT_FOUND",
                "包含不存在的车辆 ID",
                status_code=422,
                details={"robot_ids": sorted(missing_robots)},
            )

    # 2. Acquire deterministic governance lock (users ordered by id FOR UPDATE)
    lock_authz_governance(db)

    # 3. Re-read actor's fresh DB authorization inside the lock
    actor_ctx = recheck_authz_in_tx(db, auth)
    actor_roles = set(user_roles_of(db, actor_ctx.user.id))

    target = db.get(User, target_user_id)
    if not target:
        raise PlatformError("RESOURCE_NOT_FOUND", "用户不存在", status_code=404)

    if target.id == actor_ctx.user.id:
        raise PlatformError(
            "SELF_AUTHZ_CHANGE_FORBIDDEN",
            "不能修改自己的权限或范围，请由其他管理员操作",
            status_code=403,
        )

    # 4. Read target's OLD state
    old_roles = set(user_roles_of(db, target.id))
    old_overrides = load_permission_overrides(db, target.id)
    old_effective = load_permissions(db, target.id)
    old_scope_mode, old_sites, old_robots = load_user_scopes(db, target)

    # 5. Compute target's PROPOSED effective permissions
    role_rows = db.scalars(select(Role).where(Role.code.in_(wanted_roles))).all()
    role_ids = [r.id for r in role_rows]
    from app.db.models import role_permissions as rp_table

    proposed_role_perms = set(
        db.scalars(
            select(Permission.code)
            .join(rp_table, rp_table.c.permission_id == Permission.id)
            .where(rp_table.c.role_id.in_(role_ids))
        ).all()
    )
    allow_set = {c for c, eff in parsed_overrides.items() if eff == "ALLOW"}
    deny_set = {c for c, eff in parsed_overrides.items() if eff == "DENY"}
    proposed_effective = (proposed_role_perms | allow_set) - deny_set

    # 6. Check per-dimension management permissions
    roles_changed = wanted_roles != old_roles
    overrides_changed = parsed_overrides != old_overrides
    scope_changed = (
        scope_mode != old_scope_mode or wanted_sites != old_sites or wanted_robots != old_robots
    )

    if roles_changed and "role.manage" not in actor_ctx.permissions:
        raise PlatformError("PERMISSION_DENIED", "缺少 role.manage 权限", status_code=403)
    if overrides_changed and "permission.assign" not in actor_ctx.permissions:
        raise PlatformError("PERMISSION_DENIED", "缺少 permission.assign 权限", status_code=403)
    if scope_changed and "scope.manage" not in actor_ctx.permissions:
        raise PlatformError("PERMISSION_DENIED", "缺少 scope.manage 权限", status_code=403)
    if "administrator" in wanted_roles and not {"user.manage", "role.manage"} <= actor_ctx.permissions:
        raise PlatformError(
            "ROLE_GRANT_FORBIDDEN",
            "授予管理员角色需要同时具备 user.manage 和 role.manage 权限",
            status_code=403,
        )

    # Direct cross-site vehicle scope requires GLOBAL super_admin, EXCEPT enterprise admins
    # delegating vehicles that already belong to their own enterprise.
    actor_is_global_super = "super_admin" in actor_roles and actor_ctx.scope_mode == "GLOBAL"
    actor_ent_id = getattr(actor_ctx, "enterprise_id", None)
    target_ent_id = getattr(target, "enterprise_id", None)
    if target_ent_id:
        # Enterprise accounts are always ASSIGNED by robot_ids (never site-wide or GLOBAL).
        if scope_mode == "GLOBAL":
            raise PlatformError("SCOPE_ESCALATION_FORBIDDEN", "企业账号不能设置为 GLOBAL 范围", status_code=403)
        wanted_sites = set()
        from app.core.dependencies import load_enterprise_robot_ids

        target_ent_robots = load_enterprise_robot_ids(db, target_ent_id)
        if not (wanted_robots <= target_ent_robots):
            raise PlatformError(
                "TARGET_SCOPE_OUT_OF_BOUNDS",
                "所选车辆超出目标账号所属企业已分配的车辆范围",
                status_code=403,
            )
    elif scope_changed and wanted_robots and not actor_is_global_super:
        robot_sites = _robot_site_map(db, wanted_robots)
        for rid in wanted_robots:
            if robot_sites.get(rid) not in actor_ctx.site_ids:
                raise PlatformError(
                    "CROSS_SITE_VEHICLE_SCOPE_FORBIDDEN",
                    "跨场地直接随车授权仅允许全局超级管理员授予",
                    status_code=403,
                )

    # 7. Check actor can manage BOTH old state and proposed state (AUTH-20, AUTH-21)
    assert_actor_can_manage_target_state(
        db,
        actor_ctx,
        actor_roles,
        target_roles=old_roles,
        target_perms=old_effective,
        target_scope_mode=old_scope_mode,
        target_site_ids=old_sites,
        target_robot_ids=old_robots,
        target_enterprise_id=target_ent_id,
        label="目标账号当前授权",
    )
    assert_actor_can_manage_target_state(
        db,
        actor_ctx,
        actor_roles,
        target_roles=wanted_roles,
        target_perms=proposed_effective,
        target_scope_mode=scope_mode,
        target_site_ids=wanted_sites,
        target_robot_ids=wanted_robots,
        target_enterprise_id=target_ent_id,
        label="目标账号拟议授权",
    )

    # 8. CAS revision check (AUTH-19)
    current_rev = int(target.token_version or 0)
    if expected_authz_revision != current_rev:
        raise PlatformError(
            "AUTHZ_REVISION_CONFLICT",
            "目标账号授权版本已过期，请刷新后重试",
            status_code=409,
            details={"expected": expected_authz_revision, "current": current_rev},
        )

    # 9. Protect last ACTIVE recoverable GLOBAL super-admin (AUTH-22)
    was_recoverable = _is_recoverable_super_admin_state(
        status=target.status,
        scope_mode=old_scope_mode,
        effective_permissions=old_effective,
        roles=old_roles,
    )
    will_be_recoverable = _is_recoverable_super_admin_state(
        status=target.status,
        scope_mode=scope_mode,
        effective_permissions=proposed_effective,
        roles=wanted_roles,
    )
    if was_recoverable and not will_be_recoverable:
        if count_other_recoverable_super_admins(db, exclude_user_id=target.id) == 0:
            raise PlatformError(
                "LAST_ADMIN_PROTECTED",
                "不能移除或降权系统中最后一个可恢复平台的有效超级管理员",
                status_code=409,
            )

    # 10. Atomic write
    changed = roles_changed or overrides_changed or scope_changed
    if roles_changed:
        db.execute(delete(user_roles).where(user_roles.c.user_id == target.id))
        for role_row in role_rows:
            db.execute(insert(user_roles).values(user_id=target.id, role_id=role_row.id))

    if overrides_changed:
        db.execute(
            delete(UserPermissionOverride).where(UserPermissionOverride.user_id == target.id)
        )
        for code, effect in sorted(parsed_overrides.items()):
            db.add(
                UserPermissionOverride(
                    user_id=target.id,
                    permission_id=perm_rows_by_code[code].id,
                    effect=effect,
                    updated_by=actor_ctx.user.id,
                )
            )

    if scope_changed:
        target.scope_mode = scope_mode
        db.execute(delete(UserSiteScope).where(UserSiteScope.user_id == target.id))
        for sid in sorted(wanted_sites):
            db.add(UserSiteScope(user_id=target.id, site_id=sid))
        db.execute(delete(UserVehicleScope).where(UserVehicleScope.user_id == target.id))
        for rid in sorted(wanted_robots):
            db.add(UserVehicleScope(user_id=target.id, robot_id=rid))

    if changed:
        invalidate_user_sessions(db, target)

    db.flush()
    audit_row = write_audit(
        db,
        action="USER_AUTHORIZATION_UPDATE",
        resource_type="USER",
        user_id=actor_ctx.user.id,
        resource_id=target.id,
        before={
            "roles": sorted(old_roles),
            "overrides": [{"code": c, "effect": e} for c, e in sorted(old_overrides.items())],
            "scope_mode": old_scope_mode,
            "site_ids": sorted(old_sites),
            "robot_ids": sorted(old_robots),
            "authz_revision": current_rev,
        },
        after={
            "roles": sorted(wanted_roles),
            "overrides": [{"code": c, "effect": e} for c, e in sorted(parsed_overrides.items())],
            "scope_mode": scope_mode,
            "site_ids": sorted(wanted_sites),
            "robot_ids": sorted(wanted_robots),
            "authz_revision": int(target.token_version or 0),
            "reason": reason,
            "sessions_revoked": changed,
        },
        **audit_meta,
    )
    view = user_authorization_view(db, target)
    view["audit_id"] = audit_row.id
    view["sessions_revoked"] = changed
    return view, changed

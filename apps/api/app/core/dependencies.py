from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import PlatformError
from app.core.security import decode_access_token
from app.db.models import (
    Enterprise,
    EnterpriseRobot,
    Permission,
    Role,
    User,
    UserPermissionOverride,
    UserSiteScope,
    UserVehicleScope,
    role_permissions,
    user_roles,
)
from app.db.session import get_db

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")


@dataclass
class AuthContext:
    user: User
    permissions: set[str]
    scope_mode: str = "ASSIGNED"
    site_ids: set[str] = field(default_factory=set)
    robot_ids: set[str] = field(default_factory=set)
    authz_revision: int = 0
    enterprise_id: str | None = None
    enterprise_name: str | None = None
    enterprise_robot_ids: set[str] = field(default_factory=set)


def load_role_permissions(db: Session, user_id: str) -> set[str]:
    rows = db.execute(
        select(Permission.code)
        .join(role_permissions, role_permissions.c.permission_id == Permission.id)
        .join(Role, Role.id == role_permissions.c.role_id)
        .join(user_roles, user_roles.c.role_id == Role.id)
        .where(user_roles.c.user_id == user_id)
    ).scalars()
    return set(rows)


def load_permission_overrides(db: Session, user_id: str) -> dict[str, str]:
    rows = db.execute(
        select(Permission.code, UserPermissionOverride.effect)
        .join(Permission, Permission.id == UserPermissionOverride.permission_id)
        .where(UserPermissionOverride.user_id == user_id)
    ).all()
    return {str(code): str(effect) for code, effect in rows}


def load_permissions(db: Session, user_id: str) -> set[str]:
    """Effective permissions = (union(role_permissions) | ALLOW) - DENY."""
    base = load_role_permissions(db, user_id)
    overrides = load_permission_overrides(db, user_id)
    allow = {code for code, effect in overrides.items() if effect == "ALLOW"}
    deny = {code for code, effect in overrides.items() if effect == "DENY"}
    return (base | allow) - deny


def load_enterprise_robot_ids(db: Session, enterprise_id: str | None) -> set[str]:
    if not enterprise_id:
        return set()
    return set(
        db.scalars(
            select(EnterpriseRobot.robot_id).where(EnterpriseRobot.enterprise_id == enterprise_id)
        ).all()
    )


def assert_user_enterprise_active(db: Session, user: User) -> Enterprise | None:
    ent_id = getattr(user, "enterprise_id", None)
    if not ent_id:
        return None
    ent = db.get(Enterprise, ent_id)
    if not ent or ent.status != "ACTIVE":
        raise PlatformError(
            "ENTERPRISE_SUSPENDED",
            "所属企业已停用，请联系平台管理员",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    return ent


def load_user_scopes(db: Session, user: User) -> tuple[str, set[str], set[str]]:
    ent_id = getattr(user, "enterprise_id", None)
    if ent_id:
        # Enterprise-bound accounts are strictly ASSIGNED and hard-bounded by enterprise_robots.
        ent_robots = load_enterprise_robot_ids(db, ent_id)
        roles = set(
            db.scalars(
                select(Role.code)
                .join(user_roles, user_roles.c.role_id == Role.id)
                .where(user_roles.c.user_id == user.id)
            ).all()
        )
        if "enterprise_admin" in roles:
            # Enterprise admin dynamically sees the full fleet allocated to their enterprise.
            return "ASSIGNED", set(), ent_robots
        explicit_robots = set(
            db.scalars(
                select(UserVehicleScope.robot_id).where(UserVehicleScope.user_id == user.id)
            ).all()
        )
        return "ASSIGNED", set(), explicit_robots & ent_robots

    mode = str(getattr(user, "scope_mode", None) or "ASSIGNED")
    if mode not in ("ASSIGNED", "GLOBAL"):
        mode = "ASSIGNED"
    site_ids = set(
        db.scalars(select(UserSiteScope.site_id).where(UserSiteScope.user_id == user.id)).all()
    )
    robot_ids = set(
        db.scalars(
            select(UserVehicleScope.robot_id).where(UserVehicleScope.user_id == user.id)
        ).all()
    )
    return mode, site_ids, robot_ids


def build_auth_context(db: Session, user: User) -> AuthContext:
    """Authoritatively construct AuthContext from DB state (never from client payload)."""
    perms = load_permissions(db, user.id)
    mode, site_ids, robot_ids = load_user_scopes(db, user)
    ent_id = getattr(user, "enterprise_id", None)
    ent = db.get(Enterprise, ent_id) if ent_id else None
    ent_robots = load_enterprise_robot_ids(db, ent_id) if ent_id else set()
    return AuthContext(
        user=user,
        permissions=perms,
        scope_mode=mode,
        site_ids=site_ids,
        robot_ids=robot_ids,
        authz_revision=int(user.token_version or 0),
        enterprise_id=ent_id,
        enterprise_name=ent.name if ent else None,
        enterprise_robot_ids=ent_robots,
    )


def recheck_authz_in_tx(db: Session, auth: AuthContext, required_permission: str | None = None) -> AuthContext:
    """Re-verify actor ACTIVE status, token_version/authz_revision, and permission inside a DB tx.

    Uses populate_existing + FOR KEY SHARE (PostgreSQL) so in-flight writes serialize against
    concurrent admin authorization changes (User row FOR UPDATE) without taking a global lock.
    """
    stmt = select(User).where(User.id == auth.user.id).execution_options(populate_existing=True)
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update(read=True, key_share=True)
    fresh = db.scalar(stmt)
    if not fresh or fresh.status != "ACTIVE":
        raise PlatformError("AUTH_REQUIRED", "用户不可用", status_code=status.HTTP_401_UNAUTHORIZED)
    assert_user_enterprise_active(db, fresh)
    if int(fresh.token_version or 0) != int(auth.authz_revision):
        raise PlatformError(
            "AUTH_REQUIRED",
            "账号权限已变更，请重新登录",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    ctx = build_auth_context(db, fresh)
    if required_permission and required_permission not in ctx.permissions:
        raise PlatformError(
            "PERMISSION_DENIED",
            "当前用户没有执行此操作的权限",
            status_code=status.HTTP_403_FORBIDDEN,
            details={"permission": required_permission},
        )
    return ctx


def get_auth_context(
    request: Request,
    token: Annotated[str, Depends(oauth2_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> AuthContext:
    try:
        payload = decode_access_token(token)
    except jwt.InvalidTokenError as exc:
        raise PlatformError(
            "AUTH_REQUIRED", "无效或过期的访问令牌", status_code=status.HTTP_401_UNAUTHORIZED
        ) from exc
    user = db.get(User, str(payload["sub"]))
    if not user or user.status != "ACTIVE":
        raise PlatformError("AUTH_REQUIRED", "用户不可用", status_code=401)
    assert_user_enterprise_active(db, user)
    # WEB-R1-MIN + R002 B1：权限/状态/密码变化后 token_version 递增，旧访问令牌立即失效。
    if int(payload.get("tv", 0)) != int(user.token_version or 0):
        raise PlatformError("AUTH_REQUIRED", "账号权限已变更，请重新登录", status_code=401)
    allowed_during_password_change = {
        "/api/v1/auth/me",
        "/api/v1/auth/change-password",
        "/api/v1/auth/logout",
    }
    if user.must_change_password and request.url.path not in allowed_during_password_change:
        raise HTTPException(status_code=428, detail="首次登录必须先修改初始密码")
    return build_auth_context(db, user)


CurrentAuth = Annotated[AuthContext, Depends(get_auth_context)]
DbSession = Annotated[Session, Depends(get_db)]


def require_permission(code: str) -> Callable:
    def dependency(auth: CurrentAuth) -> AuthContext:
        if code not in auth.permissions:
            raise PlatformError(
                "PERMISSION_DENIED",
                "当前用户没有执行此操作的权限",
                status_code=status.HTTP_403_FORBIDDEN,
                details={"permission": code},
            )
        return auth

    return dependency


def require_any_permission(*codes: str) -> Callable:
    allowed = set(codes)

    def dependency(auth: CurrentAuth) -> AuthContext:
        if not (auth.permissions & allowed):
            raise PlatformError(
                "PERMISSION_DENIED",
                "当前用户没有执行此操作的权限",
                status_code=status.HTTP_403_FORBIDDEN,
                details={"permissions": sorted(allowed)},
            )
        return auth

    return dependency


def request_meta(request: Request) -> dict[str, Any]:
    return {
        "request_id": getattr(request.state, "request_id", None),
        "ip": request.client.host if request.client else None,
        "user_agent": request.headers.get("user-agent"),
    }

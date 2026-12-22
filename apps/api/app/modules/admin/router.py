from __future__ import annotations

import re
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.dependencies import (
    AuthContext,
    DbSession,
    request_meta,
    require_permission,
)
from app.core.errors import PlatformError
from app.core.idempotency import lookup, store
from app.core.security import hash_password
from app.core.serialization import serialize_model
from app.core.websocket import release_user_leases
from app.db.models import (
    AppSetting,
    AuditLog,
    Enterprise,
    Permission,
    Role,
    User,
    UserVehicleScope,
    user_roles,
)
from app.modules.admin.authz_service import (
    apply_user_authorization,
    assert_can_manage_existing_user,
    count_other_recoverable_super_admins,
    invalidate_user_sessions,
    is_user_visible_to_admin,
    lock_authz_governance,
    user_authorization_view,
)
from app.modules.media.session_manager import reconcile_media_sessions

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


# ---------------------------------------------------------------------------
# WEB-R1-MIN 账号管理：固定六类角色，单组织单站点。
# 角色授予规则（服务端强制，前端只做展示）：
#   - super_admin 只能由 super_admin 授予 / 撤销；
#   - administrator 需要授予者同时持有 user.manage + role.manage；
#   - 任何人不得修改自己的角色、状态（防止自我提权 / 自我锁死）；
#   - 系统必须始终保留至少一个 ACTIVE 的管理员（super_admin 或 administrator）。
# 删除 = 逻辑停用（status=DISABLED），保留历史关联（任务、审计、命令 created_by）。
# 权限 / 状态 / 密码变化 → token_version+1、撤销刷新会话、释放手控租约。
# ---------------------------------------------------------------------------

ROLE_CODES = (
    "super_admin",
    "administrator",
    "enterprise_admin",
    "dispatcher",
    "operator",
    "viewer",
    "auditor",
)
ADMIN_ROLES = {"super_admin", "administrator"}
USERNAME_PATTERN = r"^[A-Za-z0-9_.@+-]{3,64}$"
EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
USER_STATUSES = {"ACTIVE", "DISABLED"}


def normalize_and_validate_email(email: str | None, enterprise: Enterprise | None = None) -> str | None:
    if email is None or not str(email).strip():
        if enterprise and (enterprise.email_domains_json or []):
            raise PlatformError(
                "EMAIL_REQUIRED",
                f"企业「{enterprise.name}」已启用企业邮箱白名单，必须填写企业邮箱",
                status_code=422,
            )
        return None
    normalized = str(email).strip().lower()
    if len(normalized) > 128 or not EMAIL_REGEX.match(normalized):
        raise PlatformError("INVALID_EMAIL", "企业邮箱格式不正确", status_code=422)
    if enterprise and (enterprise.email_domains_json or []):
        allowed = {str(d).strip().lower().lstrip("@") for d in enterprise.email_domains_json if str(d).strip()}
        domain = normalized.rsplit("@", 1)[-1]
        if allowed and domain not in allowed:
            raise PlatformError(
                "EMAIL_DOMAIN_NOT_ALLOWED",
                f"邮箱域名 @{domain} 不在企业「{enterprise.name}」允许列表内（允许：{', '.join(sorted(allowed))}）",
                status_code=422,
                details={"domain": domain, "allowed_domains": sorted(allowed)},
            )
    return normalized


def _validate_password(value: str) -> str:
    if len(value) < 8:
        raise ValueError("密码至少 8 位")
    classes = sum(
        [
            any(c.islower() for c in value),
            any(c.isupper() for c in value),
            any(c.isdigit() for c in value),
            any(not c.isalnum() for c in value),
        ]
    )
    if classes < 3:
        raise ValueError("密码需包含大写、小写、数字、符号中的至少三类")
    return value


class UserInput(BaseModel):
    username: str | None = Field(default=None, pattern=USERNAME_PATTERN)
    email: str | None = Field(default=None, max_length=128)
    display_name: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=256)
    role_codes: list[str] = Field(default_factory=lambda: ["viewer"], min_length=1, max_length=6)
    enterprise_id: str | None = Field(default=None, max_length=36)
    robot_ids: list[str] = Field(default_factory=list)
    department_label: str | None = Field(default=None, max_length=128)
    contact: str | None = Field(default=None, max_length=128)

    @field_validator("password")
    @classmethod
    def _password_strength(cls, value: str) -> str:
        return _validate_password(value)


class SettingInput(BaseModel):
    value: dict


class OverrideItemInput(BaseModel):
    code: str = Field(min_length=1, max_length=96)
    effect: str = Field(min_length=1, max_length=16)


class UserAuthorizationInput(BaseModel):
    expected_authz_revision: int = Field(ge=0)
    role_codes: list[str] = Field(min_length=1, max_length=6)
    overrides: list[OverrideItemInput] = Field(default_factory=list)
    scope_mode: str = Field(default="ASSIGNED")
    site_ids: list[str] = Field(default_factory=list)
    robot_ids: list[str] = Field(default_factory=list)
    reason: str = Field(default="", max_length=500)


class UserProfileInput(BaseModel):
    display_name: str = Field(min_length=1, max_length=128)
    email: str | None = Field(default=None, max_length=128)
    employee_code: str | None = Field(default=None, max_length=64)
    department_label: str | None = Field(default=None, max_length=128)
    contact: str | None = Field(default=None, max_length=128)


class RoleAssignInput(BaseModel):
    role_codes: list[str] = Field(min_length=1, max_length=6)


class UserStatusInput(BaseModel):
    status: str = Field(pattern=r"^(ACTIVE|DISABLED)$")
    reason: str = Field(default="", max_length=500)


class PasswordResetInput(BaseModel):
    new_password: str = Field(min_length=8, max_length=256)

    @field_validator("new_password")
    @classmethod
    def _password_strength(cls, value: str) -> str:
        return _validate_password(value)


def user_roles_of(db: Session, user_id: str) -> list[str]:
    return sorted(
        db.scalars(
            select(Role.code)
            .join(user_roles, user_roles.c.role_id == Role.id)
            .where(user_roles.c.user_id == user_id)
        ).all()
    )


def public_user(db: Session, user: User) -> dict:
    """账号对外视图：绝不包含 password_hash / token_version 原始凭据，包含完整授权视图。"""
    return user_authorization_view(db, user)


def _actor_roles(db: Session, auth: AuthContext) -> set[str]:
    return set(user_roles_of(db, auth.user.id))


def assert_can_grant(db: Session, auth: AuthContext, role_codes: set[str]) -> None:
    unknown = role_codes - set(ROLE_CODES)
    if unknown:
        raise PlatformError(
            "ROLE_UNKNOWN", "包含未知角色", status_code=400, details={"roles": sorted(unknown)}
        )
    actor = _actor_roles(db, auth)
    if getattr(auth, "enterprise_id", None) and (role_codes & {"super_admin", "administrator"}):
        raise PlatformError(
            "ROLE_GRANT_FORBIDDEN",
            "企业管理员无权授予平台管理员角色",
            status_code=403,
        )
    if "super_admin" in role_codes and "super_admin" not in actor:
        raise PlatformError(
            "ROLE_GRANT_FORBIDDEN",
            "只有超级管理员可以授予超级管理员角色",
            status_code=403,
            details={"role": "super_admin"},
        )
    if "administrator" in role_codes and not {"user.manage", "role.manage"} <= auth.permissions:
        raise PlatformError(
            "ROLE_GRANT_FORBIDDEN",
            "授予管理员角色需要同时具备用户管理和角色管理权限",
            status_code=403,
            details={"role": "administrator"},
        )


def _assert_can_manage_target(db: Session, auth: AuthContext, target: User) -> None:
    assert_can_manage_existing_user(db, auth, target)


def active_admin_count(db: Session, exclude_user_id: str | None = None) -> int:
    query = (
        select(func.count(func.distinct(User.id)))
        .join(user_roles, user_roles.c.user_id == User.id)
        .join(Role, Role.id == user_roles.c.role_id)
        .where(User.status == "ACTIVE", Role.code.in_(ADMIN_ROLES))
    )
    if exclude_user_id:
        query = query.where(User.id != exclude_user_id)
    return int(db.scalar(query) or 0)


def _lock_users(db: Session) -> None:
    lock_authz_governance(db)


def invalidate_sessions(db: Session, user: User) -> None:
    invalidate_user_sessions(db, user)


def _get_user(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if not user:
        raise PlatformError("RESOURCE_NOT_FOUND", "用户不存在", status_code=404)
    return user


@router.get("/users")
def users(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("user.manage")),
    q: str | None = None,
    status: str | None = None,
    role: str | None = None,
    enterprise_id: str | None = None,
) -> list[dict]:
    query = select(User).order_by(User.username)
    if q:
        like = f"%{q.strip()}%"
        query = query.where(
            User.username.ilike(like) | User.display_name.ilike(like) | User.email.ilike(like)
        )
    if status:
        query = query.where(User.status == status)
    if enterprise_id and not getattr(auth, "enterprise_id", None):
        if enterprise_id == "__PLATFORM__":
            query = query.where(User.enterprise_id.is_(None))
        else:
            query = query.where(User.enterprise_id == enterprise_id)
    rows = [
        public_user(db, x)
        for x in db.scalars(query).all()
        if is_user_visible_to_admin(db, auth, x)
    ]
    if role:
        rows = [row for row in rows if role in row["roles"]]
    return rows


@router.get("/users/{user_id}")
def user_detail(
    user_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("user.manage"))
) -> dict:
    user = _get_user(db, user_id)
    if not is_user_visible_to_admin(db, auth, user):
        raise PlatformError("RESOURCE_NOT_FOUND", "用户不存在", status_code=404)
    return public_user(db, user)


@router.put("/users/{user_id}/authorization")
def update_user_authorization(
    user_id: str,
    payload: UserAuthorizationInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("user.manage")),
) -> dict:
    view, changed = apply_user_authorization(
        db,
        auth=auth,
        target_user_id=user_id,
        expected_authz_revision=payload.expected_authz_revision,
        role_codes=payload.role_codes,
        overrides=[item.model_dump() for item in payload.overrides],
        scope_mode=payload.scope_mode,
        site_ids=payload.site_ids,
        robot_ids=payload.robot_ids,
        reason=payload.reason,
        audit_meta=request_meta(request),
    )
    db.commit()
    if changed:
        release_user_leases(user_id, "PERMISSION_CHANGED")
        reconcile_media_sessions(db, user_id=user_id)
        db.commit()
    return view


@router.post("/users", status_code=201)
def create_user(
    payload: UserInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("user.manage")),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    body = payload.model_dump(exclude={"password"})
    if idempotency_key:
        cached = lookup(
            db, actor_id=auth.user.id, endpoint="/admin/users", key=idempotency_key, payload=body
        )
        if cached:
            return cached.response_json
    role_codes = set(payload.role_codes)
    if role_codes and not role_codes <= {"viewer"} and "role.manage" not in auth.permissions:
        raise PlatformError(
            "ROLE_GRANT_FORBIDDEN", "缺少角色管理权限，只能创建只读用户", status_code=403
        )
    assert_can_grant(db, auth, role_codes)

    # 确定目标企业（企业管理员强制锁定本企业；平台管理员可显式指定企业）
    actor_ent_id = getattr(auth, "enterprise_id", None)
    target_ent_id = actor_ent_id if actor_ent_id else (payload.enterprise_id or None)
    target_ent: Enterprise | None = None
    if target_ent_id:
        target_ent = db.get(Enterprise, target_ent_id)
        if not target_ent:
            raise PlatformError("ENTERPRISE_NOT_FOUND", "指定企业不存在", status_code=404)
        if target_ent.status != "ACTIVE":
            raise PlatformError("ENTERPRISE_SUSPENDED", "该企业已停用，无法新建账号", status_code=409)
        if role_codes & {"super_admin", "administrator"}:
            raise PlatformError("ROLE_GRANT_FORBIDDEN", "企业账号不能授予平台管理员角色", status_code=403)
        current_users = int(
            db.scalar(select(func.count(User.id)).where(User.enterprise_id == target_ent.id)) or 0
        )
        if current_users >= int(target_ent.max_users or 0):
            raise PlatformError(
                "ENTERPRISE_USER_QUOTA_EXCEEDED",
                f"企业「{target_ent.name}」已达到最大账号配额（{target_ent.max_users} 人）",
                status_code=409,
            )

    normalized_email = normalize_and_validate_email(payload.email, target_ent)
    raw_username = (payload.username or "").strip()
    if not raw_username:
        if not normalized_email:
            raise PlatformError("USERNAME_REQUIRED", "请填写登录账号或企业邮箱", status_code=422)
        raw_username = normalized_email[:64]

    if db.scalar(select(User).where(func.lower(User.username) == raw_username.lower())):
        raise PlatformError("USERNAME_EXISTS", "用户名已存在", status_code=409)
    if normalized_email and db.scalar(select(User).where(func.lower(User.email) == normalized_email)):
        raise PlatformError("EMAIL_EXISTS", "该企业邮箱已被其他账号使用", status_code=409)

    wanted_robots = {r.strip() for r in payload.robot_ids if r and r.strip()}
    if wanted_robots:
        from app.core.dependencies import load_enterprise_robot_ids
        from app.db.models import Robot

        existing_rids = set(db.scalars(select(Robot.id).where(Robot.id.in_(wanted_robots))).all())
        if wanted_robots - existing_rids:
            raise PlatformError("ROBOT_NOT_FOUND", "包含不存在的车辆 ID", status_code=422)
        if target_ent:
            ent_rids = load_enterprise_robot_ids(db, target_ent.id)
            if not (wanted_robots <= ent_rids):
                raise PlatformError(
                    "TARGET_SCOPE_OUT_OF_BOUNDS",
                    "所选车辆超出该企业已分配的车辆范围",
                    status_code=403,
                )
        elif auth.scope_mode != "GLOBAL":
            from app.core.scope import scoped_robot_ids

            allowed_rids = scoped_robot_ids(db, auth) or set()
            if not (wanted_robots <= allowed_rids):
                raise PlatformError("TARGET_SCOPE_OUT_OF_BOUNDS", "所选车辆超出操作者权限范围", status_code=403)

    row = User(
        username=raw_username,
        email=normalized_email,
        enterprise_id=target_ent.id if target_ent else None,
        display_name=payload.display_name,
        department_label=payload.department_label,
        contact=payload.contact,
        password_hash=hash_password(payload.password),
        must_change_password=True,
        status="ACTIVE",
        scope_mode="ASSIGNED",
        token_version=0,
    )
    db.add(row)
    db.flush()
    roles = db.scalars(select(Role).where(Role.code.in_(role_codes))).all()
    for role_row in roles:
        db.execute(insert(user_roles).values(user_id=row.id, role_id=role_row.id))
    for rid in sorted(wanted_robots):
        db.add(UserVehicleScope(user_id=row.id, robot_id=rid))
    db.flush()
    response = public_user(db, row)
    write_audit(
        db,
        action="USER_CREATE",
        resource_type="USER",
        user_id=auth.user.id,
        resource_id=row.id,
        after={
            "username": row.username,
            "email": row.email,
            "enterprise_id": row.enterprise_id,
            "display_name": row.display_name,
            "roles": sorted(role_codes),
            "robot_ids": sorted(wanted_robots),
        },
        **request_meta(request),
    )
    if idempotency_key:
        store(
            db,
            actor_id=auth.user.id,
            endpoint="/admin/users",
            key=idempotency_key,
            payload=body,
            response=response,
        )
    db.commit()
    return response


@router.patch("/users/{user_id}")
def update_user_profile(
    user_id: str,
    payload: UserProfileInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("user.manage")),
) -> dict:
    user = _get_user(db, user_id)
    _assert_can_manage_target(db, auth, user)
    target_ent = db.get(Enterprise, user.enterprise_id) if user.enterprise_id else None
    before = {
        "display_name": user.display_name,
        "email": user.email,
        "employee_code": user.employee_code,
        "department_label": user.department_label,
        "contact": user.contact,
    }
    user.display_name = payload.display_name
    if payload.email is not None:
        normalized_email = normalize_and_validate_email(payload.email, target_ent)
        if normalized_email and db.scalar(
            select(User).where(func.lower(User.email) == normalized_email, User.id != user.id)
        ):
            raise PlatformError("EMAIL_EXISTS", "该企业邮箱已被其他账号使用", status_code=409)
        user.email = normalized_email
    if payload.employee_code is not None:
        user.employee_code = payload.employee_code or None
    if payload.department_label is not None:
        user.department_label = payload.department_label or None
    if payload.contact is not None:
        user.contact = payload.contact or None
    write_audit(
        db,
        action="USER_PROFILE_UPDATE",
        resource_type="USER",
        user_id=auth.user.id,
        resource_id=user.id,
        before=before,
        after={
            "display_name": user.display_name,
            "email": user.email,
            "employee_code": user.employee_code,
            "department_label": user.department_label,
            "contact": user.contact,
        },
        **request_meta(request),
    )
    db.commit()
    return public_user(db, user)


def _set_roles(
    user_id: str, role_codes: list[str], request: Request, db: Session, auth: AuthContext
) -> dict:
    user = _get_user(db, user_id)
    wanted = set(role_codes)
    if user.id == auth.user.id:
        raise PlatformError(
            "SELF_ROLE_CHANGE_FORBIDDEN", "不能修改自己的角色，请由其他管理员操作", status_code=403
        )
    _assert_can_manage_target(db, auth, user)
    assert_can_grant(db, auth, wanted)
    _lock_users(db)
    before = user_roles_of(db, user.id)
    # 撤销 super_admin 同样需要 super_admin（_assert_can_manage_target 已覆盖）。
    if (
        user.status == "ACTIVE"
        and set(before) & ADMIN_ROLES
        and not wanted & ADMIN_ROLES
        and active_admin_count(db, exclude_user_id=user.id) == 0
    ):
        raise PlatformError(
            "LAST_ADMIN_PROTECTED", "不能移除系统中最后一个有效管理员的管理员角色", status_code=409
        )
    if (
        user.status == "ACTIVE"
        and "super_admin" in before
        and "super_admin" not in wanted
        and user.scope_mode == "GLOBAL"
        and count_other_recoverable_super_admins(db, exclude_user_id=user.id) == 0
    ):
        raise PlatformError(
            "LAST_ADMIN_PROTECTED", "不能移除系统中最后一个可恢复平台的有效超级管理员", status_code=409
        )
    roles = db.scalars(select(Role).where(Role.code.in_(wanted))).all()
    db.execute(delete(user_roles).where(user_roles.c.user_id == user.id))
    for role_row in roles:
        db.execute(insert(user_roles).values(user_id=user.id, role_id=role_row.id))
    changed = sorted(wanted) != before
    if changed:
        invalidate_sessions(db, user)
    write_audit(
        db,
        action="USER_ROLES_UPDATE",
        resource_type="USER",
        user_id=auth.user.id,
        resource_id=user.id,
        before={"roles": before},
        after={"roles": sorted(wanted), "sessions_revoked": changed},
        **request_meta(request),
    )
    db.commit()
    if changed:
        release_user_leases(user.id, "PERMISSION_CHANGED")
        reconcile_media_sessions(db, user_id=user.id)
        db.commit()
    return {"user_id": user.id, "roles": sorted(wanted), "sessions_revoked": changed}


@router.put("/users/{user_id}/roles")
def set_roles(
    user_id: str,
    payload: RoleAssignInput | list[str],
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("role.manage")),
) -> dict:
    # 兼容旧客户端直接提交 ["viewer"] 数组。
    codes = payload if isinstance(payload, list) else payload.role_codes
    if not codes:
        raise PlatformError("ROLE_REQUIRED", "至少保留一个角色", status_code=400)
    return _set_roles(user_id, codes, request, db, auth)


@router.put("/users/{user_id}/status")
def set_user_status(
    user_id: str,
    payload: UserStatusInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("user.manage")),
) -> dict:
    user = _get_user(db, user_id)
    if user.id == auth.user.id:
        raise PlatformError(
            "SELF_STATUS_CHANGE_FORBIDDEN", "不能停用或启用自己的账号", status_code=403
        )
    _assert_can_manage_target(db, auth, user)
    _lock_users(db)
    before = user.status
    if payload.status == before:
        return public_user(db, user)
    if (
        payload.status == "DISABLED"
        and set(user_roles_of(db, user.id)) & ADMIN_ROLES
        and active_admin_count(db, exclude_user_id=user.id) == 0
    ):
        raise PlatformError(
            "LAST_ADMIN_PROTECTED", "不能停用系统中最后一个有效管理员", status_code=409
        )
    if (
        payload.status == "DISABLED"
        and "super_admin" in user_roles_of(db, user.id)
        and user.scope_mode == "GLOBAL"
        and count_other_recoverable_super_admins(db, exclude_user_id=user.id) == 0
    ):
        raise PlatformError(
            "LAST_ADMIN_PROTECTED", "不能停用系统中最后一个可恢复平台的有效超级管理员", status_code=409
        )
    user.status = payload.status
    if payload.status == "DISABLED":
        user.deactivated_at = datetime.now(UTC)
        user.deactivated_by = auth.user.id
    else:
        user.deactivated_at = None
        user.deactivated_by = None
        user.failed_attempts = 0
        user.locked_until = None
    invalidate_sessions(db, user)
    write_audit(
        db,
        action="USER_DISABLE" if payload.status == "DISABLED" else "USER_ENABLE",
        resource_type="USER",
        user_id=auth.user.id,
        resource_id=user.id,
        before={"status": before},
        after={"status": user.status, "reason": payload.reason, "sessions_revoked": True},
        **request_meta(request),
    )
    db.commit()
    release_user_leases(
        user.id, "USER_DISABLED" if payload.status == "DISABLED" else "USER_ENABLED"
    )
    reconcile_media_sessions(db, user_id=user.id)
    db.commit()
    return public_user(db, user)


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: str,
    payload: PasswordResetInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("user.manage")),
) -> dict:
    user = _get_user(db, user_id)
    if user.id == auth.user.id:
        raise PlatformError(
            "SELF_RESET_FORBIDDEN", "请通过“修改密码”修改自己的密码", status_code=403
        )
    _assert_can_manage_target(db, auth, user)
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = True
    user.failed_attempts = 0
    user.locked_until = None
    invalidate_sessions(db, user)
    write_audit(
        db,
        action="USER_PASSWORD_RESET",
        resource_type="USER",
        user_id=auth.user.id,
        resource_id=user.id,
        after={"must_change_password": True, "sessions_revoked": True},
        **request_meta(request),
    )
    db.commit()
    release_user_leases(user.id, "PASSWORD_RESET")
    reconcile_media_sessions(db, user_id=user.id)
    db.commit()
    return {"user_id": user.id, "must_change_password": True, "sessions_revoked": True}


@router.get("/roles")
def roles(
    db: DbSession, auth: AuthContext = Depends(require_permission("role.manage"))
) -> list[dict]:
    return [serialize_model(x) for x in db.scalars(select(Role).order_by(Role.code)).all()]


@router.get("/permissions")
def permissions(
    db: DbSession, auth: AuthContext = Depends(require_permission("role.manage"))
) -> list[dict]:
    return [
        serialize_model(x) for x in db.scalars(select(Permission).order_by(Permission.code)).all()
    ]


PERMISSION_GROUPS: list[dict] = [
    {
        "key": "pages",
        "title": "页面访问权限",
        "description": "逐页控制用户登录后可见与可访问的界面模块（客户操作员默认仅开放综合监控工作台）",
        "codes": [
            "page.monitor",
            "page.robots",
            "page.tasks",
            "page.patrol",
            "page.alarms",
            "page.maps",
            "page.parking",
            "page.scene_editor",
            "page.history",
            "page.audit",
            "page.users",
            "page.enterprises",
            "page.settings",
        ],
    },
    {
        "key": "monitoring",
        "title": "车辆监控与视频",
        "description": "控制车辆状态、位置、遥测、50车车队底盘健康及可见光/红外视频权限",
        "codes": [
            "robot.read",
            "robot.telemetry.read",
            "robot.location.read",
            "fleet.telemetry.read",
            "media.live.read",
            "media.thermal.read",
        ],
    },
    {
        "key": "control",
        "title": "运动、机构与任务控制",
        "description": "精细控制手动驾驶、急停、巡检、灭火、底盘机构及语音播报等可点击操作",
        "codes": [
            "robot.control.manual",
            "robot.control.stop",
            "robot.control.estop",
            "robot.control.reset_estop",
            "robot.control.force_release",
            "robot.control.task",
            "robot.control.device",
            "robot.control.voice",
            "task.read",
            "patrol.create",
            "extinguish.create",
        ],
    },
    {
        "key": "alarms_reports",
        "title": "告警处置与历史报告",
        "description": "控制火情告警确认/排除/解决、业务历史查看与报告导出",
        "codes": [
            "alarm.read",
            "alarm.ack",
            "alarm.confirm",
            "alarm.dismiss",
            "alarm.resolve",
            "patrol.report.read",
            "patrol.report.export",
            "history.read",
        ],
    },
    {
        "key": "maps",
        "title": "地图与场景编辑",
        "description": "控制地图查看、车位/点位/路线编辑、发布与资产导出",
        "codes": [
            "map.read",
            "map.edit",
            "map.asset.upload",
            "map.edit.parking",
            "map.edit.points",
            "map.edit.routes",
            "map.display.edit",
            "map.publish",
            "map.history.read",
            "asset.export",
        ],
    },
    {
        "key": "governance",
        "title": "设备管理、人员与审计",
        "description": "控制车辆/场地管理、账号权限分配、操作日志审计及系统配置",
        "codes": [
            "robot.manage",
            "site.manage",
            "user.manage",
            "role.manage",
            "permission.assign",
            "scope.manage",
            "enterprise.manage",
            "audit.read",
            "settings.manage",
        ],
    },
]


@router.get("/permission-catalog")
def permission_catalog(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("user.manage")),
) -> dict:
    """一次性返回成熟人员权限配置中心所需的完整元数据：分组权限目录、角色默认权限、可授权场地与车辆。"""
    from app.core.scope import allowed_site_ids, scoped_robot_ids
    from app.db.models import Robot, Site
    from app.db.models import role_permissions as rp_table

    perm_rows = db.scalars(select(Permission).order_by(Permission.code)).all()
    perm_by_code = {p.code: p for p in perm_rows}

    groups = []
    covered: set[str] = set()
    for grp in PERMISSION_GROUPS:
        items = []
        for code in grp["codes"]:
            p = perm_by_code.get(code)
            if p:
                covered.add(code)
                items.append({"code": p.code, "name": p.name})
        if items:
            groups.append(
                {
                    "key": grp["key"],
                    "title": grp["title"],
                    "description": grp["description"],
                    "permissions": items,
                }
            )
    extra = [{"code": p.code, "name": p.name} for p in perm_rows if p.code not in covered]
    if extra:
        groups.append(
            {
                "key": "other",
                "title": "其他权限",
                "description": "扩展权限项",
                "permissions": extra,
            }
        )

    role_rows = db.scalars(select(Role).order_by(Role.code)).all()
    rp_rows = db.execute(
        select(Role.code, Permission.code)
        .join(rp_table, rp_table.c.role_id == Role.id)
        .join(Permission, Permission.id == rp_table.c.permission_id)
    ).all()
    role_perm_map: dict[str, list[str]] = {r.code: [] for r in role_rows}
    for rcode, pcode in rp_rows:
        role_perm_map.setdefault(rcode, []).append(pcode)

    actor_ent_id = getattr(auth, "enterprise_id", None)
    roles_out = [
        {
            "code": r.code,
            "name": r.name,
            "permissions": sorted(role_perm_map.get(r.code, [])),
        }
        for r in role_rows
        if (not actor_ent_id or r.code not in {"super_admin", "administrator"})
    ]

    site_query = select(Site).where(Site.active.is_(True)).order_by(Site.code)
    allowed_sites = allowed_site_ids(db, auth)
    if actor_ent_id:
        sites_out = []
    else:
        if allowed_sites is not None:
            site_query = site_query.where(Site.id.in_(allowed_sites or {""}))
        sites_out = [
            {"id": s.id, "code": s.code, "name": s.name} for s in db.scalars(site_query).all()
        ]

    robot_query = select(Robot).order_by(Robot.vehicle_id)
    allowed_robots = scoped_robot_ids(db, auth)
    if allowed_robots is not None:
        robot_query = robot_query.where(Robot.id.in_(allowed_robots or {""}))
    robots_out = [
        {
            "id": r.id,
            "vehicle_id": r.vehicle_id,
            "name": r.name,
            "site_id": r.site_id,
            "online_state": r.online_state,
        }
        for r in db.scalars(robot_query).all()
    ]

    ent_info = None
    if actor_ent_id:
        ent = db.get(Enterprise, actor_ent_id)
        if ent:
            cur_users = int(
                db.scalar(select(func.count(User.id)).where(User.enterprise_id == ent.id)) or 0
            )
            ent_info = {
                "id": ent.id,
                "code": ent.code,
                "name": ent.name,
                "status": ent.status,
                "email_domains": list(ent.email_domains_json or []),
                "max_robots": ent.max_robots,
                "current_robots": len(auth.enterprise_robot_ids),
                "max_users": ent.max_users,
                "current_users": cur_users,
            }

    return {
        "groups": groups,
        "roles": roles_out,
        "sites": sites_out,
        "robots": robots_out,
        "actor_scope_mode": auth.scope_mode,
        "actor_permissions": sorted(auth.permissions),
        "enterprise": ent_info,
    }


@router.get("/audit")
def audit(
    db: DbSession, auth: AuthContext = Depends(require_permission("audit.read")), limit: int = 500
) -> list[dict]:
    # P1-02：与 /history/audit 使用同一范围规则，避免旁路读取全局审计。
    from app.modules.history.router import audit_scope_filters

    return [
        serialize_model(x)
        for x in db.scalars(
            select(AuditLog)
            .where(*audit_scope_filters(db, auth))
            .order_by(AuditLog.created_at.desc())
            .limit(min(limit, 2000))
        ).all()
    ]


@router.get("/settings")
def settings(
    db: DbSession, auth: AuthContext = Depends(require_permission("settings.manage"))
) -> list[dict]:
    return [
        serialize_model(x) for x in db.scalars(select(AppSetting).order_by(AppSetting.key)).all()
    ]


@router.put("/settings/{key}")
def update_setting(
    key: str,
    payload: SettingInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("settings.manage")),
) -> dict:
    row = db.get(AppSetting, key)
    if not row:
        row = AppSetting(key=key, value_json=payload.value)
        db.add(row)
    else:
        row.value_json = payload.value
    row.updated_by = auth.user.id
    write_audit(
        db,
        action="SETTING_UPDATE",
        resource_type="SETTING",
        user_id=auth.user.id,
        resource_id=key,
        after=payload.value,
        **request_meta(request),
    )
    db.commit()
    return serialize_model(row)

"""多租户企业管理 API（平台级企业 CRUD、车辆独占分配与级联回收、企业管理员一键开通、本企业概览）。"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.dependencies import (
    AuthContext,
    CurrentAuth,
    DbSession,
    request_meta,
    require_permission,
)
from app.core.errors import PlatformError
from app.core.security import hash_password
from app.core.websocket import release_user_leases
from app.db.models import (
    Enterprise,
    EnterpriseRobot,
    Robot,
    Role,
    Site,
    User,
    UserVehicleScope,
    user_roles,
)
from app.modules.admin.authz_service import invalidate_user_sessions, user_authorization_view
from app.modules.admin.router import (
    USERNAME_PATTERN,
    _validate_password,
    normalize_and_validate_email,
)
from app.modules.media.session_manager import reconcile_media_sessions

router = APIRouter(prefix="/api/v1/enterprises", tags=["enterprises"])

ENTERPRISE_CODE_PATTERN = r"^[A-Za-z0-9_-]{2,64}$"
DOMAIN_REGEX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def _normalize_domains(raw_domains: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_domains:
        dom = str(item or "").strip().lower().lstrip("@")
        if not dom:
            continue
        if not DOMAIN_REGEX.match(dom):
            raise PlatformError(
                "INVALID_EMAIL_DOMAIN",
                f"邮箱域名格式不正确：{item}",
                status_code=422,
                details={"domain": item},
            )
        if dom not in seen:
            seen.add(dom)
            out.append(dom)
    return out


def _require_platform_manager(auth: AuthContext) -> None:
    if getattr(auth, "enterprise_id", None):
        raise PlatformError(
            "PLATFORM_ADMIN_REQUIRED",
            "企业级账号无权执行平台企业管理操作",
            status_code=403,
        )


class EnterpriseCreateInput(BaseModel):
    code: str = Field(pattern=ENTERPRISE_CODE_PATTERN)
    name: str = Field(min_length=1, max_length=128)
    email_domains: list[str] = Field(default_factory=list, max_length=20)
    contact_name: str | None = Field(default=None, max_length=64)
    contact_email: str | None = Field(default=None, max_length=128)
    contact_phone: str | None = Field(default=None, max_length=64)
    max_robots: int = Field(default=10, ge=0, le=5000)
    max_users: int = Field(default=50, ge=0, le=10000)
    notes: str = Field(default="", max_length=2000)


class EnterpriseUpdateInput(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    email_domains: list[str] | None = Field(default=None, max_length=20)
    contact_name: str | None = Field(default=None, max_length=64)
    contact_email: str | None = Field(default=None, max_length=128)
    contact_phone: str | None = Field(default=None, max_length=64)
    max_robots: int | None = Field(default=None, ge=0, le=5000)
    max_users: int | None = Field(default=None, ge=0, le=10000)
    notes: str | None = Field(default=None, max_length=2000)


class EnterpriseStatusInput(BaseModel):
    status: str = Field(pattern=r"^(ACTIVE|SUSPENDED)$")
    reason: str = Field(default="", max_length=500)


class EnterpriseRobotsInput(BaseModel):
    robot_ids: list[str] = Field(default_factory=list, max_length=2000)
    transfer_existing: bool = Field(default=False)
    reason: str = Field(default="", max_length=500)


class EnterpriseAdminCreateInput(BaseModel):
    email: str = Field(min_length=3, max_length=128)
    username: str | None = Field(default=None, pattern=USERNAME_PATTERN)
    display_name: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=256)
    department_label: str | None = Field(default=None, max_length=128)
    contact: str | None = Field(default=None, max_length=128)

    @field_validator("password")
    @classmethod
    def _password_strength(cls, value: str) -> str:
        return _validate_password(value)


def _serialize_enterprise(
    db: Session,
    ent: Enterprise,
    *,
    include_members: bool = False,
) -> dict[str, Any]:
    er_rows = db.execute(
        select(EnterpriseRobot.robot_id, EnterpriseRobot.assigned_at)
        .where(EnterpriseRobot.enterprise_id == ent.id)
    ).all()
    robot_ids = [str(rid) for rid, _ in er_rows]
    assigned_at_map = {str(rid): ts.isoformat() if ts else None for rid, ts in er_rows}

    robots_out: list[dict[str, Any]] = []
    if robot_ids:
        robot_rows = db.scalars(
            select(Robot).where(Robot.id.in_(robot_ids)).order_by(Robot.vehicle_id)
        ).all()
        site_ids = {r.site_id for r in robot_rows if r.site_id}
        site_map = (
            {s.id: s.name for s in db.scalars(select(Site).where(Site.id.in_(site_ids))).all()}
            if site_ids
            else {}
        )
        robots_out = [
            {
                "id": r.id,
                "vehicle_id": r.vehicle_id,
                "name": r.name,
                "model": r.model,
                "site_id": r.site_id,
                "site_name": site_map.get(r.site_id, ""),
                "online_state": r.online_state,
                "battery": r.battery,
                "assigned_at": assigned_at_map.get(r.id),
            }
            for r in robot_rows
        ]

    users_rows = db.scalars(
        select(User).where(User.enterprise_id == ent.id).order_by(User.created_at.desc())
    ).all()
    admin_count = 0
    active_user_count = 0
    members_out: list[dict[str, Any]] = []
    for u in users_rows:
        if u.status == "ACTIVE":
            active_user_count += 1
        u_roles = list(
            db.scalars(
                select(Role.code)
                .join(user_roles, user_roles.c.role_id == Role.id)
                .where(user_roles.c.user_id == u.id)
            ).all()
        )
        if "enterprise_admin" in u_roles:
            admin_count += 1
        if include_members:
            members_out.append(user_authorization_view(db, u))

    payload: dict[str, Any] = {
        "id": ent.id,
        "code": ent.code,
        "name": ent.name,
        "status": ent.status,
        "email_domains": list(ent.email_domains_json or []),
        "contact_name": ent.contact_name,
        "contact_email": ent.contact_email,
        "contact_phone": ent.contact_phone,
        "max_robots": int(ent.max_robots or 0),
        "max_users": int(ent.max_users or 0),
        "notes": ent.notes or "",
        "robot_count": len(robots_out),
        "user_count": len(users_rows),
        "active_user_count": active_user_count,
        "admin_count": admin_count,
        "robots": robots_out,
        "created_at": ent.created_at.isoformat() if ent.created_at else None,
        "updated_at": ent.updated_at.isoformat() if ent.updated_at else None,
    }
    if include_members:
        payload["members"] = members_out
    return payload


def _get_enterprise(db: Session, enterprise_id: str) -> Enterprise:
    ent = db.get(Enterprise, enterprise_id)
    if not ent:
        raise PlatformError("ENTERPRISE_NOT_FOUND", "企业不存在", status_code=404)
    return ent


@router.get("/my")
def my_enterprise(db: DbSession, auth: CurrentAuth) -> dict:
    """当前登录用户所属企业概览（平台账号返回 enterprise=None）。"""
    if not auth.enterprise_id:
        return {"enterprise": None}
    ent = db.get(Enterprise, auth.enterprise_id)
    if not ent:
        return {"enterprise": None}
    return {"enterprise": _serialize_enterprise(db, ent, include_members=False)}


@router.get("/fleet-pool")
def enterprise_fleet_pool(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("enterprise.manage")),
) -> list[dict]:
    """平台全部车辆及当前归属企业状态，供企业车辆分配弹窗展示。"""
    _require_platform_manager(auth)
    robots = db.scalars(select(Robot).order_by(Robot.vehicle_id)).all()
    sites = {s.id: s.name for s in db.scalars(select(Site)).all()}
    ent_map = {e.id: e for e in db.scalars(select(Enterprise)).all()}
    er_map = {
        str(er.robot_id): str(er.enterprise_id)
        for er in db.scalars(select(EnterpriseRobot)).all()
    }
    out = []
    for r in robots:
        owner_id = er_map.get(r.id)
        owner = ent_map.get(owner_id) if owner_id else None
        out.append(
            {
                "id": r.id,
                "vehicle_id": r.vehicle_id,
                "name": r.name,
                "model": r.model,
                "site_id": r.site_id,
                "site_name": sites.get(r.site_id, ""),
                "online_state": r.online_state,
                "battery": r.battery,
                "enterprise_id": owner.id if owner else None,
                "enterprise_code": owner.code if owner else None,
                "enterprise_name": owner.name if owner else None,
            }
        )
    return out


@router.get("")
def list_enterprises(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("enterprise.manage")),
    q: str | None = None,
    status: str | None = None,
) -> list[dict]:
    _require_platform_manager(auth)
    query = select(Enterprise).order_by(Enterprise.created_at.desc())
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(Enterprise.name.ilike(like) | Enterprise.code.ilike(like))
    if status in ("ACTIVE", "SUSPENDED"):
        query = query.where(Enterprise.status == status)
    return [_serialize_enterprise(db, ent) for ent in db.scalars(query).all()]


@router.post("", status_code=201)
def create_enterprise(
    payload: EnterpriseCreateInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("enterprise.manage")),
) -> dict:
    _require_platform_manager(auth)
    code = payload.code.strip().upper()
    if db.scalar(select(Enterprise).where(func.lower(Enterprise.code) == code.lower())):
        raise PlatformError("ENTERPRISE_CODE_EXISTS", f"企业编码 {code} 已存在", status_code=409)
    domains = _normalize_domains(payload.email_domains)
    contact_email = normalize_and_validate_email(payload.contact_email, None) if payload.contact_email else None
    ent = Enterprise(
        code=code,
        name=payload.name.strip(),
        status="ACTIVE",
        email_domains_json=domains,
        contact_name=(payload.contact_name or "").strip() or None,
        contact_email=contact_email,
        contact_phone=(payload.contact_phone or "").strip() or None,
        max_robots=payload.max_robots,
        max_users=payload.max_users,
        notes=payload.notes.strip(),
        created_by=auth.user.id,
    )
    db.add(ent)
    db.flush()
    write_audit(
        db,
        action="ENTERPRISE_CREATE",
        resource_type="ENTERPRISE",
        user_id=auth.user.id,
        resource_id=ent.id,
        after={
            "code": ent.code,
            "name": ent.name,
            "email_domains": domains,
            "max_robots": ent.max_robots,
            "max_users": ent.max_users,
        },
        **request_meta(request),
    )
    db.commit()
    return _serialize_enterprise(db, ent, include_members=True)


@router.get("/{enterprise_id}")
def enterprise_detail(
    enterprise_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("enterprise.manage")),
) -> dict:
    _require_platform_manager(auth)
    ent = _get_enterprise(db, enterprise_id)
    return _serialize_enterprise(db, ent, include_members=True)


@router.patch("/{enterprise_id}")
def update_enterprise(
    enterprise_id: str,
    payload: EnterpriseUpdateInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("enterprise.manage")),
) -> dict:
    _require_platform_manager(auth)
    ent = _get_enterprise(db, enterprise_id)
    before = {
        "name": ent.name,
        "email_domains": list(ent.email_domains_json or []),
        "max_robots": ent.max_robots,
        "max_users": ent.max_users,
    }
    if payload.name is not None:
        ent.name = payload.name.strip()
    if payload.email_domains is not None:
        ent.email_domains_json = _normalize_domains(payload.email_domains)
    if payload.contact_name is not None:
        ent.contact_name = payload.contact_name.strip() or None
    if payload.contact_email is not None:
        ent.contact_email = normalize_and_validate_email(payload.contact_email, None) if payload.contact_email.strip() else None
    if payload.contact_phone is not None:
        ent.contact_phone = payload.contact_phone.strip() or None
    if payload.max_robots is not None:
        cur_robots = int(
            db.scalar(select(func.count(EnterpriseRobot.robot_id)).where(EnterpriseRobot.enterprise_id == ent.id)) or 0
        )
        if payload.max_robots < cur_robots:
            raise PlatformError(
                "QUOTA_BELOW_CURRENT",
                f"车辆配额不能小于当前已分配车辆数（{cur_robots} 台）",
                status_code=409,
            )
        ent.max_robots = payload.max_robots
    if payload.max_users is not None:
        cur_users = int(db.scalar(select(func.count(User.id)).where(User.enterprise_id == ent.id)) or 0)
        if payload.max_users < cur_users:
            raise PlatformError(
                "QUOTA_BELOW_CURRENT",
                f"账号配额不能小于当前已有账号数（{cur_users} 人）",
                status_code=409,
            )
        ent.max_users = payload.max_users
    if payload.notes is not None:
        ent.notes = payload.notes.strip()

    write_audit(
        db,
        action="ENTERPRISE_UPDATE",
        resource_type="ENTERPRISE",
        user_id=auth.user.id,
        resource_id=ent.id,
        before=before,
        after={
            "name": ent.name,
            "email_domains": list(ent.email_domains_json or []),
            "max_robots": ent.max_robots,
            "max_users": ent.max_users,
        },
        **request_meta(request),
    )
    db.commit()
    return _serialize_enterprise(db, ent, include_members=True)


@router.post("/{enterprise_id}/status")
def set_enterprise_status(
    enterprise_id: str,
    payload: EnterpriseStatusInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("enterprise.manage")),
) -> dict:
    _require_platform_manager(auth)
    ent = _get_enterprise(db, enterprise_id)
    before_status = ent.status
    ent.status = payload.status

    revoked_user_ids: list[str] = []
    if payload.status == "SUSPENDED" and before_status != "SUSPENDED":
        members = db.scalars(select(User).where(User.enterprise_id == ent.id)).all()
        for member in members:
            invalidate_user_sessions(db, member)
            revoked_user_ids.append(member.id)

    write_audit(
        db,
        action="ENTERPRISE_SUSPEND" if payload.status == "SUSPENDED" else "ENTERPRISE_ENABLE",
        resource_type="ENTERPRISE",
        user_id=auth.user.id,
        resource_id=ent.id,
        before={"status": before_status},
        after={
            "status": ent.status,
            "reason": payload.reason,
            "revoked_users": len(revoked_user_ids),
        },
        **request_meta(request),
    )
    db.commit()

    for uid in revoked_user_ids:
        release_user_leases(uid, "ENTERPRISE_SUSPENDED")
        reconcile_media_sessions(db, user_id=uid)
    if revoked_user_ids:
        db.commit()

    return _serialize_enterprise(db, ent, include_members=True)


@router.put("/{enterprise_id}/robots")
def assign_enterprise_robots(
    enterprise_id: str,
    payload: EnterpriseRobotsInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("enterprise.manage")),
) -> dict:
    """原子分配/回收企业车辆，回收或移交时自动级联撤销原企业成员的该车权限与活跃会话。"""
    _require_platform_manager(auth)
    ent = _get_enterprise(db, enterprise_id)

    wanted = {rid.strip() for rid in payload.robot_ids if rid and rid.strip()}
    if len(wanted) > int(ent.max_robots or 0):
        raise PlatformError(
            "ENTERPRISE_ROBOT_QUOTA_EXCEEDED",
            f"企业「{ent.name}」最多允许分配 {ent.max_robots} 台车（当前请求 {len(wanted)} 台）",
            status_code=409,
        )

    if wanted:
        existing_robots = set(db.scalars(select(Robot.id).where(Robot.id.in_(wanted))).all())
        missing = wanted - existing_robots
        if missing:
            raise PlatformError("ROBOT_NOT_FOUND", "包含不存在的车辆 ID", status_code=422, details={"robot_ids": sorted(missing)})

    old_rows = db.scalars(select(EnterpriseRobot).where(EnterpriseRobot.enterprise_id == ent.id)).all()
    old_robot_ids = {str(r.robot_id) for r in old_rows}

    # 检查是否与其他企业冲突
    conflicts = (
        db.scalars(
            select(EnterpriseRobot).where(
                EnterpriseRobot.robot_id.in_(wanted),
                EnterpriseRobot.enterprise_id != ent.id,
            )
        ).all()
        if wanted
        else []
    )
    if conflicts and not payload.transfer_existing:
        conflict_ent_ids = {c.enterprise_id for c in conflicts}
        ent_names = {
            e.id: e.name for e in db.scalars(select(Enterprise).where(Enterprise.id.in_(conflict_ent_ids))).all()
        }
        robot_codes = {
            r.id: r.vehicle_id
            for r in db.scalars(select(Robot).where(Robot.id.in_({c.robot_id for c in conflicts}))).all()
        }
        details = [
            {"robot_id": c.robot_id, "vehicle_id": robot_codes.get(c.robot_id, c.robot_id), "owner": ent_names.get(c.enterprise_id, "")}
            for c in conflicts
        ]
        desc = "、".join(f"{d['vehicle_id']}（属 {d['owner']}）" for d in details)
        raise PlatformError(
            "ROBOT_ALREADY_ASSIGNED",
            f"以下车辆已分配给其他企业：{desc}。如需移交请勾选「允许从原企业移交」。",
            status_code=409,
            details={"conflicts": details},
        )

    # 需要撤销会话与车权的用户集合
    affected_user_ids: set[str] = set()

    # 1) 处理从其他企业移交过来的车辆：清理原企业成员对该车的 UserVehicleScope + 失效会话
    if conflicts and payload.transfer_existing:
        by_old_ent: dict[str, set[str]] = {}
        for c in conflicts:
            by_old_ent.setdefault(c.enterprise_id, set()).add(c.robot_id)
            db.delete(c)
        db.flush()
        for prev_ent_id, moved_rids in by_old_ent.items():
            prev_users = db.scalars(select(User).where(User.enterprise_id == prev_ent_id)).all()
            prev_uids = [u.id for u in prev_users]
            if prev_uids:
                db.execute(
                    delete(UserVehicleScope).where(
                        UserVehicleScope.user_id.in_(prev_uids),
                        UserVehicleScope.robot_id.in_(moved_rids),
                    )
                )
                for u in prev_users:
                    invalidate_user_sessions(db, u)
                    affected_user_ids.add(u.id)

    # 2) 处理从本企业移除的车辆：清理本企业成员对该车的 UserVehicleScope + 失效会话
    removed_robot_ids = old_robot_ids - wanted
    added_robot_ids = wanted - old_robot_ids
    if removed_robot_ids:
        db.execute(
            delete(EnterpriseRobot).where(
                EnterpriseRobot.enterprise_id == ent.id,
                EnterpriseRobot.robot_id.in_(removed_robot_ids),
            )
        )
        ent_users = db.scalars(select(User).where(User.enterprise_id == ent.id)).all()
        ent_uids = [u.id for u in ent_users]
        if ent_uids:
            db.execute(
                delete(UserVehicleScope).where(
                    UserVehicleScope.user_id.in_(ent_uids),
                    UserVehicleScope.robot_id.in_(removed_robot_ids),
                )
            )
            for u in ent_users:
                invalidate_user_sessions(db, u)
                affected_user_ids.add(u.id)

    # 3) 新增本企业车辆分配
    for rid in sorted(added_robot_ids):
        db.add(EnterpriseRobot(enterprise_id=ent.id, robot_id=rid, assigned_by=auth.user.id))

    db.flush()
    write_audit(
        db,
        action="ENTERPRISE_ROBOTS_UPDATE",
        resource_type="ENTERPRISE",
        user_id=auth.user.id,
        resource_id=ent.id,
        before={"robot_ids": sorted(old_robot_ids)},
        after={
            "robot_ids": sorted(wanted),
            "added": sorted(added_robot_ids),
            "removed": sorted(removed_robot_ids),
            "transfer_existing": payload.transfer_existing,
            "affected_users_revoked": len(affected_user_ids),
            "reason": payload.reason,
        },
        **request_meta(request),
    )
    db.commit()

    for uid in affected_user_ids:
        release_user_leases(uid, "ENTERPRISE_ROBOT_REVOKED")
        reconcile_media_sessions(db, user_id=uid)
    if affected_user_ids:
        db.commit()

    return _serialize_enterprise(db, ent, include_members=True)


@router.post("/{enterprise_id}/admins", status_code=201)
def create_enterprise_admin(
    enterprise_id: str,
    payload: EnterpriseAdminCreateInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("enterprise.manage")),
) -> dict:
    """平台管理员一键为指定企业开通企业管理员账号（使用企业邮箱登录，动态享有该企业名下全部车辆权限）。"""
    _require_platform_manager(auth)
    if "user.manage" not in auth.permissions:
        raise PlatformError("PERMISSION_DENIED", "开通企业管理员需要同时具备 user.manage 权限", status_code=403)
    ent = _get_enterprise(db, enterprise_id)
    if ent.status != "ACTIVE":
        raise PlatformError("ENTERPRISE_SUSPENDED", "该企业已停用，请先启用后再开通管理员", status_code=409)

    cur_users = int(db.scalar(select(func.count(User.id)).where(User.enterprise_id == ent.id)) or 0)
    if cur_users >= int(ent.max_users or 0):
        raise PlatformError(
            "ENTERPRISE_USER_QUOTA_EXCEEDED",
            f"企业「{ent.name}」已达到最大账号配额（{ent.max_users} 人）",
            status_code=409,
        )

    normalized_email = normalize_and_validate_email(payload.email, ent)
    assert normalized_email is not None
    username = (payload.username or normalized_email[:64]).strip()
    if db.scalar(select(User).where(func.lower(User.email) == normalized_email)):
        raise PlatformError("EMAIL_EXISTS", "该企业邮箱已被注册", status_code=409)
    if db.scalar(select(User).where(func.lower(User.username) == username.lower())):
        raise PlatformError("USERNAME_EXISTS", f"登录账号 {username} 已存在", status_code=409)

    role_row = db.scalar(select(Role).where(Role.code == "enterprise_admin"))
    if not role_row:
        raise PlatformError("ROLE_NOT_FOUND", "系统缺少 enterprise_admin 角色，请先执行数据库迁移或初始化", status_code=500)

    user = User(
        username=username,
        email=normalized_email,
        enterprise_id=ent.id,
        display_name=payload.display_name.strip(),
        department_label=(payload.department_label or "").strip() or None,
        contact=(payload.contact or "").strip() or None,
        password_hash=hash_password(payload.password),
        must_change_password=True,
        status="ACTIVE",
        scope_mode="ASSIGNED",
        token_version=0,
    )
    db.add(user)
    db.flush()
    db.execute(insert(user_roles).values(user_id=user.id, role_id=role_row.id))
    db.flush()

    write_audit(
        db,
        action="ENTERPRISE_ADMIN_CREATE",
        resource_type="USER",
        user_id=auth.user.id,
        resource_id=user.id,
        after={
            "enterprise_id": ent.id,
            "enterprise_code": ent.code,
            "username": user.username,
            "email": user.email,
            "display_name": user.display_name,
            "roles": ["enterprise_admin"],
        },
        **request_meta(request),
    )
    db.commit()
    return user_authorization_view(db, user)

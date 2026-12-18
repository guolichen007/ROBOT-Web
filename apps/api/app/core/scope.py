"""R002 B1 显式多车/多站点数据访问范围（AuthContext 权威构造，fail-closed）。

核心规则（01 §3 & 16 §4）：
- 不再通过 ``settings.manage`` 自动赋予全局范围；仅 ``auth.scope_mode == "GLOBAL"`` 不限范围，
  且 GLOBAL 仍然必须逐项检查功能动作权限。
- ``scope_mode == "ASSIGNED"`` 的可见范围 = 显式 ``site_ids`` 下的车辆/地图 ∪ 显式 ``robot_ids``。
  二者均为空时范围为空（fail-closed，绝不静默回退到默认站点）。
- 历史记录（Task / FireEvent）优先按冻结 ``site_id_snapshot`` 归属检查，不随车辆后续调场变化；
  ``LEGACY_UNRESOLVED`` 且无明确归属的历史记录仅 GLOBAL 可见，绝不默认归属 R001。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import false, select

from app.core.config import get_settings
from app.core.errors import PlatformError
from app.db.models import FireEvent, Map, MapVersion, ParkingSlot, Robot, Site, Task

if TYPE_CHECKING:
    from app.core.dependencies import AuthContext


class OperatingSiteMisconfigured(PlatformError):
    """存在多个启用站点但未显式配置 OPERATING_SITE_CODE（或配置的站点不存在/未启用）。"""

    def __init__(self, reason: str, details: dict | None = None) -> None:
        super().__init__(
            "OPERATING_SITE_MISCONFIGURED",
            "运营站点配置错误：" + reason + "，请管理员设置 OPERATING_SITE_CODE",
            status_code=503,
            details=details or {},
        )


def operating_site(db) -> Site | None:
    """保留用于启动就绪检查与旧单站点诊断，不再作为普通账号的默认授权旁路。"""
    code = get_settings().operating_site_code.strip()
    if code:
        site = db.scalar(select(Site).where(Site.code == code))
        if not site or not site.active:
            raise OperatingSiteMisconfigured(
                "OPERATING_SITE_CODE 指向的站点不存在或未启用", {"operating_site_code": code}
            )
        return site
    active = db.scalars(select(Site).where(Site.active.is_(True)).order_by(Site.code)).all()
    if len(active) > 1:
        raise OperatingSiteMisconfigured(
            "存在多个启用站点但未设置 OPERATING_SITE_CODE",
            {"active_sites": [row.code for row in active]},
        )
    return active[0] if active else None


def operating_site_status(db) -> dict:
    try:
        site = operating_site(db)
    except OperatingSiteMisconfigured as exc:
        return {"ok": False, "code": exc.code, "message": exc.message, **exc.details}
    return {"ok": True, "site_code": site.code if site else None}


def _is_auth_context(subject: object) -> bool:
    return hasattr(subject, "scope_mode") and hasattr(subject, "site_ids") and hasattr(subject, "robot_ids")


def unrestricted(subject: AuthContext | set[str] | list[str]) -> bool:
    """仅显式 AuthContext.scope_mode == 'GLOBAL' 为全局数据范围；绝不以 settings.manage 放行。"""
    if _is_auth_context(subject):
        return getattr(subject, "scope_mode", "ASSIGNED") == "GLOBAL"
    return False


def allowed_site_ids(db, subject: AuthContext | set[str] | list[str]) -> set[str] | None:
    """None = GLOBAL 不限站点；空集合 = 无显式站点授权（fail-closed）。"""
    if _is_auth_context(subject):
        if subject.scope_mode == "GLOBAL":
            return None
        return set(subject.site_ids)
    return set()


def allowed_direct_robot_ids(subject: AuthContext | set[str] | list[str]) -> set[str]:
    if _is_auth_context(subject):
        return set(subject.robot_ids)
    return set()


def scoped_robot_ids(db, subject: AuthContext | set[str] | list[str]) -> set[str] | None:
    """None = GLOBAL 不限车辆；否则 = site_ids 下车辆 ∪ 显式 robot_ids。"""
    if unrestricted(subject):
        return None
    sites = allowed_site_ids(db, subject) or set()
    direct = allowed_direct_robot_ids(subject)
    by_site: set[str] = set()
    if sites:
        by_site = set(db.scalars(select(Robot.id).where(Robot.site_id.in_(sites))).all())
    return by_site | direct


def robot_visible(db, subject: AuthContext | set[str] | list[str], robot: Robot) -> bool:
    if unrestricted(subject):
        return True
    sites = allowed_site_ids(db, subject) or set()
    direct = allowed_direct_robot_ids(subject)
    return robot.site_id in sites or robot.id in direct


def assert_robot_visible(db, auth: AuthContext, robot: Robot) -> None:
    # 越权访问返回 404（与不存在一致），避免泄露其他站点/车辆是否存在。
    if not robot_visible(db, auth, robot):
        raise PlatformError("RESOURCE_NOT_FOUND", "机器人不存在", status_code=404)


def map_visible(db, auth: AuthContext, map_row: Map) -> bool:
    if unrestricted(auth):
        return True
    sites = allowed_site_ids(db, auth) or set()
    direct = allowed_direct_robot_ids(auth)
    if map_row.robot_id and map_row.robot_id in direct:
        return True
    if map_row.site_id in sites:
        return True
    # Enterprise-scoped users hold direct vehicle IDs without site-wide vehicle grants;
    # allow reading maps bound to their authorized vehicles or those vehicles' sites.
    if direct and getattr(auth, "enterprise_id", None):
        robot_rows = db.execute(
            select(Robot.site_id, Robot.current_map_id).where(Robot.id.in_(direct))
        ).all()
        for r_site, r_map in robot_rows:
            if r_map == map_row.id or (r_site and r_site == map_row.site_id):
                return True
    return False


def slot_site_id(db, slot_id: str | None) -> str | None:
    if not slot_id:
        return None
    return db.scalar(
        select(Map.site_id)
        .join(MapVersion, MapVersion.map_id == Map.id)
        .join(ParkingSlot, ParkingSlot.map_version_id == MapVersion.id)
        .where(ParkingSlot.id == slot_id)
    )


def task_visible(db, auth: AuthContext, task: Task) -> bool:
    """Task 历史可见性：优先使用冻结 site_id_snapshot（不随车辆调场变化），其次显式车辆授权。"""
    if unrestricted(auth):
        return True
    direct = allowed_direct_robot_ids(auth)
    if task.robot_id and task.robot_id in direct:
        return True
    sites = allowed_site_ids(db, auth) or set()
    if task.attribution_state == "FROZEN":
        return bool(task.site_id_snapshot and task.site_id_snapshot in sites)
    # LEGACY_UNRESOLVED without frozen site_id_snapshot: fail-closed for non-GLOBAL
    if task.site_id_snapshot:
        return task.site_id_snapshot in sites
    return False


def task_scope_clause(db, auth: AuthContext):
    if unrestricted(auth):
        return None
    sites = allowed_site_ids(db, auth) or set()
    direct = allowed_direct_robot_ids(auth)
    clauses = []
    if direct:
        clauses.append(Task.robot_id.in_(direct))
    if sites:
        clauses.append(Task.site_id_snapshot.in_(sites))
    if not clauses:
        return false()
    expr = clauses[0]
    for c in clauses[1:]:
        expr = expr | c
    return expr


def alarm_visible(db, subject: AuthContext | set[str] | list[str], alarm: FireEvent) -> bool:
    """FireEvent 可见性：优先冻结 site_id_snapshot，不随车辆后续调场泄露跨站历史。"""
    if unrestricted(subject):
        return True
    direct = allowed_direct_robot_ids(subject)
    if alarm.robot_id and alarm.robot_id in direct:
        return True
    sites = allowed_site_ids(db, subject) or set()
    if not sites:
        return False
    if alarm.site_id_snapshot:
        return alarm.site_id_snapshot in sites
    if alarm.attribution_state == "FROZEN":
        return False
    # Legacy fallback only when slot has unambiguous site ownership
    if alarm.parking_slot_id:
        return slot_site_id(db, alarm.parking_slot_id) in sites
    return False


def alarm_scope_clause(db, subject: AuthContext | set[str] | list[str]):
    """SQL 条件：冻结 site_id_snapshot ∪ 显式 robot_ids（不随车辆当前 site_id 漂移）。None = GLOBAL。"""
    if unrestricted(subject):
        return None
    sites = allowed_site_ids(db, subject) or set()
    direct = allowed_direct_robot_ids(subject)
    clauses = []
    if direct:
        clauses.append(FireEvent.robot_id.in_(direct))
    if sites:
        clauses.append(FireEvent.site_id_snapshot.in_(sites))
        slot_ids = (
            select(ParkingSlot.id)
            .join(MapVersion, MapVersion.id == ParkingSlot.map_version_id)
            .join(Map, Map.id == MapVersion.map_id)
            .where(Map.site_id.in_(sites))
        )
        clauses.append(
            FireEvent.site_id_snapshot.is_(None)
            & (FireEvent.attribution_state != "FROZEN")
            & FireEvent.parking_slot_id.in_(slot_ids)
        )
    if not clauses:
        return false()
    expr = clauses[0]
    for c in clauses[1:]:
        expr = expr | c
    return expr

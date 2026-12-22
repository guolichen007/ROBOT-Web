from __future__ import annotations

import copy
import math
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.dependencies import AuthContext, DbSession, request_meta, require_permission
from app.core.errors import PlatformError
from app.core.events import append_event
from app.core.idempotency import lookup, store
from app.core.scope import robot_visible, scoped_robot_ids
from app.core.serialization import serialize_model
from app.db.models import AppSetting, MapVersion, Robot, Task, TaskEvent, User
from app.modules.admin.authz_service import is_user_visible_to_admin
from app.modules.commands.service import (
    assert_robot_can_execute,
    create_durable_command,
    task_code,
)
from app.modules.robots.router import find_robot

router = APIRouter(prefix="/api/v1/patrol-routes", tags=["patrol-routes"])

REGISTRY_SETTING_KEY = "patrol_routes_registry_v1"
MANAGE_PERMISSIONS = frozenset({"map.edit.routes", "map.edit", "user.manage", "permission.assign", "settings.manage"})
WEEKDAY_CODES = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")


def _quat_yaw(oz: float, ow: float) -> float:
    return round(math.atan2(2.0 * ow * oz, 1.0 - 2.0 * oz * oz), 4)


def _route_length_m(waypoints: list[dict[str, Any]], closed: bool = False) -> float:
    if len(waypoints) < 2:
        return 0.0
    total = 0.0
    for i in range(len(waypoints) - 1):
        dx = float(waypoints[i + 1]["x"]) - float(waypoints[i]["x"])
        dy = float(waypoints[i + 1]["y"]) - float(waypoints[i]["y"])
        total += math.hypot(dx, dy)
    if closed and len(waypoints) >= 3:
        dx = float(waypoints[0]["x"]) - float(waypoints[-1]["x"])
        dy = float(waypoints[0]["y"]) - float(waypoints[-1]["y"])
        total += math.hypot(dx, dy)
    return round(total, 1)


# 从 R002 车端 /home/tl/firerobot_ws/src/navigation/config/waypoints.xml 与 waypoints2.xml 精确读取的 2 条真实巡检路径
_R002_ROUTE_1_WAYPOINTS = [
    {"name": "1", "x": 18.5825, "y": 0.0515, "yaw": _quat_yaw(-0.0307066, 0.999528), "dwell_s": 0},
    {"name": "2", "x": 35.0922, "y": -0.7794, "yaw": _quat_yaw(-0.0349224, 0.99939), "dwell_s": 0},
    {"name": "3", "x": 64.9137, "y": -2.0043, "yaw": _quat_yaw(0.742042, 0.670353), "dwell_s": 0},
    {"name": "4", "x": 64.4712, "y": 3.4192, "yaw": _quat_yaw(0.701307, 0.712859), "dwell_s": 0},
    {"name": "5", "x": 66.383, "y": 39.2514, "yaw": _quat_yaw(0.698384, 0.715724), "dwell_s": 0},
    {"name": "6", "x": 79.4662, "y": 39.0438, "yaw": _quat_yaw(-0.00810167, 0.999967), "dwell_s": 0},
    {"name": "7", "x": 83.3315, "y": 41.1585, "yaw": _quat_yaw(0.699999, 0.714144), "dwell_s": 0},
    {"name": "8", "x": 79.7959, "y": 43.7828, "yaw": _quat_yaw(1.0, -0.000653581), "dwell_s": 0},
    {"name": "9", "x": 65.2175, "y": 47.2413, "yaw": _quat_yaw(0.776869, 0.629662), "dwell_s": 0},
    {"name": "10", "x": 59.9141, "y": 61.731, "yaw": _quat_yaw(0.999391, -0.0348916), "dwell_s": 0},
    {"name": "11", "x": 45.9199, "y": 63.3852, "yaw": _quat_yaw(0.999962, 0.00873884), "dwell_s": 0},
]

_R002_ROUTE_2_WAYPOINTS = [
    {"name": "1", "x": 18.5825, "y": 0.0515, "yaw": _quat_yaw(-0.0307066, 0.999528), "dwell_s": 0},
    {"name": "2", "x": 35.0922, "y": -0.7794, "yaw": _quat_yaw(-0.0349224, 0.99939), "dwell_s": 0},
    {"name": "3", "x": 64.9137, "y": -2.0043, "yaw": _quat_yaw(0.742042, 0.670353), "dwell_s": 0},
    {"name": "4", "x": 64.4712, "y": 3.4192, "yaw": _quat_yaw(0.701307, 0.712859), "dwell_s": 0},
    {"name": "5", "x": 66.383, "y": 39.2514, "yaw": _quat_yaw(0.698384, 0.715724), "dwell_s": 0},
    {"name": "9", "x": 65.2175, "y": 47.2413, "yaw": _quat_yaw(0.776869, 0.629662), "dwell_s": 0},
    {"name": "10", "x": 59.9141, "y": 61.731, "yaw": _quat_yaw(0.999391, -0.0348916), "dwell_s": 0},
    {"name": "11", "x": 45.9199, "y": 63.3852, "yaw": _quat_yaw(0.999962, 0.00873884), "dwell_s": 0},
]


class WaypointInput(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    x: float
    y: float
    yaw: float = 0.0
    dwell_s: int = Field(default=0, ge=0, le=600)


class RouteCreateInput(BaseModel):
    robot_vehicle_id: str = Field(default="firebot-vehicle-02", min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=500)
    route_no: int | None = Field(default=None, ge=1, le=99)
    enabled: bool = True
    closed: bool = False
    waypoints: list[WaypointInput] = Field(min_length=2, max_length=200)
    assigned_user_ids: list[str] = Field(default_factory=list)


class RouteUpdateInput(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=500)
    enabled: bool = True
    closed: bool = False
    waypoints: list[WaypointInput] = Field(min_length=2, max_length=200)
    assigned_user_ids: list[str] | None = None


class RouteGrantInput(BaseModel):
    assigned_user_ids: list[str] = Field(default_factory=list)


class ScheduleCreateInput(BaseModel):
    robot_vehicle_id: str = Field(default="firebot-vehicle-02", min_length=1, max_length=64)
    route_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=500)
    start_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    daily_count: int = Field(default=1, ge=1, le=24)
    weekdays: list[str] = Field(default_factory=lambda: list(WEEKDAY_CODES), max_length=7)
    enabled: bool = True


class ScheduleUpdateInput(BaseModel):
    route_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=500)
    start_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end_time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    daily_count: int = Field(default=1, ge=1, le=24)
    weekdays: list[str] = Field(default_factory=lambda: list(WEEKDAY_CODES), max_length=7)
    enabled: bool = True


class RouteDispatchInput(BaseModel):
    schedule_id: str | None = None
    sync_waypoints: bool = False
    source: str = Field(default="CLOUD_WEB", max_length=64)


def can_manage_patrol_routes(auth: AuthContext) -> bool:
    return bool(auth.permissions & MANAGE_PERMISSIONS)


def _assert_manage(auth: AuthContext) -> None:
    if not can_manage_patrol_routes(auth):
        raise PlatformError(
            "PERMISSION_DENIED",
            "仅管理员可维护巡检路径或下发路径权限，操作员仅可选择已授权路径执行",
            status_code=403,
        )


def _default_registry(db: Session) -> dict[str, Any]:
    now_iso = datetime.now(UTC).isoformat()
    # 默认将车端两条真实预置路径授权给当前活跃的现场操作员账号（如 user），管理员可随时调整授权列表
    default_user_ids = [
        u.id
        for u in db.scalars(
            select(User).where(User.status == "ACTIVE", User.username.in_(["user", "operator"]))
        ).all()
    ]
    r1_wps = copy.deepcopy(_R002_ROUTE_1_WAYPOINTS)
    r2_wps = copy.deepcopy(_R002_ROUTE_2_WAYPOINTS)
    return {
        "routes": [
            {
                "id": "r002-route-1",
                "code": "R002-ROUTE-01",
                "route_no": 1,
                "robot_vehicle_id": "firebot-vehicle-02",
                "name": "巡检路线 1（全园区完整巡检）",
                "description": "车端 waypoints.xml 同步：底排 1~27 → 右侧凸字形外圈（点 6/7/8）→ 顶部横排，共 11 个航点",
                "source_file": "waypoints.xml",
                "preset": True,
                "enabled": True,
                "closed": False,
                "waypoints": r1_wps,
                "total_length_m": _route_length_m(r1_wps, False),
                "assigned_user_ids": list(default_user_ids),
                "revision": 1,
                "updated_at": now_iso,
                "updated_by_name": "车端局域网同步",
            },
            {
                "id": "r002-route-2",
                "code": "R002-ROUTE-02",
                "route_no": 2,
                "robot_vehicle_id": "firebot-vehicle-02",
                "name": "巡检路线 2（固定主线精简巡检）",
                "description": "车端 waypoints2.xml 同步：底排主通道直行北上覆盖顶部横排（跳过右侧支路），共 8 个航点",
                "source_file": "waypoints2.xml",
                "preset": True,
                "enabled": True,
                "closed": False,
                "waypoints": r2_wps,
                "total_length_m": _route_length_m(r2_wps, False),
                "assigned_user_ids": list(default_user_ids),
                "revision": 1,
                "updated_at": now_iso,
                "updated_by_name": "车端局域网同步",
            },
        ],
        "schedules": [
            {
                "id": "r002-plan-1",
                "code": "PLAN-R002-01",
                "robot_vehicle_id": "firebot-vehicle-02",
                "route_id": "r002-route-1",
                "name": "全园区完整巡检计划",
                "description": "对应车端巡检路线 1（waypoints.xml，11 航点），定时全区巡查并自动返航",
                "start_time": "09:00",
                "end_time": "23:00",
                "daily_count": 2,
                "weekdays": list(WEEKDAY_CODES),
                "enabled": True,
                "last_run_at": None,
                "last_task_code": None,
                "updated_at": now_iso,
                "updated_by_name": "车端局域网同步",
            },
            {
                "id": "r002-plan-2",
                "code": "PLAN-R002-02",
                "robot_vehicle_id": "firebot-vehicle-02",
                "route_id": "r002-route-2",
                "name": "固定主线日常巡查计划",
                "description": "对应车端巡检路线 2（waypoints2.xml，8 航点），主干道高效巡检并返航",
                "start_time": "12:30",
                "end_time": "17:30",
                "daily_count": 2,
                "weekdays": list(WEEKDAY_CODES),
                "enabled": True,
                "last_run_at": None,
                "last_task_code": None,
                "updated_at": now_iso,
                "updated_by_name": "车端局域网同步",
            },
        ],
    }


def load_registry(db: Session, *, for_update: bool = False) -> dict[str, Any]:
    stmt = select(AppSetting).where(AppSetting.key == REGISTRY_SETTING_KEY)
    if for_update:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None or not isinstance(row.value_json, dict) or not row.value_json.get("routes"):
        data = _default_registry(db)
        if row is None:
            row = AppSetting(key=REGISTRY_SETTING_KEY, value_json=data)
            db.add(row)
        else:
            row.value_json = data
        db.flush()
        db.commit()
        return copy.deepcopy(data)
    return copy.deepcopy(row.value_json)


def save_registry(db: Session, data: dict[str, Any], user_id: str) -> None:
    row = db.scalar(select(AppSetting).where(AppSetting.key == REGISTRY_SETTING_KEY))
    if row is None:
        row = AppSetting(key=REGISTRY_SETTING_KEY, value_json=data, updated_by=user_id)
        db.add(row)
    else:
        row.value_json = copy.deepcopy(data)
        row.updated_by = user_id
        row.updated_at = datetime.now(UTC)
    db.flush()


def _visible_vehicle_ids(db: Session, auth: AuthContext) -> set[str]:
    visible_ids = scoped_robot_ids(db, auth)
    query = select(Robot)
    if visible_ids is not None:
        query = query.where(Robot.id.in_(visible_ids or {""}))
    return {r.vehicle_id for r in db.scalars(query).all()}


def _route_authorized_for_user(auth: AuthContext, route: dict[str, Any]) -> bool:
    if can_manage_patrol_routes(auth):
        return True
    if not route.get("enabled", True):
        return False
    return auth.user.id in (route.get("assigned_user_ids") or [])


def _resolve_semantic_revision(db: Session, robot: Robot) -> int:
    if robot.current_map_id and robot.current_map_version:
        mv = db.scalar(
            select(MapVersion).where(
                MapVersion.map_id == robot.current_map_id,
                MapVersion.version == robot.current_map_version,
            )
        )
        if mv is not None and mv.semantic_revision is not None:
            return int(mv.semantic_revision)
    return 1


def cancel_open_route_patrol_tasks(
    db: Session, robot_id: str, *, phase: str = "STOPPED_BY_OPERATOR"
) -> int:
    """将同一车辆上由云端巡检路径入口创建的未结束 PATROL 任务收口，避免遗留 QUEUED 阻塞后续操作。"""
    open_tasks = db.scalars(
        select(Task).where(
            Task.robot_id == robot_id,
            Task.type == "PATROL",
            Task.status.in_(("CREATED", "QUEUED", "ACCEPTED", "EXECUTING")),
        )
    ).all()
    now = datetime.now(UTC)
    cancelled = 0
    for t in open_tasks:
        params = t.parameters_json or {}
        if not (params.get("route_id") or params.get("source") in {"OPERATOR_WORKSTATION", "TASKS_DISPATCH_VIEW", "CLOUD_WEB"}):
            continue
        t.status = "CANCELLED"
        t.phase = phase[:64]
        t.completed_at = now
        db.add(
            TaskEvent(
                task_id=t.id,
                status="CANCELLED",
                phase=phase[:64],
                progress=float(t.progress or 0),
            )
        )
        cancelled += 1
    if cancelled:
        db.flush()
    return cancelled


def create_patrol_route_task(
    db: Session,
    *,
    robot: Robot,
    actor_id: str,
    source: str,
    route_id: str | None,
    route_code: str | None,
    route_no: int | None,
    route_name: str,
    waypoints: list[dict[str, Any]] | None,
    total_length_m: float | None = None,
    schedule_id: str | None = None,
) -> Task:
    """统一创建巡检路径任务并补齐所有 NOT NULL 快照字段（含 semantic_revision_snapshot）。"""
    cancel_open_route_patrol_tasks(db, robot.id, phase="SUPERSEDED_BY_NEW_PATROL")
    wps = waypoints if isinstance(waypoints, list) else None
    event_phase = f"已下发 {route_name}"[:64]
    task_row = Task(
        task_code=task_code("P"),
        robot_id=robot.id,
        type="PATROL",
        status="QUEUED",
        phase="COMMAND_QUEUED",
        progress=0,
        target_pose_snapshot_json={},
        map_id_snapshot=robot.current_map_id or "UNASSIGNED",
        map_version_snapshot=robot.current_map_version or "OUTDOOR_2D",
        semantic_revision_snapshot=_resolve_semantic_revision(db, robot),
        trajectory_snapshot_json=wps,
        parameters_json={
            "source": source,
            "route_id": route_id,
            "route_code": route_code,
            "route_no": route_no,
            "route_name": route_name,
            "waypoint_count": len(wps) if wps is not None else None,
            "total_length_m": total_length_m,
            "schedule_id": schedule_id,
        },
        created_by=actor_id,
        site_id_snapshot=robot.site_id,
        mapping_session_id_snapshot=robot.current_mapping_session_id,
        attribution_state="FROZEN",
    )
    db.add(task_row)
    db.flush()
    db.add(
        TaskEvent(
            task_id=task_row.id,
            status="QUEUED",
            phase=event_phase,
            progress=0,
        )
    )
    return task_row


def resolve_authorized_route(
    db: Session,
    auth: AuthContext,
    robot: Robot,
    *,
    route_id: str | None = None,
    route_no: int | None = None,
) -> dict[str, Any] | None:
    """校验并返回用户在当前车辆上被授权执行的巡检路径。"""
    data = load_registry(db)
    candidates = [
        r for r in data.get("routes", []) if r.get("robot_vehicle_id") == robot.vehicle_id
    ]
    target = None
    if route_id:
        target = next((r for r in candidates if r.get("id") == route_id), None)
    elif route_no is not None:
        target = next((r for r in candidates if int(r.get("route_no") or 0) == int(route_no)), None)
    else:
        return None
    if target is None:
        raise PlatformError("ROUTE_NOT_FOUND", "所选巡检路径不存在", status_code=404)
    if not _route_authorized_for_user(auth, target):
        raise PlatformError(
            "ROUTE_NOT_AUTHORIZED",
            "当前账号未被授权使用该巡检路径，请联系管理员下发权限",
            status_code=403,
        )
    if not target.get("enabled", True):
        raise PlatformError("ROUTE_DISABLED", "该巡检路径已被管理员停用", status_code=409)
    return target


def _decorate_route(
    route: dict[str, Any], users_by_id: dict[str, User], include_grants: bool
) -> dict[str, Any]:
    out = copy.deepcopy(route)
    wps = out.get("waypoints") or []
    out["waypoint_count"] = len(wps)
    out["total_length_m"] = _route_length_m(wps, bool(out.get("closed")))
    assigned_ids = list(out.get("assigned_user_ids") or [])
    if include_grants:
        out["assigned_users"] = [
            {
                "id": uid,
                "username": users_by_id[uid].username,
                "display_name": users_by_id[uid].display_name,
            }
            for uid in assigned_ids
            if uid in users_by_id
        ]
    else:
        out.pop("assigned_user_ids", None)
    return out


@router.get("")
def list_patrol_routes(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
    robot_id: str | None = None,
) -> dict[str, Any]:
    data = load_registry(db)
    is_admin = can_manage_patrol_routes(auth)
    visible_vids = _visible_vehicle_ids(db, auth)
    target_vid: str | None = None
    if robot_id:
        robot = find_robot(db, robot_id, auth)
        target_vid = robot.vehicle_id

    users_all = db.scalars(select(User).order_by(User.username)).all()
    users_by_id = {u.id: u for u in users_all}

    routes_out = []
    for route in data.get("routes", []):
        vid = route.get("robot_vehicle_id")
        if vid not in visible_vids:
            continue
        if target_vid and vid != target_vid:
            continue
        if not _route_authorized_for_user(auth, route):
            continue
        routes_out.append(_decorate_route(route, users_by_id, include_grants=is_admin))

    routes_out.sort(key=lambda r: (str(r.get("robot_vehicle_id")), int(r.get("route_no") or 999)))

    assignable_users: list[dict[str, Any]] = []
    if is_admin:
        for u in users_all:
            if u.status != "ACTIVE":
                continue
            if is_user_visible_to_admin(db, auth, u):
                assignable_users.append(
                    {
                        "id": u.id,
                        "username": u.username,
                        "display_name": u.display_name,
                        "email": u.email,
                    }
                )

    return {
        "can_manage": is_admin,
        "routes": routes_out,
        "assignable_users": assignable_users,
    }


@router.post("", status_code=201)
def create_patrol_route(
    payload: RouteCreateInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict[str, Any]:
    _assert_manage(auth)
    robot = find_robot(db, payload.robot_vehicle_id, auth)
    data = load_registry(db, for_update=True)
    routes = data.setdefault("routes", [])

    existing_nos = [
        int(r.get("route_no") or 0)
        for r in routes
        if r.get("robot_vehicle_id") == robot.vehicle_id
    ]
    route_no = payload.route_no or (max(existing_nos + [2]) + 1)
    if any(
        r.get("robot_vehicle_id") == robot.vehicle_id and int(r.get("route_no") or 0) == route_no
        for r in routes
    ):
        raise PlatformError("ROUTE_NO_CONFLICT", f"路线编号 {route_no} 已存在", status_code=409)

    valid_user_ids = _validate_assigned_users(db, auth, payload.assigned_user_ids)
    wps = [w.model_dump() for w in payload.waypoints]
    now_iso = datetime.now(UTC).isoformat()
    route = {
        "id": f"route-{uuid4().hex[:8]}",
        "code": f"{robot.vehicle_id.upper()}-ROUTE-{route_no:02d}",
        "route_no": route_no,
        "robot_vehicle_id": robot.vehicle_id,
        "name": payload.name.strip(),
        "description": payload.description.strip(),
        "source_file": f"waypoints{route_no}.xml" if route_no > 1 else "waypoints.xml",
        "preset": False,
        "enabled": payload.enabled,
        "closed": payload.closed,
        "waypoints": wps,
        "total_length_m": _route_length_m(wps, payload.closed),
        "assigned_user_ids": valid_user_ids,
        "revision": 1,
        "updated_at": now_iso,
        "updated_by_name": auth.user.display_name,
    }
    routes.append(route)
    save_registry(db, data, auth.user.id)
    write_audit(
        db,
        action="PATROL_ROUTE_CREATE",
        resource_type="PATROL_ROUTE",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=route["id"],
        after={"name": route["name"], "route_no": route_no, "waypoint_count": len(wps), "assigned_user_ids": valid_user_ids},
        **request_meta(request),
    )
    db.commit()
    users_by_id = {u.id: u for u in db.scalars(select(User)).all()}
    return _decorate_route(route, users_by_id, include_grants=True)


@router.put("/{route_id}")
def update_patrol_route(
    route_id: str,
    payload: RouteUpdateInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict[str, Any]:
    _assert_manage(auth)
    data = load_registry(db, for_update=True)
    route = next((r for r in data.get("routes", []) if r.get("id") == route_id), None)
    if route is None:
        raise PlatformError("ROUTE_NOT_FOUND", "巡检路径不存在", status_code=404)
    robot = find_robot(db, route["robot_vehicle_id"], auth)
    before = {"name": route.get("name"), "waypoint_count": len(route.get("waypoints") or []), "enabled": route.get("enabled")}

    wps = [w.model_dump() for w in payload.waypoints]
    route["name"] = payload.name.strip()
    route["description"] = payload.description.strip()
    route["enabled"] = payload.enabled
    route["closed"] = payload.closed
    route["waypoints"] = wps
    route["total_length_m"] = _route_length_m(wps, payload.closed)
    if payload.assigned_user_ids is not None:
        route["assigned_user_ids"] = _validate_assigned_users(db, auth, payload.assigned_user_ids)
    route["revision"] = int(route.get("revision") or 1) + 1
    route["updated_at"] = datetime.now(UTC).isoformat()
    route["updated_by_name"] = auth.user.display_name

    save_registry(db, data, auth.user.id)
    write_audit(
        db,
        action="PATROL_ROUTE_UPDATE",
        resource_type="PATROL_ROUTE",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=route_id,
        before=before,
        after={"name": route["name"], "waypoint_count": len(wps), "enabled": route["enabled"], "revision": route["revision"]},
        **request_meta(request),
    )
    db.commit()
    users_by_id = {u.id: u for u in db.scalars(select(User)).all()}
    return _decorate_route(route, users_by_id, include_grants=True)


@router.put("/{route_id}/permissions")
def grant_patrol_route_permissions(
    route_id: str,
    payload: RouteGrantInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict[str, Any]:
    _assert_manage(auth)
    data = load_registry(db, for_update=True)
    route = next((r for r in data.get("routes", []) if r.get("id") == route_id), None)
    if route is None:
        raise PlatformError("ROUTE_NOT_FOUND", "巡检路径不存在", status_code=404)
    robot = find_robot(db, route["robot_vehicle_id"], auth)
    before_ids = list(route.get("assigned_user_ids") or [])
    valid_ids = _validate_assigned_users(db, auth, payload.assigned_user_ids)
    route["assigned_user_ids"] = valid_ids
    route["updated_at"] = datetime.now(UTC).isoformat()
    route["updated_by_name"] = auth.user.display_name

    save_registry(db, data, auth.user.id)
    write_audit(
        db,
        action="PATROL_ROUTE_GRANT",
        resource_type="PATROL_ROUTE",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=route_id,
        before={"assigned_user_ids": before_ids},
        after={"assigned_user_ids": valid_ids, "route_name": route.get("name")},
        **request_meta(request),
    )
    db.commit()
    users_by_id = {u.id: u for u in db.scalars(select(User)).all()}
    return _decorate_route(route, users_by_id, include_grants=True)


@router.delete("/{route_id}")
def delete_patrol_route(
    route_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict[str, Any]:
    _assert_manage(auth)
    data = load_registry(db, for_update=True)
    routes = data.get("routes", [])
    route = next((r for r in routes if r.get("id") == route_id), None)
    if route is None:
        raise PlatformError("ROUTE_NOT_FOUND", "巡检路径不存在", status_code=404)
    if route.get("preset"):
        raise PlatformError("PRESET_ROUTE_PROTECTED", "车端预置基础巡检路线（路线 1、2）不允许删除，仅可编辑或停用", status_code=409)
    robot = find_robot(db, route["robot_vehicle_id"], auth)
    data["routes"] = [r for r in routes if r.get("id") != route_id]
    data["schedules"] = [s for s in data.get("schedules", []) if s.get("route_id") != route_id]
    save_registry(db, data, auth.user.id)
    write_audit(
        db,
        action="PATROL_ROUTE_DELETE",
        resource_type="PATROL_ROUTE",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=route_id,
        before={"name": route.get("name"), "route_no": route.get("route_no")},
        **request_meta(request),
    )
    db.commit()
    return {"deleted": True, "route_id": route_id}


def _validate_assigned_users(db: Session, auth: AuthContext, user_ids: list[str]) -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for uid in user_ids:
        uid_s = str(uid).strip()
        if not uid_s or uid_s in seen:
            continue
        user = db.get(User, uid_s)
        if not user or not is_user_visible_to_admin(db, auth, user):
            raise PlatformError("USER_NOT_FOUND", f"授权目标用户不存在或不在管理范围内: {uid_s}", status_code=404)
        seen.add(uid_s)
        clean.append(uid_s)
    return clean


@router.get("/schedules")
def list_patrol_schedules(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
    robot_id: str | None = None,
) -> dict[str, Any]:
    data = load_registry(db)
    is_admin = can_manage_patrol_routes(auth)
    visible_vids = _visible_vehicle_ids(db, auth)
    target_vid: str | None = None
    if robot_id:
        target_vid = find_robot(db, robot_id, auth).vehicle_id

    routes_by_id = {r["id"]: r for r in data.get("routes", [])}
    out = []
    for sch in data.get("schedules", []):
        vid = sch.get("robot_vehicle_id")
        if vid not in visible_vids:
            continue
        if target_vid and vid != target_vid:
            continue
        route = routes_by_id.get(sch.get("route_id"))
        if not route or not _route_authorized_for_user(auth, route):
            continue
        item = copy.deepcopy(sch)
        item["route_no"] = route.get("route_no")
        item["route_code"] = route.get("code")
        item["route_name"] = route.get("name")
        item["waypoint_count"] = len(route.get("waypoints") or [])
        item["total_length_m"] = _route_length_m(route.get("waypoints") or [], bool(route.get("closed")))
        item["route_enabled"] = bool(route.get("enabled", True))
        out.append(item)
    return {"can_manage": is_admin, "schedules": out}


@router.post("/schedules", status_code=201)
def create_patrol_schedule(
    payload: ScheduleCreateInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict[str, Any]:
    _assert_manage(auth)
    robot = find_robot(db, payload.robot_vehicle_id, auth)
    data = load_registry(db, for_update=True)
    route = next(
        (
            r
            for r in data.get("routes", [])
            if r.get("id") == payload.route_id and r.get("robot_vehicle_id") == robot.vehicle_id
        ),
        None,
    )
    if not route:
        raise PlatformError("ROUTE_NOT_FOUND", "所选巡检路径不存在或不属于该车辆", status_code=404)
    now_iso = datetime.now(UTC).isoformat()
    sch = {
        "id": f"plan-{uuid4().hex[:8]}",
        "code": f"PLAN-{datetime.now(UTC):%m%d}-{uuid4().hex[:4].upper()}",
        "robot_vehicle_id": robot.vehicle_id,
        "route_id": route["id"],
        "name": payload.name.strip(),
        "description": payload.description.strip(),
        "start_time": payload.start_time,
        "end_time": payload.end_time,
        "daily_count": payload.daily_count,
        "weekdays": [d for d in payload.weekdays if d in WEEKDAY_CODES] or list(WEEKDAY_CODES),
        "enabled": payload.enabled,
        "last_run_at": None,
        "last_task_code": None,
        "updated_at": now_iso,
        "updated_by_name": auth.user.display_name,
    }
    data.setdefault("schedules", []).append(sch)
    save_registry(db, data, auth.user.id)
    write_audit(
        db,
        action="PATROL_SCHEDULE_CREATE",
        resource_type="PATROL_SCHEDULE",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=sch["id"],
        after={"name": sch["name"], "route_id": route["id"], "route_name": route["name"]},
        **request_meta(request),
    )
    db.commit()
    return {**sch, "route_no": route.get("route_no"), "route_name": route.get("name"), "waypoint_count": len(route.get("waypoints") or [])}


@router.put("/schedules/{schedule_id}")
def update_patrol_schedule(
    schedule_id: str,
    payload: ScheduleUpdateInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict[str, Any]:
    _assert_manage(auth)
    data = load_registry(db, for_update=True)
    sch = next((s for s in data.get("schedules", []) if s.get("id") == schedule_id), None)
    if not sch:
        raise PlatformError("SCHEDULE_NOT_FOUND", "巡检计划不存在", status_code=404)
    robot = find_robot(db, sch["robot_vehicle_id"], auth)
    route = next(
        (
            r
            for r in data.get("routes", [])
            if r.get("id") == payload.route_id and r.get("robot_vehicle_id") == robot.vehicle_id
        ),
        None,
    )
    if not route:
        raise PlatformError("ROUTE_NOT_FOUND", "所选巡检路径不存在或不属于该车辆", status_code=404)
    sch["route_id"] = route["id"]
    sch["name"] = payload.name.strip()
    sch["description"] = payload.description.strip()
    sch["start_time"] = payload.start_time
    sch["end_time"] = payload.end_time
    sch["daily_count"] = payload.daily_count
    sch["weekdays"] = [d for d in payload.weekdays if d in WEEKDAY_CODES] or list(WEEKDAY_CODES)
    sch["enabled"] = payload.enabled
    sch["updated_at"] = datetime.now(UTC).isoformat()
    sch["updated_by_name"] = auth.user.display_name
    save_registry(db, data, auth.user.id)
    write_audit(
        db,
        action="PATROL_SCHEDULE_UPDATE",
        resource_type="PATROL_SCHEDULE",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=schedule_id,
        after={"name": sch["name"], "route_id": route["id"], "enabled": sch["enabled"]},
        **request_meta(request),
    )
    db.commit()
    return {**sch, "route_no": route.get("route_no"), "route_name": route.get("name"), "waypoint_count": len(route.get("waypoints") or [])}


@router.delete("/schedules/{schedule_id}")
def delete_patrol_schedule(
    schedule_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict[str, Any]:
    _assert_manage(auth)
    data = load_registry(db, for_update=True)
    schedules = data.get("schedules", [])
    sch = next((s for s in schedules if s.get("id") == schedule_id), None)
    if not sch:
        raise PlatformError("SCHEDULE_NOT_FOUND", "巡检计划不存在", status_code=404)
    robot = find_robot(db, sch["robot_vehicle_id"], auth)
    data["schedules"] = [s for s in schedules if s.get("id") != schedule_id]
    save_registry(db, data, auth.user.id)
    write_audit(
        db,
        action="PATROL_SCHEDULE_DELETE",
        resource_type="PATROL_SCHEDULE",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=schedule_id,
        before={"name": sch.get("name")},
        **request_meta(request),
    )
    db.commit()
    return {"deleted": True, "schedule_id": schedule_id}


@router.post("/{route_id}/dispatch", status_code=202)
def dispatch_patrol_route(
    route_id: str,
    payload: RouteDispatchInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.task")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict[str, Any]:
    """按指定已授权巡检路径下发实车巡逻指令，并在 tasks 表生成可追溯 PATROL 任务记录。"""
    data = load_registry(db, for_update=True)
    route = next((r for r in data.get("routes", []) if r.get("id") == route_id), None)
    if not route:
        raise PlatformError("ROUTE_NOT_FOUND", "巡检路径不存在", status_code=404)
    robot = find_robot(db, route["robot_vehicle_id"], auth)
    if not robot_visible(db, auth, robot):
        raise PlatformError("RESOURCE_NOT_FOUND", "机器人不存在", status_code=404)
    if not _route_authorized_for_user(auth, route):
        raise PlatformError(
            "ROUTE_NOT_AUTHORIZED",
            "当前账号未被授权使用该巡检路径，请联系管理员下发权限",
            status_code=403,
        )
    if not route.get("enabled", True):
        raise PlatformError("ROUTE_DISABLED", "该巡检路径已被停用", status_code=409)

    endpoint = f"/patrol-routes/{route_id}/dispatch"
    body = payload.model_dump()
    cached = lookup(db, actor_id=auth.user.id, endpoint=endpoint, key=idempotency_key, payload=body)
    if cached:
        return cached.response_json

    assert_robot_can_execute(db, robot, "patrol_start")

    wps = route.get("waypoints") or []
    task_row = create_patrol_route_task(
        db,
        robot=robot,
        actor_id=auth.user.id,
        source=payload.source,
        route_id=route["id"],
        route_code=route.get("code"),
        route_no=route.get("route_no"),
        route_name=str(route.get("name") or f"巡检路线 {route.get('route_no') or 1}"),
        waypoints=wps,
        total_length_m=route.get("total_length_m"),
        schedule_id=payload.schedule_id,
    )

    cmd_params: dict[str, Any] = {
        "route_id": route["id"],
        "route_no": int(route.get("route_no") or 1),
        "route_name": route.get("name"),
        "sync_waypoints": bool(
            payload.sync_waypoints
            or int(route.get("route_no") or 1) >= 3
            or not route.get("preset")
            or int(route.get("revision") or 1) > 1
        ),
        "waypoints": wps,
    }
    command = create_durable_command(
        db,
        robot=robot,
        operator_id=auth.user.id,
        cmd="patrol_start",
        task_id=task_row.id,
        params=cmd_params,
        ttl_ms=30_000,
        priority=60,
    )

    # 同步更新关联计划的最近触发时间与任务编号
    now_iso = datetime.now(UTC).isoformat()
    for sch in data.get("schedules", []):
        if (payload.schedule_id and sch.get("id") == payload.schedule_id) or (
            not payload.schedule_id and sch.get("route_id") == route_id
        ):
            sch["last_run_at"] = now_iso
            sch["last_task_code"] = task_row.task_code
    save_registry(db, data, auth.user.id)

    response = {
        "task": serialize_model(task_row),
        "command_id": command.command_id,
        "route_id": route["id"],
        "route_no": route.get("route_no"),
        "route_name": route.get("name"),
    }
    store(db, actor_id=auth.user.id, endpoint=endpoint, key=idempotency_key, payload=body, response=response, status_code=202)
    write_audit(
        db,
        action="PATROL_ROUTE_DISPATCH",
        resource_type="TASK",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=task_row.id,
        after={"task_code": task_row.task_code, "route_id": route["id"], "route_name": route["name"], "command_id": command.command_id},
        **request_meta(request),
    )
    db.commit()
    append_event("task.created", serialize_model(task_row))
    append_event("command.updated", serialize_model(command))
    return response

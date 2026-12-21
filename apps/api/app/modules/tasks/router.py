from __future__ import annotations

import json
import math
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.audit import write_audit
from app.core.dependencies import (
    AuthContext,
    DbSession,
    request_meta,
    require_permission,
)
from app.core.errors import PlatformError
from app.core.events import append_event, get_redis
from app.core.idempotency import lookup, store
from app.core.scope import alarm_visible, scoped_robot_ids, task_scope_clause, task_visible
from app.core.serialization import serialize_model
from app.core.vehicle_mode import assert_legacy_task_allowed
from app.db.models import (
    Command,
    ExtinguishPoint,
    FireEvent,
    MapVersion,
    ParkingSlot,
    PatrolPlan,
    Robot,
    Task,
    TaskEvent,
    Trajectory,
)
from app.modules.commands.service import create_durable_command, task_code
from app.modules.robots.router import find_robot
from app.modules.tasks.patrol import (
    assert_plan_executable,
    build_patrol_task,
    build_resumed_patrol_task,
)
from app.modules.tasks.return_dock import build_return_task

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])


class TaskInput(BaseModel):
    robot_id: str
    target_parking_slot_id: str
    trajectory_id: str | None = None
    fire_event_id: str | None = None
    parameters: dict = Field(default_factory=dict)


class PatrolPlanTaskInput(BaseModel):
    robot_id: str
    patrol_plan_id: str
    parameters: dict = Field(default_factory=dict)
    resume_task_id: str | None = None


class ReturnDockTaskInput(BaseModel):
    robot_id: str
    parameters: dict = Field(default_factory=dict)


EXTINGUISH_MODES = {
    "DEPLOY_BLANKET": "展开灭火帐",
    "SPRAY_AGENT": "喷射灭火剂",
    "DEPLOY_THEN_SPRAY": "先展开灭火帐，再喷射灭火剂",
}

REMOTE_WAITING_POSE = {"x": 1.2, "y": 1.2}
WAITING_TOLERANCE_M = 0.8


def _robot_at_waiting(db, robot: Robot) -> bool:
    raw = get_redis().get(f"robot:{robot.vehicle_id}:latest")
    latest = json.loads(raw) if raw else {}
    if "x" not in latest or "y" not in latest:
        return False
    return (
        math.hypot(
            float(latest["x"]) - REMOTE_WAITING_POSE["x"],
            float(latest["y"]) - REMOTE_WAITING_POSE["y"],
        )
        <= WAITING_TOLERANCE_M
    )


def target_snapshot(
    db, robot: Robot, payload: TaskInput, task_type: str
) -> tuple[ParkingSlot, MapVersion, dict, list | None]:
    slot = db.get(ParkingSlot, payload.target_parking_slot_id)
    if not slot:
        raise HTTPException(404, "目标车位不存在")
    version = db.get(MapVersion, slot.map_version_id)
    if not version or version.status != "PUBLISHED":
        raise HTTPException(409, "目标必须属于 Published 地图版本")
    if robot.current_map_id != version.map_id or robot.current_map_version != version.version:
        raise PlatformError(
            "MAP_VERSION_MISMATCH",
            "机器人地图版本与任务目标不一致",
            details={
                "robot_map_version": robot.current_map_version,
                "target_map_version": version.version,
            },
        )
    pose = slot.center_pose_json
    if task_type == "EXTINGUISH":
        point = db.scalar(select(ExtinguishPoint).where(ExtinguishPoint.parking_slot_id == slot.id))
        if not point:
            raise HTTPException(409, "目标车位缺少灭火操作点")
        pose = point.pose_json
    trajectory = db.get(Trajectory, payload.trajectory_id) if payload.trajectory_id else None
    if trajectory and trajectory.map_version_id != version.id:
        raise HTTPException(409, "轨迹与目标地图版本不一致")
    return slot, version, pose, trajectory.path_json if trajectory else None


RESERVED_TASK_PARAM_KEYS = frozenset(
    {
        "task_id",
        "task_code",
        "target_pose",
        "map_id",
        "map_version",
        "semantic_revision",
        "trajectory",
        "robot_id",
        "site_id",
        "fire_event_id",
        "mapping_session_id",
    }
)


def create_task(
    *,
    task_type: str,
    permission: str,
    payload: TaskInput,
    key: str,
    request: Request,
    db,
    auth: AuthContext,
) -> dict:
    # R002 B2: Authorize robot visibility FIRST, BEFORE any idempotency replay!
    robot = find_robot(db, payload.robot_id, auth)
    endpoint = f"/tasks/{task_type.lower()}"
    body = payload.model_dump()
    cached = lookup(db, actor_id=auth.user.id, endpoint=endpoint, key=key, payload=body)
    if cached:
        return cached.response_json
    assert_legacy_task_allowed(robot)  # WEB-R4 P0-01
    if task_type == "EXTINGUISH":
        mode = payload.parameters.get("extinguish_mode")
        if mode not in EXTINGUISH_MODES:
            raise PlatformError(
                "EXTINGUISH_MODE_REQUIRED",
                "灭火任务必须明确选择处理方式",
                details={"allowed": list(EXTINGUISH_MODES)},
            )
    if payload.fire_event_id:
        fire = db.get(FireEvent, payload.fire_event_id)
        if not fire or not alarm_visible(db, auth, fire):
            raise HTTPException(404, "火情不存在")
        if fire.robot_id and fire.robot_id != robot.id:
            raise PlatformError(
                "FIRE_EVENT_ROBOT_MISMATCH",
                "火情不属于当前目标车辆，禁止跨车接替",
                status_code=409,
            )
    slot, version, pose, trajectory = target_snapshot(db, robot, payload, task_type)
    safe_client_params = {
        k: v for k, v in (payload.parameters or {}).items() if k not in RESERVED_TASK_PARAM_KEYS
    }
    row = Task(
        task_code=task_code(),
        robot_id=robot.id,
        fire_event_id=payload.fire_event_id,
        type=task_type,
        status="CREATED",
        phase="CREATED",
        progress=0,
        target_parking_slot_id=slot.id,
        target_pose_snapshot_json=pose,
        map_id_snapshot=version.map_id,
        map_version_snapshot=version.version,
        semantic_revision_snapshot=version.semantic_revision,
        trajectory_snapshot_json=trajectory,
        parameters_json=safe_client_params,
        created_by=auth.user.id,
        site_id_snapshot=robot.site_id,
        mapping_session_id_snapshot=robot.current_mapping_session_id,
        attribution_state="FROZEN",
    )
    db.add(row)
    db.flush()
    db.add(TaskEvent(task_id=row.id, status="CREATED", phase="CREATED", progress=0))
    command = create_durable_command(
        db,
        robot=robot,
        operator_id=auth.user.id,
        cmd=task_type.lower(),
        task_id=row.id,
        params={
            **safe_client_params,
            "task_id": row.id,
            "task_code": row.task_code,
            "target_pose": pose,
            "map_id": version.map_id,
            "map_version": version.version,
            "semantic_revision": version.semantic_revision,
            "trajectory": trajectory,
        },
        priority=70 if task_type == "EXTINGUISH" else 50,
    )
    row.status = "QUEUED"
    row.phase = "COMMAND_QUEUED"
    if payload.fire_event_id:
        fire = db.get(FireEvent, payload.fire_event_id)
        if not fire:
            raise HTTPException(404, "火情不存在")
        fire.assigned_task_id = row.id
        fire.state = "DISPATCHED"
    response = serialize_model(row)
    response["command_id"] = command.command_id
    store(db, actor_id=auth.user.id, endpoint=endpoint, key=key, payload=body, response=response)
    write_audit(
        db,
        action=f"TASK_{task_type}_CREATE",
        resource_type="TASK",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=row.id,
        after=response,
        **request_meta(request),
    )
    db.commit()
    append_event("task.created", response)
    return response


def task_view(db, row: Task, robots: dict[str, Robot] | None = None) -> dict:
    data = serialize_model(row)
    robot = (robots or {}).get(row.robot_id) or db.get(Robot, row.robot_id)
    data["robot_vehicle_id"] = robot.vehicle_id if robot else None
    params = row.parameters_json or {}
    data["source"] = params.get("source")
    data["patrol_plan_id"] = params.get("patrol_plan_id")
    data["route_id"] = params.get("route_id")
    data["route_no"] = params.get("route_no")
    data["route_name"] = params.get("route_name")
    data["waypoint_count"] = params.get("waypoint_count")
    data["total_length_m"] = params.get("total_length_m")
    return data


@router.get("")
def list_tasks(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
    limit: int = 300,
    robot_id: str | None = None,
    status: str | None = None,
    type: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[dict]:
    query = select(Task).order_by(Task.created_at.desc()).limit(min(limit, 1000))
    clause = task_scope_clause(db, auth)
    if clause is not None:
        query = query.where(clause)
    if robot_id:
        query = query.where(Task.robot_id == find_robot(db, robot_id, auth).id)
    if status:
        query = query.where(Task.status == status)
    if type:
        query = query.where(Task.type == type)
    if start:
        query = query.where(Task.created_at >= start)
    if end:
        query = query.where(Task.created_at <= end)
    rows = db.scalars(query).all()
    robots = {r.id: r for r in db.scalars(select(Robot)).all()}
    return [task_view(db, x, robots) for x in rows]


def scene_mission_trace(row: Task, events: list[dict]) -> dict:
    """WEB-R4 traceability of one V2.1 scene mission (task basics -> map/scene identity -> target
    / frozen route -> execution events -> terminal evidence or review -> operator actions)."""
    p = row.parameters_json or {}
    req = p.get("request") or {}
    snap = req.get("route_snapshot") or {}
    return {
        "mission_id": p.get("mission_id"),
        "mission_kind": req.get("mission_kind"),
        "operator_id": req.get("operator_id"),
        "executor": p.get("executor"),
        "scene_id": req.get("scene_id"),
        "scene_version": req.get("scene_version"),
        "scene_digest": req.get("scene_digest"),
        "nav_map": {
            "map_code": req.get("nav_map_code"),
            "map_checksum": req.get("nav_map_checksum"),
        },
        "target": req.get("target"),
        "route": {
            "route_id": snap.get("route_id"),
            "closed": snap.get("closed"),
            "corridor_refs": snap.get("corridor_refs"),
            "waypoints": [
                {k: w.get(k) for k in ("index", "point_id", "arrival", "closing")}
                for w in snap.get("waypoints") or []
            ],
        }
        if snap
        else None,
        "boot_id": (p.get("v21") or {}).get("boot_id"),
        "vehicle_state": (p.get("v21") or {}).get("state"),
        "confirm_code": p.get("confirm_code"),
        "terminal_evidence": p.get("terminal_evidence"),
        "review": p.get("review"),
        "cancel_requested_at": p.get("cancel_requested_at"),
        "cancel_requested_by": p.get("cancel_requested_by"),
        "cancel_confirmed_at": p.get("cancel_confirmed_at"),
        "rejected_feedback": p.get("rejected") or {},
        "event_count": len(events),
    }


@router.get("/{task_id}")
def task_detail(
    task_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    row = db.get(Task, task_id)
    if not row or not task_visible(db, auth, row):
        raise HTTPException(404, "任务不存在")
    result = task_view(db, row)
    result["events"] = [
        serialize_model(x)
        for x in db.scalars(
            select(TaskEvent).where(TaskEvent.task_id == row.id).order_by(TaskEvent.created_at)
        ).all()
    ]
    result["commands"] = [
        {
            "command_id": c.command_id,
            "cmd": c.cmd,
            "lifecycle_status": c.lifecycle_status,
            "issued_at": c.issued_at.isoformat() if c.issued_at else None,
            "ack_status": c.ack_status,
            "ack_reason": c.ack_reason,
        }
        for c in db.scalars(
            select(Command).where(Command.task_id == row.id).order_by(Command.issued_at)
        ).all()
    ]
    if row.type == "SIM_V21_MISSION":
        result["scene_mission"] = scene_mission_trace(row, result["events"])
    # WEB-FIRST G5：真实反馈进度（无反馈不伪造百分比）+ 异常分类 + 状态语义（只读投影）
    from app.modules.tasks.progress import exception_view, progress_view

    event_rows = db.scalars(
        select(TaskEvent).where(TaskEvent.task_id == row.id).order_by(TaskEvent.created_at)
    ).all()
    result["progress_view"] = progress_view(row, list(event_rows))
    result["exception_view"] = exception_view(row, result["commands"])
    snap = ((row.parameters_json or {}).get("request") or {}).get("route_snapshot") or {}
    result["route_snapshot"] = (
        {
            "route_id": snap.get("route_id"),
            "closed": snap.get("closed"),
            "waypoints": [
                {k: w.get(k) for k in ("index", "point_id", "arrival")}
                for w in snap.get("waypoints") or []
            ],
        }
        if snap
        else None
    )
    plan_id = (row.parameters_json or {}).get("patrol_plan_id")
    plan = db.get(PatrolPlan, plan_id) if plan_id else None
    result["plan"] = (
        {"id": plan.id, "code": plan.code, "name": plan.name, "execution_mode": plan.execution_mode}
        if plan
        else None
    )
    return result


@router.post("/patrol", status_code=201)
def patrol(
    payload: TaskInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    endpoint = "/tasks/patrol"
    body = payload.model_dump()
    cached = lookup(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=body,
    )
    if cached:
        return cached.response_json
    robot = find_robot(db, payload.robot_id, auth)
    assert_legacy_task_allowed(robot)  # WEB-R4 P0-01
    plan = db.scalar(
        select(PatrolPlan)
        .where(PatrolPlan.robot_id == robot.id, PatrolPlan.enabled.is_(True))
        .order_by(PatrolPlan.code)
    )
    if not plan:
        raise PlatformError("PATROL_PLAN_INVALID", "当前机器人没有启用的巡检计划")
    task, command_id = build_patrol_task(
        db,
        plan=plan,
        robot=robot,
        actor_id=auth.user.id,
        source=str(payload.parameters.get("source", "EXTERNAL_API")),
    )
    response = {**serialize_model(task), "command_id": command_id}
    store(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=body,
        response=response,
    )
    write_audit(
        db,
        action="TASK_PATROL_CREATE",
        resource_type="TASK",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=task.id,
        after=response,
        **request_meta(request),
    )
    db.commit()
    append_event("task.created", response)
    return response


@router.post("/patrol-plan", status_code=201)
def patrol_plan_task(
    payload: PatrolPlanTaskInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    endpoint = "/tasks/patrol-plan"
    body = payload.model_dump()
    cached = lookup(db, actor_id=auth.user.id, endpoint=endpoint, key=idempotency_key, payload=body)
    if cached:
        return cached.response_json
    robot = find_robot(db, payload.robot_id, auth)
    assert_legacy_task_allowed(robot)  # WEB-R4 P0-01
    plan = db.get(PatrolPlan, payload.patrol_plan_id)
    if not plan or plan.robot_id != robot.id:
        raise PlatformError("PATROL_PLAN_INVALID", "巡检计划不存在或不属于当前机器人")
    # WEB-R1-MIN：PREVIEW_ONLY 先于位置 / 恢复检查拒绝，错误原因直指“仅预演”。
    assert_plan_executable(plan)

    # Server-side hard guards: never allow a fresh full patrol from an
    # arbitrary pose, and never allow it while a patrol is resumable.
    resume_available = db.scalar(
        select(Task)
        .where(
            Task.robot_id == robot.id,
            Task.type == "PATROL",
            Task.status == "CANCELLED",
        )
        .order_by(Task.created_at.desc())
    )
    resume_available = (
        resume_available
        if resume_available
        and (resume_available.parameters_json or {}).get("resume_state") == "AVAILABLE"
        else None
    )
    if payload.resume_task_id:
        previous = db.get(Task, payload.resume_task_id)
        if (
            not previous
            or previous.robot_id != robot.id
            or previous.type != "PATROL"
            or previous.status != "CANCELLED"
        ):
            raise PlatformError("PATROL_RESUME_INVALID", "上次巡检状态无法安全恢复，请先返回等待区")
        task, command_id = build_resumed_patrol_task(
            db,
            plan=plan,
            robot=robot,
            actor_id=auth.user.id,
            source=str(payload.parameters.get("source", "OPERATIONS_HMI")),
            previous_task=previous,
        )
    else:
        if resume_available:
            raise PlatformError(
                "PATROL_RESUME_REQUIRED", "存在未完成巡检，请选择继续巡检或返回等待区"
            )
        if not _robot_at_waiting(db, robot):
            raise PlatformError(
                "PATROL_START_REQUIRES_WAITING_AREA", "机器人当前不在等待区，请先返回等待区"
            )
        task, command_id = build_patrol_task(
            db,
            plan=plan,
            robot=robot,
            actor_id=auth.user.id,
            source=str(payload.parameters.get("source", "OPERATIONS_HMI")),
        )
    response = {**serialize_model(task), "command_id": command_id}
    store(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=body,
        response=response,
    )
    write_audit(
        db,
        action="TASK_PATROL_CREATE",
        resource_type="TASK",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=task.id,
        after=response,
        **request_meta(request),
    )
    db.commit()
    append_event("task.created", response)
    return response


@router.post("/return-dock", status_code=201)
def return_dock(
    payload: ReturnDockTaskInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    endpoint = "/tasks/return-dock"
    body = payload.model_dump()
    cached = lookup(db, actor_id=auth.user.id, endpoint=endpoint, key=idempotency_key, payload=body)
    if cached:
        return cached.response_json
    robot = find_robot(db, payload.robot_id, auth)
    assert_legacy_task_allowed(robot)  # WEB-R4 P0-01
    # Resume context is cleared by a successful return: find the latest
    # cancelled patrol so we can reverse its route cursor back home.
    previous = db.scalar(
        select(Task)
        .where(
            Task.robot_id == robot.id,
            Task.type == "PATROL",
            Task.status == "CANCELLED",
        )
        .order_by(Task.created_at.desc())
    )
    task, command_id = build_return_task(
        db,
        robot=robot,
        actor_id=auth.user.id,
        source=str(payload.parameters.get("source", "OPERATIONS_HMI")),
        previous_task=previous,
    )
    response = {**serialize_model(task), "command_id": command_id}
    store(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=body,
        response=response,
    )
    write_audit(
        db,
        action="RETURN_DOCK",
        resource_type="TASK",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=task.id,
        after=response,
        **request_meta(request),
    )
    db.commit()
    append_event("task.created", response)
    return response


@router.post("/extinguish", status_code=201)
def extinguish(
    payload: TaskInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("extinguish.create")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    return create_task(
        task_type="EXTINGUISH",
        permission="extinguish.create",
        payload=payload,
        key=idempotency_key,
        request=request,
        db=db,
        auth=auth,
    )


@router.post("/{task_id}/cancel", status_code=202)
def cancel_task(
    task_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.task")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    endpoint = f"/tasks/{task_id}/cancel"
    body = {"task_id": task_id}
    cached = lookup(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=body,
    )
    if cached:
        return cached.response_json
    row = db.get(Task, task_id)
    if not row or not task_visible(db, auth, row):
        raise HTTPException(404, "任务不存在")
    if row.status in {"SUCCEEDED", "FAILED", "CANCELLED"}:
        raise HTTPException(409, "任务已处于终态")
    if row.type == "SIM_V21_MISSION":
        # WEB-R4: a scene mission is cancelled only as a REQUEST the executor confirms
        # (POST /scenes/sim-missions/{id}/cancel); never a canonical cancel_task downlink
        raise PlatformError(
            "USE_SCENE_MISSION_CANCEL",
            "场景任务请在综合控制台或场景任务接口取消（取消为请求，需执行器确认）",
            status_code=409,
        )
    robot = db.get(Robot, row.robot_id)
    if not robot:
        raise HTTPException(409, "任务所属机器人不存在")
    command = create_durable_command(
        db,
        robot=robot,
        operator_id=auth.user.id,
        cmd="cancel_task",
        task_id=row.id,
        params={"task_id": row.id},
        priority=80,
    )
    row.phase = "CANCEL_QUEUED"
    db.add(TaskEvent(task_id=row.id, status=row.status, phase=row.phase, progress=row.progress))
    db.flush()
    result = serialize_model(row)
    result["command_id"] = command.command_id
    store(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=body,
        response=result,
        status_code=202,
    )
    write_audit(
        db,
        action="TASK_CANCEL",
        resource_type="TASK",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=row.id,
        after={"command_id": command.command_id},
        **request_meta(request),
    )
    db.commit()
    append_event("task.updated", serialize_model(row))
    return result

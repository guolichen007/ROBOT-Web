from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.core.audit import write_audit
from app.core.config import get_settings
from app.core.dependencies import (
    AuthContext,
    CurrentAuth,
    DbSession,
    request_meta,
    require_permission,
)
from app.core.errors import PlatformError
from app.core.events import append_event, get_redis, queue_redis_delete
from app.core.idempotency import lookup, store
from app.core.scope import scoped_robot_ids
from app.core.serialization import serialize_model
from app.core.vehicle_mode import assert_legacy_task_allowed
from app.db.models import Command, Robot, RobotMotionProfile, Task
from app.modules.commands.service import (
    assert_robot_can_execute,
    build_command_payload,
    clear_all_robot_runtime_state,
    create_durable_command,
    create_safety_command,
    enqueue_safety_command,
)
from app.modules.patrol_routes.router import (
    cancel_open_route_patrol_tasks,
    create_patrol_route_task,
    resolve_authorized_route,
)
from app.modules.robots.router import active_lease, end_lease, find_robot

router = APIRouter(prefix="/api/v1", tags=["commands"])

MANUAL_PUBLISH_LUA = """
local lease_raw = redis.call('GET', KEYS[1])
if not lease_raw then
    return {'LEASE_MISSING', -1}
end
local lease = cjson.decode(lease_raw)
if lease['lease_id'] ~= ARGV[1] or lease['control_session_id'] ~= ARGV[2] or lease['user_id'] ~= ARGV[3] then
    return {'LEASE_MISMATCH', -1}
end
local seq = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])
local last_raw = redis.call('GET', KEYS[2])
local last_seq = -1
if last_raw then
    last_seq = tonumber(last_raw)
end
if seq <= last_seq then
    return {'OUT_OF_ORDER', last_seq}
end
redis.call('SETEX', KEYS[2], ttl, tostring(seq))
redis.call('EXPIRE', KEYS[1], ttl)
redis.call('PUBLISH', ARGV[6], ARGV[7])
return {'OK', seq}
"""


def atomic_manual_publish(
    redis,
    *,
    robot_id: str,
    lease_id: str,
    control_session_id: str,
    user_id: str,
    seq: int,
    ttl_seconds: int,
    channel: str,
    payload_json: str,
) -> tuple[str, int]:
    """C08/C09: Single atomic Redis Lua check+seq-update+renew+publish.
    Never resurrects a revoked lease and prevents concurrent out-of-order seq regression."""
    res = redis.eval(
        MANUAL_PUBLISH_LUA,
        2,
        f"manual:lease:{robot_id}",
        f"manual:lastseq:{lease_id}",
        lease_id,
        control_session_id,
        user_id,
        str(seq),
        str(ttl_seconds),
        channel,
        payload_json,
    )
    status_str = res[0].decode() if isinstance(res[0], bytes) else str(res[0])
    return status_str, int(res[1])


class ManualCommand(BaseModel):
    lease_id: str
    control_session_id: str
    seq: int = Field(ge=0)
    linear: float = Field(ge=-0.4, le=0.4)
    lateral: float = Field(default=0.0, ge=-0.4, le=0.4)
    angular: float = Field(ge=-1.0, le=1.0)


class CommandRequest(BaseModel):
    params: dict = Field(default_factory=dict)


CANONICAL_ACTION_PERMS: dict[str, str] = {
    "start_vehicle": "robot.control.task",
    "shutdown_vehicle": "robot.control.stop",
    "patrol_start": "patrol.create",
    "patrol_resume": "patrol.create",
    "navigate_slot": "robot.control.task",
    "spot_return": "robot.control.task",
    "return_home": "patrol.create",
    "fire_shield_open": "robot.control.device",
    "fire_shield_close": "robot.control.device",
    "fire_shield_stop": "robot.control.device",
    "fire_shield_resume": "robot.control.device",
    "clear_all_tasks": "robot.control.stop",
    "voice_speak": "robot.control.task",
    "voice_stop": "robot.control.task",
    "chassis_mode": "robot.control.manual",
    "mechanism_regs": "robot.control.device",
}


class VehicleActionRequest(BaseModel):
    action: str = Field(min_length=2, max_length=64)
    params: dict = Field(default_factory=dict)


@router.post("/robots/{robot_id}/commands/manual")
def manual(
    robot_id: str,
    payload: ManualCommand,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.manual")),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    assert_robot_can_execute(db, robot, "manual_control")
    profile = db.get(RobotMotionProfile, robot.id)
    if (
        not profile
        or profile.max_manual_forward_mps is None
        or profile.max_manual_angular_radps is None
        or not profile.manual_watchdog_verified
    ):
        raise PlatformError(
            "MANUAL_MOTION_PROFILE_NOT_VERIFIED",
            "真实运动参数与 500ms watchdog 尚未验证",
        )
    max_reverse = profile.max_manual_reverse_mps if profile.reverse_allowed else 0.0
    max_lateral = min(0.4, float(profile.max_manual_forward_mps))
    clamped_linear = min(
        profile.max_manual_forward_mps,
        max(-float(max_reverse or 0.0), payload.linear),
    )
    clamped_lateral = max(-max_lateral, min(max_lateral, payload.lateral))
    clamped_angular = max(
        -profile.max_manual_angular_radps,
        min(profile.max_manual_angular_radps, payload.angular),
    )
    redis = get_redis()
    lease = active_lease(redis, robot)
    if not lease or lease["lease_id"] != payload.lease_id or lease["user_id"] != auth.user.id:
        raise PlatformError("MANUAL_LEASE_INVALID", "manual lease 无效或已过期")
    if lease["control_session_id"] != payload.control_session_id:
        raise PlatformError("MANUAL_LEASE_INVALID", "manual control session 不匹配")
    command = build_command_payload(
        robot=robot,
        operator_id=auth.user.id,
        cmd="manual_control",
        params={"linear_x": clamped_linear, "linear_y": clamped_lateral, "angular_z": clamped_angular},
        ttl_ms=1500,
        priority=80,
        lease_id=payload.lease_id,
        control_session_id=payload.control_session_id,
        seq=payload.seq,
    )
    lua_status, lua_seq = atomic_manual_publish(
        redis,
        robot_id=robot.id,
        lease_id=payload.lease_id,
        control_session_id=payload.control_session_id,
        user_id=auth.user.id,
        seq=payload.seq,
        ttl_seconds=get_settings().manual_lease_ttl_seconds,
        channel="firebot:manual_commands",
        payload_json=json.dumps(command, ensure_ascii=False),
    )
    if lua_status in ("LEASE_MISSING", "LEASE_MISMATCH"):
        raise PlatformError("MANUAL_LEASE_INVALID", "manual lease 无效或已撤销")
    if lua_status == "OUT_OF_ORDER":
        return {"accepted": False, "reason": "DUPLICATE_OR_OUT_OF_ORDER", "last_seq": lua_seq}
    return {
        "accepted": True,
        "expires_at": command["expires_at"],
        "seq": payload.seq,
        "applied": {"linear": clamped_linear, "lateral": clamped_lateral, "angular": clamped_angular},
        "clamped": (
            clamped_linear != payload.linear
            or clamped_lateral != payload.lateral
            or clamped_angular != payload.angular
        ),
    }


def safety_command(
    *,
    robot: Robot,
    cmd: str,
    auth: AuthContext,
    db,
    request: Request,
    ttl_ms: int,
    priority: int,
    idempotency_key: str,
    endpoint: str,
) -> dict:
    assert_robot_can_execute(db, robot, cmd)
    request_body: dict = {}
    cached = lookup(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=request_body,
    )
    if cached:
        return cached.response_json
    row, command_payload = create_safety_command(
        db,
        robot=robot,
        operator_id=auth.user.id,
        cmd=cmd,
        ttl_ms=ttl_ms,
        priority=priority,
    )
    should_enqueue = robot.online_state not in {"STALE", "OFFLINE"}
    clear_summary: dict | None = None
    if cmd in {"stop_motion", "emergency_stop", "clear_all_tasks"}:
        clear_summary = clear_all_robot_runtime_state(
            db,
            robot,
            reason="EMERGENCY_STOP" if cmd == "emergency_stop" else "CLEAR_ALL_TASKS",
            phase="ESTOP_CANCELLED" if cmd == "emergency_stop" else "CLEARED_BY_OPERATOR",
        )
    if cmd == "emergency_stop":
        lease = active_lease(get_redis(), robot)
        if lease:
            queue_redis_delete(db, f"manual:lease:{robot.id}")
            end_lease(db, robot, lease, "EMERGENCY_STOP", "FORCE_RELEASED")
    write_audit(
        db,
        action=cmd.upper(),
        resource_type="COMMAND",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=row.command_id,
        after={"lifecycle_status": row.lifecycle_status, **(clear_summary or {})},
        **request_meta(request),
    )
    db.flush()
    response = serialize_model(row)
    idempotency = store(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=request_body,
        response=response,
        status_code=202,
    )
    db.commit()
    if should_enqueue:
        try:
            enqueue_safety_command(command_payload)
        except Exception:
            row.lifecycle_status = "PUBLISHED_UNCONFIRMED"
            row.ack_reason = "SAFETY_QUEUE_UNAVAILABLE"
            idempotency.response_json = serialize_model(row)
            db.add(row)
            db.commit()
    response = serialize_model(row)
    append_event("command.updated", response)
    return response


@router.post("/robots/{robot_id}/commands/stop-motion", status_code=202)
def stop_motion(
    robot_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.stop")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    return safety_command(
        robot=robot,
        cmd="stop_motion",
        auth=auth,
        db=db,
        request=request,
        ttl_ms=3000,
        priority=99,
        idempotency_key=idempotency_key,
        endpoint=f"/robots/{robot.id}/commands/stop-motion",
    )


@router.post("/robots/{robot_id}/commands/clear-all-tasks", status_code=202)
def clear_all_tasks(
    robot_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.stop")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    return safety_command(
        robot=robot,
        cmd="stop_motion",
        auth=auth,
        db=db,
        request=request,
        ttl_ms=5000,
        priority=99,
        idempotency_key=idempotency_key,
        endpoint=f"/robots/{robot.id}/commands/clear-all-tasks",
    )


@router.post("/robots/{robot_id}/commands/emergency-stop", status_code=202)
def emergency_stop(
    robot_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.estop")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    return safety_command(
        robot=robot,
        cmd="emergency_stop",
        auth=auth,
        db=db,
        request=request,
        ttl_ms=5000,
        priority=100,
        idempotency_key=idempotency_key,
        endpoint=f"/robots/{robot.id}/commands/emergency-stop",
    )


@router.post("/robots/{robot_id}/commands/reset-estop", status_code=202)
def reset_estop(
    robot_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.reset_estop")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    if robot.online_state in {"STALE", "OFFLINE"}:
        raise PlatformError(f"ROBOT_{robot.online_state}", "离线或陈旧机器人不能复位软件急停")
    return safety_command(
        robot=robot,
        cmd="reset_estop",
        auth=auth,
        db=db,
        request=request,
        ttl_ms=5000,
        priority=90,
        idempotency_key=idempotency_key,
        endpoint=f"/robots/{robot.id}/commands/reset-estop",
    )


@router.post("/robots/{robot_id}/commands/return-dock", status_code=202)
def return_dock(
    robot_id: str,
    payload: CommandRequest,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.task")),
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    assert_legacy_task_allowed(robot)  # WEB-R4 P0-01
    endpoint = f"/robots/{robot.id}/commands/return-dock"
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
    command = create_durable_command(
        db,
        robot=robot,
        operator_id=auth.user.id,
        cmd="return_dock",
        params=payload.params,
        priority=60,
    )
    db.flush()
    response = serialize_model(command)
    store(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=body,
        response=response,
        status_code=202,
    )
    write_audit(
        db,
        action="RETURN_DOCK",
        resource_type="COMMAND",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=command.command_id,
        **request_meta(request),
    )
    db.commit()
    return response


@router.post("/robots/{robot_id}/commands/action", status_code=202)
def vehicle_action_command(
    robot_id: str,
    payload: VehicleActionRequest,
    request: Request,
    db: DbSession,
    auth: CurrentAuth,
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> dict:
    """Canonical MQTT 下行控制命令统一入口（经 RBAC、能力声明、Idempotency、Outbox 与 final_publish_gate）。"""
    required_perm = CANONICAL_ACTION_PERMS.get(payload.action)
    if not required_perm:
        raise PlatformError("ACTION_NOT_SUPPORTED", f"不支持的控制动作: {payload.action}")
    if required_perm not in auth.permissions:
        raise PlatformError("PERMISSION_DENIED", f"缺少控制权限: {required_perm}", status_code=403)
    robot = find_robot(db, robot_id, auth)
    assert_robot_can_execute(db, robot, payload.action)
    endpoint = f"/robots/{robot.id}/commands/action/{payload.action}"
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
    cmd_params = dict(payload.params or {})
    linked_task_row: Task | None = None
    if payload.action == "patrol_start":
        resolved_route = resolve_authorized_route(
            db,
            auth,
            robot,
            route_id=str(cmd_params.get("route_id") or "").strip() or None,
            route_no=int(cmd_params["route_no"]) if cmd_params.get("route_no") is not None else None,
        )
        if resolved_route is not None:
            wps = resolved_route.get("waypoints") or []
            cmd_params["route_id"] = resolved_route["id"]
            cmd_params["route_no"] = int(resolved_route.get("route_no") or 1)
            cmd_params["route_name"] = resolved_route.get("name")
            cmd_params["sync_waypoints"] = bool(
                cmd_params.get("sync_waypoints")
                or int(resolved_route.get("route_no") or 1) >= 3
                or not resolved_route.get("preset")
                or int(resolved_route.get("revision") or 1) > 1
            )
            cmd_params["waypoints"] = wps
        linked_task_row = create_patrol_route_task(
            db,
            robot=robot,
            actor_id=auth.user.id,
            source="OPERATOR_WORKSTATION",
            route_id=cmd_params.get("route_id"),
            route_code=resolved_route.get("code") if resolved_route else None,
            route_no=cmd_params.get("route_no"),
            route_name=str(cmd_params.get("route_name") or "默认巡检路线"),
            waypoints=cmd_params.get("waypoints") if isinstance(cmd_params.get("waypoints"), list) else None,
            total_length_m=resolved_route.get("total_length_m") if resolved_route else None,
        )

    command = create_durable_command(
        db,
        robot=robot,
        operator_id=auth.user.id,
        cmd=payload.action,
        params=cmd_params,
        task_id=linked_task_row.id if linked_task_row else None,
        ttl_ms=30_000,
        priority=75 if payload.action in {"shutdown_vehicle", "fire_shield_stop"} else 60,
    )
    db.flush()
    response = serialize_model(command)
    if linked_task_row is not None:
        response["task_id"] = linked_task_row.id
        response["task_code"] = linked_task_row.task_code
    store(
        db,
        actor_id=auth.user.id,
        endpoint=endpoint,
        key=idempotency_key,
        payload=body,
        response=response,
        status_code=202,
    )
    write_audit(
        db,
        action=f"CMD_{payload.action.upper()}",
        resource_type="COMMAND",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=command.command_id,
        after={"action": payload.action, "params": {k: v for k, v in cmd_params.items() if k != "waypoints"}},
        **request_meta(request),
    )
    db.commit()
    if linked_task_row is not None:
        append_event("task.created", serialize_model(linked_task_row))
    append_event("command.updated", response)
    return response


@router.get("/commands")
def list_commands(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("task.read")),
    limit: int = 200,
) -> list[dict]:
    query = select(Command).order_by(Command.issued_at.desc()).limit(min(limit, 1000))
    visible = scoped_robot_ids(db, auth)
    if visible is not None:
        query = query.where(Command.robot_id.in_(visible or {""}))
    rows = db.scalars(query).all()
    return [serialize_model(row) for row in rows]


@router.get("/commands/{command_id}")
def get_command(command_id: str, db: DbSession, auth: CurrentAuth) -> dict:
    row = db.scalar(
        select(Command).where(or_(Command.command_id == command_id, Command.id == command_id))
    )
    if not row:
        raise PlatformError("RESOURCE_NOT_FOUND", "命令不存在", status_code=404)
    return serialize_model(row)

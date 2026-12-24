from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel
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
from app.core.events import append_event, current_watermark, get_redis, queue_redis_delete
from app.core.scope import robot_visible, scoped_robot_ids
from app.core.serialization import serialize_model
from app.db.models import (
    ManualControlSession,
    Robot,
    RobotCapability,
    RobotConnectionLog,
    Task,
    TelemetrySample,
    User,
)
from app.modules.commands.service import assert_robot_can_execute

router = APIRouter(prefix="/api/v1/robots", tags=["robots"])


def find_robot(db, robot_id: str, auth: AuthContext | None = None) -> Robot:
    """按 id 或 vehicle_id 查找车辆。

    WEB-R1-MIN：传入 ``auth`` 时同时校验站点访问范围；越权与不存在一致返回 404。
    仅车端 device-token 端点（不代表 Web 用户）调用时不传 auth。
    """
    robot = db.scalar(select(Robot).where(or_(Robot.id == robot_id, Robot.vehicle_id == robot_id)))
    if not robot:
        raise HTTPException(404, "机器人不存在")
    if auth is not None and not robot_visible(db, auth, robot):
        raise HTTPException(404, "机器人不存在")
    return robot


@router.get("")
def list_robots(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> list[dict]:
    query = select(Robot).order_by(Robot.vehicle_id)
    visible = scoped_robot_ids(db, auth)
    if visible is not None:
        query = query.where(Robot.id.in_(visible or {""}))
    return [serialize_model(row) for row in db.scalars(query).all()]


@router.get("/fleet-summary")
def fleet_summary(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
    q: str | None = None,
    site_id: str | None = None,
    online_state: str | None = None,
    only_fault: bool = False,
) -> dict:
    """面向 50+ 辆灭火车的后台车队与底盘硬件状态聚合视图（单次 SQL + 单次 Redis MGET，O(1) 往返）。"""
    from sqlalchemy import func
    from app.db.models import FireEvent, Site

    query = select(Robot).order_by(Robot.vehicle_id)
    visible = scoped_robot_ids(db, auth)
    if visible is not None:
        query = query.where(Robot.id.in_(visible or {""}))
    robots = db.scalars(query).all()

    site_ids = {r.site_id for r in robots if r.site_id}
    sites_map = (
        {s.id: s for s in db.scalars(select(Site).where(Site.id.in_(site_ids))).all()}
        if site_ids
        else {}
    )
    robot_ids = [r.id for r in robots]

    active_tasks: dict[str, Task] = {}
    if robot_ids:
        for t in db.scalars(
            select(Task)
            .where(
                Task.robot_id.in_(robot_ids),
                Task.status.in_({"CREATED", "QUEUED", "ACCEPTED", "EXECUTING", "NEEDS_REVIEW"}),
            )
            .order_by(Task.created_at.desc())
        ).all():
            active_tasks.setdefault(t.robot_id, t)

    active_alarms: dict[str, int] = {}
    if robot_ids:
        for rid, cnt in db.execute(
            select(FireEvent.robot_id, func.count(FireEvent.id))
            .where(
                FireEvent.robot_id.in_(robot_ids),
                FireEvent.state.in_({"NEW", "ACKNOWLEDGED", "CONFIRMED"}),
            )
            .group_by(FireEvent.robot_id)
        ).all():
            if rid:
                active_alarms[str(rid)] = int(cnt)

    # 批量从 Redis MGET 拉取实时遥测与底盘硬件状态（50-500 车单次往返）
    latest_map: dict[str, dict] = {}
    chassis_map: dict[str, dict] = {}
    if robots:
        try:
            rclient = get_redis()
            latest_keys = [f"robot:{r.vehicle_id}:latest" for r in robots]
            chassis_keys = [f"robot:{r.vehicle_id}:chassis" for r in robots]
            raw_vals = rclient.mget(latest_keys + chassis_keys)
            n = len(robots)
            for idx, r in enumerate(robots):
                lv = raw_vals[idx]
                cv = raw_vals[n + idx]
                if lv:
                    try:
                        parsed = json.loads(lv)
                        if isinstance(parsed, dict):
                            latest_map[r.vehicle_id] = parsed
                    except ValueError:
                        pass
                if cv:
                    try:
                        parsed = json.loads(cv)
                        if isinstance(parsed, dict):
                            chassis_map[r.vehicle_id] = parsed
                    except ValueError:
                        pass
        except Exception:
            pass

    now = datetime.now(UTC)
    summary = {
        "total": len(robots),
        "online": 0,
        "working": 0,
        "idle": 0,
        "stale": 0,
        "offline": 0,
        "alarm_active": 0,
        "fault_active": 0,
        "low_battery": 0,
    }
    items: list[dict] = []
    q_norm = (q or "").strip().lower()

    for r in robots:
        latest = latest_map.get(r.vehicle_id, {})
        chassis = chassis_map.get(r.vehicle_id) or latest.get("chassis") or {}
        bat_info = chassis.get("battery") or latest.get("battery_info") or {}
        smog_info = chassis.get("smog") or latest.get("smog_status") or {}
        thermal_info = chassis.get("thermal") or latest.get("thermal") or {}
        host_info = chassis.get("host") or {}

        wheel_faults = chassis.get("wheel_faults") or {}
        active_wheel_faults = {k: v for k, v in wheel_faults.items() if v not in (0, None, "0", "0x0000")}
        alarm_count = active_alarms.get(r.id, 0)
        task_row = active_tasks.get(r.id)
        battery_pct = bat_info.get("percentage", r.battery)
        smog_alarm = bool(smog_info.get("alarm", False))
        has_fault = bool(active_wheel_faults or smog_alarm or r.estop_active)

        state = str(r.online_state or "OFFLINE").upper()
        if state == "ONLINE":
            summary["online"] += 1
            if task_row:
                summary["working"] += 1
            else:
                summary["idle"] += 1
        elif state == "STALE":
            summary["stale"] += 1
        else:
            summary["offline"] += 1
        if alarm_count > 0:
            summary["alarm_active"] += 1
        if has_fault:
            summary["fault_active"] += 1
        if battery_pct is not None and float(battery_pct) < 20.0:
            summary["low_battery"] += 1

        last_ts = r.last_seen_at
        heartbeat_age_s = round(max(0.0, (now - last_ts).total_seconds()), 1) if last_ts else None
        site = sites_map.get(r.site_id)

        row_item = {
            "id": r.id,
            "vehicle_id": r.vehicle_id,
            "name": r.name,
            "model": r.model,
            "enabled": r.enabled,
            "site_id": r.site_id,
            "site_code": site.code if site else "",
            "site_name": site.name if site else "未分配场地",
            "online_state": state,
            "localization_status": latest.get("localization_status"),
            "estop_active": r.estop_active,
            "heartbeat_age_s": heartbeat_age_s,
            "last_seen_at": last_ts.isoformat() if last_ts else None,
            "chassis_mode": chassis.get("chassis_mode") or r.current_mode or "UNKNOWN",
            "avoidance_mode": chassis.get("avoidance_mode"),
            "battery_pct": battery_pct,
            "battery_voltage": bat_info.get("voltage"),
            "battery_current": bat_info.get("current"),
            "battery_temp": bat_info.get("temperature"),
            "battery_charge_state": bat_info.get("charge_state"),
            "thermal_max_temp": thermal_info.get("max_temp", latest.get("top_ir_max")),
            "smog_pct": smog_info.get("percentage", latest.get("smoke")),
            "smog_raw": smog_info.get("raw_value"),
            "smog_alarm": smog_alarm,
            "wheel_faults": wheel_faults,
            "active_wheel_fault_count": len(active_wheel_faults),
            "wheel_speeds": chassis.get("wheel_speeds") or {},
            "limit_io_mask": chassis.get("limit_io_mask"),
            "host_cpu_load": host_info.get("load_1m"),
            "host_mem_used_pct": host_info.get("mem_used_pct"),
            "host_disk_free_pct": host_info.get("disk_free_pct"),
            "active_task": (
                {
                    "id": task_row.id,
                    "task_code": task_row.task_code,
                    "type": task_row.type,
                    "status": task_row.status,
                    "progress": task_row.progress,
                }
                if task_row
                else None
            ),
            "active_alarm_count": alarm_count,
            "has_fault": has_fault,
        }

        if q_norm and q_norm not in r.vehicle_id.lower() and q_norm not in (r.name or "").lower() and q_norm not in row_item["site_name"].lower():
            continue
        if site_id and r.site_id != site_id:
            continue
        if online_state and state != online_state.upper():
            continue
        if only_fault and not (has_fault or alarm_count > 0 or (battery_pct is not None and float(battery_pct) < 20.0)):
            continue
        items.append(row_item)

    sites_out = [
        {"id": s.id, "code": s.code, "name": s.name}
        for s in sorted(sites_map.values(), key=lambda x: x.code)
    ]
    return {"summary": summary, "sites": sites_out, "vehicles": items}


@router.get("/{robot_id}")
def robot_detail(
    robot_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    return serialize_model(find_robot(db, robot_id, auth))


def build_robot_assignment(db, robot) -> dict:
    """服务器权威的 Fleet assignment（复用 Robot/Site/Map/MapVersion，不重复存）。"""
    from app.db.models import (
        Map,
        MapVersion,
        RobotFleetAssignment,
        Site,
        StopOperation,
    )

    assignment = db.get(RobotFleetAssignment, robot.id)
    site = db.get(Site, robot.site_id) if robot.site_id else None
    map_row = db.get(Map, robot.current_map_id) if robot.current_map_id else None
    version = (
        db.get(MapVersion, map_row.active_version_id)
        if map_row and map_row.active_version_id
        else None
    )

    # STOP 现场验证证据：最近一次 STATIONARY_CONFIRMED（frames>=5）且 boot_id 匹配当前。
    stop_verified = db.scalar(
        select(StopOperation)
        .where(
            StopOperation.robot_id == robot.id,
            StopOperation.motion_stop_state == "STATIONARY_CONFIRMED",
            StopOperation.stationary_frames >= 5,
        )
        .order_by(StopOperation.terminal_at.desc().nullslast())
    )
    stop_field_verified = bool(
        stop_verified
        and stop_verified.boot_id_snapshot
        and stop_verified.boot_id_snapshot == robot.boot_id
    )
    stop_id = stop_verified.id if stop_verified else None
    stop_at = (
        stop_verified.terminal_at.isoformat()
        if stop_verified and stop_verified.terminal_at
        else None
    )

    return {
        "device_id": robot.vehicle_id,
        "profile_id": assignment.profile_id if assignment else "firebot_ros1_standard_v1",
        "site_code": site.code if site else "",
        "map_code": map_row.code if map_row else "",
        "map_version": version.version if version else "",
        "map_checksum": version.checksum if version else "",
        "location_enabled": assignment.location_enabled if assignment else False,
        "supported_commands": assignment.supported_commands_json if assignment else [],
        "assignment_revision": assignment.revision if assignment else 0,
        "stop_field_verified": stop_field_verified,
        "stop_operation_id": stop_id if stop_field_verified else None,
        "stop_verified_at": stop_at if stop_field_verified else None,
    }


@router.get("/{robot_id}/assignment")
def robot_assignment(
    robot_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    return build_robot_assignment(db, find_robot(db, robot_id, auth))


@router.get("/{robot_id}/assignment/device")
def robot_assignment_device(
    robot_id: str,
    db: DbSession,
    device_token: str = Header(default="", alias="X-Device-Token"),
) -> dict:
    """车端设备认证读取 assignment（firebotctl profile-sync 使用，不要求 Web 用户 JWT）。"""
    robot = find_robot(db, robot_id)
    if not _verify_device_token(db, robot, device_token):
        raise HTTPException(401, "device token 无效")
    return build_robot_assignment(db, robot)


def _bump_assignment(db, robot):
    """get-or-create RobotFleetAssignment 并 revision+1。"""
    from app.db.models import RobotFleetAssignment

    assignment = db.get(RobotFleetAssignment, robot.id)
    if not assignment:
        assignment = RobotFleetAssignment(robot_id=robot.id)
        db.add(assignment)
    assignment.revision = assignment.revision + 1
    assignment.updated_at = datetime.now(UTC)
    db.flush()
    return assignment


def _verify_device_token(db, robot, token: str) -> bool:
    import hashlib
    import secrets as _secrets

    from app.db.models import RobotFleetAssignment

    if not token:
        return False
    assignment = db.get(RobotFleetAssignment, robot.id)
    if not assignment or not assignment.device_token_hash:
        return False
    return _secrets.compare_digest(
        assignment.device_token_hash, hashlib.sha256(token.encode("utf-8")).hexdigest()
    )


def _stop_field_verified(db, robot) -> bool:
    from app.db.models import StopOperation

    row = db.scalar(
        select(StopOperation)
        .where(
            StopOperation.robot_id == robot.id,
            StopOperation.motion_stop_state == "STATIONARY_CONFIRMED",
            StopOperation.stationary_frames >= 5,
        )
        .order_by(StopOperation.terminal_at.desc().nullslast())
    )
    return bool(row and row.boot_id_snapshot and row.boot_id_snapshot == robot.boot_id)


class LocationEnabledRequest(BaseModel):
    enabled: bool


@router.put("/{robot_id}/assignment/location")
def set_location_enabled(
    robot_id: str,
    req: LocationEnabledRequest,
    db: DbSession,
    device_token: str = Header(default="", alias="X-Device-Token"),
) -> dict:
    robot = find_robot(db, robot_id)
    if not _verify_device_token(db, robot, device_token):
        raise HTTPException(401, "device token 无效")
    assignment = _bump_assignment(db, robot)
    assignment.location_enabled = req.enabled
    return {
        "assignment_revision": assignment.revision,
        "location_enabled": assignment.location_enabled,
    }


class CapabilityRequest(BaseModel):
    commands: list[str]


@router.put("/{robot_id}/assignment/capability")
def set_capability(
    robot_id: str,
    req: CapabilityRequest,
    db: DbSession,
    device_token: str = Header(default="", alias="X-Device-Token"),
) -> dict:
    robot = find_robot(db, robot_id)
    if not _verify_device_token(db, robot, device_token):
        raise HTTPException(401, "device token 无效")
    if "patrol" in req.commands and not _stop_field_verified(db, robot):
        raise PlatformError("STOP_FIELD_VERIFIED_REQUIRED", "patrol 需要 STOP 现场验证证据")
    assignment = _bump_assignment(db, robot)
    assignment.supported_commands_json = req.commands
    return {
        "assignment_revision": assignment.revision,
        "supported_commands": assignment.supported_commands_json,
    }


class EnabledRequest(BaseModel):
    enabled: bool


def assert_robot_can_disable(db, robot, redis) -> None:
    """Safety gates for disabling platform operations. Never auto-cancels tasks,
    never stops motion, never resets e-stop — it only refuses an unsafe disable."""
    active = db.scalar(
        select(Task).where(
            Task.robot_id == robot.id,
            Task.status.in_({"CREATED", "QUEUED", "ACCEPTED", "EXECUTING", "NEEDS_REVIEW"}),
        )
    )
    if active:
        raise PlatformError(
            "ROBOT_DISABLE_ACTIVE_TASK",
            "当前车辆存在活动任务，请先执行停止任务，再停用平台操作",
            status_code=409,
        )
    if robot.estop_active:
        raise PlatformError(
            "ROBOT_DISABLE_ESTOP_ACTIVE",
            "软件急停尚未清除，不能停用平台操作",
            status_code=409,
        )
    if robot.online_state == "ONLINE" and robot.current_mode not in {"IDLE", "STANDBY"}:
        raise PlatformError(
            "ROBOT_DISABLE_NOT_IDLE",
            "车辆当前不在待命状态，不能停用平台操作",
            status_code=409,
        )
    if active_lease(redis, robot):
        raise PlatformError(
            "ROBOT_DISABLE_MANUAL_LEASE",
            "存在有效手动控制租约，请先释放再停用平台操作",
            status_code=409,
        )


@router.put("/{robot_id}/enabled")
def set_platform_enabled(
    robot_id: str,
    payload: EnabledRequest,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("settings.manage")),
) -> dict:
    """Enable/disable platform operations for a robot.

    This is a platform control gate, never a vehicle control command. Disabling
    stops the platform from creating new control operations for the vehicle; it
    does not stop a moving vehicle, does not cancel tasks, and does not delete
    history. Telemetry/MQTT uplink and history remain intact.
    """
    robot = find_robot(db, robot_id, auth)
    before_enabled = robot.enabled
    if payload.enabled:
        robot.enabled = True
        action = "ROBOT_PLATFORM_ENABLED"
    else:
        assert_robot_can_disable(db, robot, get_redis())
        robot.enabled = False
        action = "ROBOT_PLATFORM_DISABLED"
    write_audit(
        db,
        action=action,
        resource_type="ROBOT",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=robot.id,
        before={"enabled": before_enabled},
        after={"enabled": robot.enabled},
        **request_meta(request),
    )
    result = serialize_model(robot)
    db.commit()
    append_event("robot.updated", result)
    return result


@router.get("/{robot_id}/latest")
def robot_latest(
    robot_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    raw = get_redis().get(f"robot:{robot.vehicle_id}:latest")
    latest = (
        json.loads(raw)
        if raw
        else {
            "vehicle_id": robot.vehicle_id,
            "online_state": robot.online_state,
            "battery": robot.battery,
            "mode": robot.current_mode,
            "estop_active": robot.estop_active,
            "map_version": robot.current_map_version,
        }
    )
    latest["snapshot_watermark"] = current_watermark()
    return latest


@router.get("/{robot_id}/trajectory")
def robot_trajectory(
    robot_id: str,
    db: DbSession,
    limit: int = 600,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> list[dict]:
    robot = find_robot(db, robot_id, auth)
    rows = db.scalars(
        select(TelemetrySample)
        .where(TelemetrySample.robot_id == robot.id)
        .order_by(TelemetrySample.server_received_at.desc())
        .limit(min(limit, 5000))
    ).all()
    return [serialize_model(row) for row in reversed(rows)]


@router.get("/{robot_id}/connection-history")
def connection_history(
    robot_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> list[dict]:
    robot = find_robot(db, robot_id, auth)
    rows = db.scalars(
        select(RobotConnectionLog)
        .where(RobotConnectionLog.robot_id == robot.id)
        .order_by(RobotConnectionLog.server_received_at.desc())
        .limit(200)
    ).all()
    return [serialize_model(row) for row in rows]


@router.get("/{robot_id}/capabilities")
def capabilities(
    robot_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    row = db.get(RobotCapability, robot.id)
    if not row:
        return {"robot_id": robot.id, "protocol_version": None, "supported_commands_json": []}
    return serialize_model(row)


class LeaseRequest(BaseModel):
    control_session_id: str | None = None


def active_lease(redis, robot: Robot) -> dict | None:
    raw = redis.get(f"manual:lease:{robot.id}")
    return json.loads(raw) if raw else None


@router.post("/{robot_id}/manual-lease", status_code=201)
def acquire_lease(
    robot_id: str,
    payload: LeaseRequest,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.manual")),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    assert_robot_can_execute(db, robot, "manual_control")
    redis = get_redis()
    lease_id = str(uuid4())
    control_session_id = payload.control_session_id or str(uuid4())
    ttl = get_settings().manual_lease_ttl_seconds
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
    value = json.dumps(
        {
            "lease_id": lease_id,
            "control_session_id": control_session_id,
            "robot_id": robot.id,
            "vehicle_id": robot.vehicle_id,
            "user_id": auth.user.id,
            "expires_at": expires_at.isoformat(),
        }
    )
    if not redis.set(f"manual:lease:{robot.id}", value, ex=ttl, nx=True):
        held = active_lease(redis, robot) or {}
        if held.get("user_id") == auth.user.id:
            # 同一操作员重进/刷新页面后无缝接管旧租约，避免自己阻塞自己
            end_lease(db, robot, held, "SAME_USER_REACQUIRE", "RELEASED")
            redis.set(f"manual:lease:{robot.id}", value, ex=ttl)
        else:
            holder = db.get(User, held.get("user_id")) if held.get("user_id") else None
            raise PlatformError(
                "MANUAL_LEASE_CONFLICT",
                "机器人已被其他会话控制",
                details={
                    "holder": holder.display_name if holder else "未知用户",
                    "expires_at": held.get("expires_at"),
                },
            )
    session = ManualControlSession(
        lease_id=lease_id,
        robot_id=robot.id,
        user_id=auth.user.id,
        acquired_at=datetime.now(UTC),
        expires_at=expires_at,
    )
    db.add(session)
    write_audit(
        db,
        action="MANUAL_LEASE_ACQUIRE",
        resource_type="MANUAL_SESSION",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=lease_id,
        after={"control_session_id": control_session_id, "expires_at": expires_at.isoformat()},
        **request_meta(request),
    )
    try:
        db.commit()
    except Exception:
        redis.delete(f"manual:lease:{robot.id}")
        raise
    return {
        "lease_id": lease_id,
        "control_session_id": control_session_id,
        "expires_at": expires_at.isoformat(),
        "ttl_seconds": ttl,
    }


def end_lease(db, robot: Robot, lease: dict, reason: str, state: str = "RELEASED") -> None:
    session = db.scalar(
        select(ManualControlSession).where(ManualControlSession.lease_id == lease["lease_id"])
    )
    if session and session.state == "HELD":
        session.state = state
        session.ended_at = datetime.now(UTC)
        session.end_reason = reason
        session.last_seq = int(get_redis().get(f"manual:lastseq:{lease['lease_id']}") or 0)


@router.delete("/{robot_id}/manual-lease", status_code=204)
def release_lease(
    robot_id: str,
    request: Request,
    db: DbSession,
    auth: CurrentAuth,
) -> Response:
    robot = find_robot(db, robot_id, auth)
    redis = get_redis()
    lease = active_lease(redis, robot)
    if not lease:
        return Response(status_code=204)
    if lease["user_id"] != auth.user.id:
        raise PlatformError("PERMISSION_DENIED", "只有租约持有人可以释放", status_code=403)
    queue_redis_delete(db, f"manual:lease:{robot.id}")
    end_lease(db, robot, lease, "USER_RELEASE")
    write_audit(
        db,
        action="MANUAL_LEASE_RELEASE",
        resource_type="MANUAL_SESSION",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=lease["lease_id"],
        **request_meta(request),
    )
    db.commit()
    return Response(status_code=204)


@router.post("/{robot_id}/manual-lease/force-release")
def force_release_lease(
    robot_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.force_release")),
) -> dict:
    robot = find_robot(db, robot_id, auth)
    redis = get_redis()
    lease = active_lease(redis, robot)
    if not lease:
        return {"released": False, "reason": "NO_ACTIVE_LEASE"}
    queue_redis_delete(db, f"manual:lease:{robot.id}")
    end_lease(db, robot, lease, "ADMIN_FORCE_RELEASE", "FORCE_RELEASED")
    write_audit(
        db,
        action="MANUAL_LEASE_FORCE_RELEASE",
        resource_type="MANUAL_SESSION",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=lease["lease_id"],
        **request_meta(request),
    )
    db.commit()
    return {"released": True, "lease_id": lease["lease_id"]}

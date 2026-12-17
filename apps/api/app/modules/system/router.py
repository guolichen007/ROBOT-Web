from __future__ import annotations

import json
import socket
import threading
import time
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select, text
from starlette.responses import JSONResponse, Response

from app.core.audit import write_audit
from app.core.cloud_link import get_cloud_link_state, set_cloud_link_state
from app.core.config import get_settings
from app.core.dependencies import AuthContext, CurrentAuth, DbSession, request_meta, require_permission
from app.core.events import append_event, current_watermark, get_redis
from app.core.metrics import (
    mqtt_duplicate_total,
    mqtt_ingress_rate,
    mqtt_invalid_total,
    mqtt_out_of_order_total,
    robot_online_total,
)
from app.core.scope import (
    alarm_scope_clause,
    operating_site,
    operating_site_status,
    scoped_robot_ids,
    unrestricted,
)
from app.core.serialization import serialize_model
from app.db.models import (
    Command,
    ExtinguishPoint,
    FireEvent,
    InspectionPoint,
    Map,
    MapVersion,
    NavigationPreset,
    ParkingSlot,
    Robot,
    RobotCapability,
    RobotConnectionLog,
    RobotDataChannel,
    RobotIntegrationProfile,
    RobotSensorProfile,
    SensorSample,
    Site,
    StreamRegistry,
    Task,
    Trajectory,
)
from app.modules.commands.operation_readiness import operation_readiness
from app.modules.commands.readiness import robot_readiness
from app.modules.robots.channel_freshness import effective_channel_state

router = APIRouter(tags=["system"])


def bounded_tcp_probe(host: str, port: int, timeout: float = 1.5) -> tuple[bool, str | None]:
    result: dict[str, object] = {}

    def probe() -> None:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                result["ok"] = True
        except Exception as exc:
            result["error"] = type(exc).__name__

    thread = threading.Thread(target=probe, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return False, "TimeoutError"
    return bool(result.get("ok")), str(result.get("error")) if result.get("error") else None


@router.get("/health/live")
def live() -> dict:
    return {"status": "live"}


def readiness_payload(db: DbSession) -> dict:
    # A4 三态 readiness：application（业务就绪）/ control-plane（命令调度）/
    # vehicle-control（车辆下行）。DOWNLINK_FROZEN=true（OWNER 安全策略）时：
    # 控制平面显式 FROZEN、车辆控制显式 DISABLED，
    # 二者不参与 application ready 判定；健康检查绝不自动拉起 dispatcher。
    settings = get_settings()
    checks: dict[str, dict] = {}
    postgres_ok, postgres_error = bounded_tcp_probe("postgres", 5432)
    if postgres_ok:
        try:
            db.execute(text("SELECT 1"))
            checks["postgresql"] = {"ok": True}
        except Exception as exc:
            checks["postgresql"] = {"ok": False, "error": type(exc).__name__}
    else:
        checks["postgresql"] = {"ok": False, "error": postgres_error}
    started = time.perf_counter()
    redis_ok, redis_error = bounded_tcp_probe("redis", 6379)
    checks["redis"] = (
        {"ok": True, "latency_ms": round((time.perf_counter() - started) * 1000, 2)}
        if redis_ok
        else {"ok": False, "error": redis_error}
    )
    mqtt_heartbeat = (
        get_redis().get("service:mqtt-ingress:heartbeat")
        if checks.get("redis", {}).get("ok")
        else None
    )
    checks["mqtt_ingress"] = {"ok": bool(mqtt_heartbeat), "last_heartbeat": mqtt_heartbeat}
    # ros-compat-adapter：仅 ROS_COMPAT_MODE=true 时必需；canonical MQTT 路径下 optional。
    ros_compat_required = settings.ros_compat_mode
    ros_compat_heartbeat = (
        get_redis().get("service:ros-compat-adapter:heartbeat")
        if checks.get("redis", {}).get("ok")
        else None
    )
    checks["ros_compat_adapter"] = {
        "ok": bool(ros_compat_heartbeat),
        "last_heartbeat": ros_compat_heartbeat,
        "required": ros_compat_required,
    }
    from app.core.vehicle_agent_health import adapter_healthy

    control_plane_frozen = settings.downlink_frozen
    v1_required = settings.vehicle_agent_v1_downlink_enabled or bool(
        db.scalar(
            select(Robot.id)
            .where(Robot.enabled.is_(True), Robot.agent_protocol == "VEHICLE_AGENT_V1")
            .limit(1)
        )
    )
    checks["vehicle_agent_adapter"] = {
        "ok": adapter_healthy() if checks["redis"]["ok"] else False,
        "required": v1_required and not control_plane_frozen,
        "disabled": control_plane_frozen,
    }
    worker_heartbeat = (
        get_redis().get("service:task-worker:heartbeat")
        if checks.get("redis", {}).get("ok")
        else None
    )
    checks["task_worker"] = {
        "ok": bool(worker_heartbeat),
        "last_heartbeat": worker_heartbeat,
    }
    dispatcher_outbox = (
        get_redis().get("service:command-dispatcher:outbox-heartbeat")
        if checks.get("redis", {}).get("ok")
        else None
    )
    dispatcher_safety = (
        get_redis().get("service:command-dispatcher:safety-heartbeat")
        if checks.get("redis", {}).get("ok")
        else None
    )
    checks["command_dispatcher"] = {
        "ok": bool(dispatcher_outbox and dispatcher_safety),
        "outbox_heartbeat": dispatcher_outbox,
        "safety_heartbeat": dispatcher_safety,
        "frozen": control_plane_frozen,
        "required": not control_plane_frozen,
    }
    mqtt_ok, mqtt_error = bounded_tcp_probe(settings.mqtt_host, settings.mqtt_port)
    checks["mqtt_broker"] = (
        {"ok": True, "endpoint": f"{settings.mqtt_host}:{settings.mqtt_port}"}
        if mqtt_ok
        else {"ok": False, "error": mqtt_error}
    )
    # application ready：控制平面冻结时 dispatcher 不参与；车辆下行冻结/不需要时 adapter 不参与。
    ok = True
    for name, item in checks.items():
        if name == "ros_compat_adapter" and not ros_compat_required:
            continue
        if name == "command_dispatcher" and control_plane_frozen:
            continue
        if name == "vehicle_agent_adapter" and (control_plane_frozen or not v1_required):
            continue
        if not item["ok"]:
            ok = False
    control_plane_state = (
        "FROZEN"
        if control_plane_frozen
        else ("READY" if checks["command_dispatcher"]["ok"] else "DEGRADED")
    )
    if control_plane_frozen or not v1_required:
        vehicle_control_state = "DISABLED" if control_plane_frozen else "NOT_REQUIRED"
    else:
        vehicle_control_state = "READY" if checks["vehicle_agent_adapter"]["ok"] else "DEGRADED"
    return {
        "status": "ready" if ok else "degraded",
        "ok": ok,
        "readiness": {
            "application": {"ok": ok},
            "control_plane": {
                "state": control_plane_state,
                "frozen": control_plane_frozen,
                "ok": checks["command_dispatcher"]["ok"],
            },
            "vehicle_control": {
                "state": vehicle_control_state,
                "downlink_enabled": settings.vehicle_agent_v1_downlink_enabled
                and not control_plane_frozen,
                "ok": checks["vehicle_agent_adapter"]["ok"],
            },
        },
        "checks": checks,
    }


@router.get("/health/ready")
def ready(db: DbSession) -> Response:
    payload = readiness_payload(db)
    return JSONResponse(payload, status_code=200 if payload["ok"] else 503)


@router.get("/metrics")
def metrics(db: DbSession) -> Response:
    try:
        mqtt_values = get_redis().hgetall("metrics:mqtt")
    except Exception:
        mqtt_values = {}
    for field, raw_value in mqtt_values.items():
        value = float(raw_value)
        if field.startswith("ingress:"):
            mqtt_ingress_rate.labels(type=field.split(":", 1)[1]).set(value)
        elif field.startswith("invalid:"):
            mqtt_invalid_total.labels(reason=field.split(":", 1)[1]).set(value)
        elif field == "duplicate":
            mqtt_duplicate_total.set(value)
        elif field == "out_of_order":
            mqtt_out_of_order_total.set(value)
    online_count = db.scalar(
        select(func.count()).select_from(Robot).where(Robot.online_state == "ONLINE")
    )
    robot_online_total.set(online_count or 0)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@router.get("/api/v1/system/status")
def system_status(db: DbSession, auth: CurrentAuth) -> dict:
    status = readiness_payload(db)
    media: dict[str, object]
    try:
        with socket.create_connection(("mediamtx", 9997), timeout=1.5):
            media = {"ok": True, "endpoint": "mediamtx:9997"}
    except Exception as exc:
        media = {"ok": False, "error": type(exc).__name__}
    status["checks"]["mediamtx"] = media
    status["checks"]["operating_site"] = operating_site_status(db)
    status["cloud_link"] = _cloud_link_payload(db)
    status["server_deployed"] = False
    status["server_deployment_ready"] = True
    return status


class CloudLinkToggleRequest(BaseModel):
    enabled: bool
    reason: str = Field(default="", max_length=200)


def _cloud_link_payload(db: DbSession) -> dict:
    settings = get_settings()
    state = get_cloud_link_state(use_cache=False)
    online_count = (
        db.scalar(select(func.count()).select_from(Robot).where(Robot.online_state == "ONLINE")) or 0
    )
    total_count = db.scalar(select(func.count()).select_from(Robot)) or 0
    dispatcher_ok = False
    try:
        r = get_redis()
        dispatcher_ok = bool(
            r.get("service:command-dispatcher:outbox-heartbeat")
            and r.get("service:command-dispatcher:safety-heartbeat")
        )
    except Exception:
        dispatcher_ok = False
    return {
        "enabled": bool(state["enabled"]),
        "updated_at": state.get("updated_at"),
        "updated_by": state.get("updated_by"),
        "reason": state.get("reason") or "",
        "downlink_frozen_env": bool(settings.downlink_frozen),
        "dispatcher_ok": dispatcher_ok,
        "mqtt_ingress_paused": not bool(state["enabled"]),
        "online_robots": int(online_count),
        "total_robots": int(total_count),
    }


@router.get("/api/v1/system/cloud-link")
def get_cloud_link(db: DbSession, auth: CurrentAuth) -> dict:
    """查询云端全局接收与控制总开关状态（所有登录用户可读）。"""
    return _cloud_link_payload(db)


@router.post("/api/v1/system/cloud-link")
def toggle_cloud_link(
    payload: CloudLinkToggleRequest,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("settings.manage")),
) -> dict:
    """管理员一键关闭/重新连接云端全部车辆接收与控制。"""
    actor = auth.user.username or auth.user.id
    before = get_cloud_link_state(use_cache=False)
    after = set_cloud_link_state(
        payload.enabled,
        actor=actor,
        reason=payload.reason or ("管理员手动恢复云端连接" if payload.enabled else "管理员手动关闭云端全部接收与控制"),
    )
    affected_vehicles: list[str] = []
    if not payload.enabled:
        now_dt = datetime.now(UTC)
        active_robots = db.scalars(
            select(Robot).where(Robot.online_state.in_(("ONLINE", "STALE")))
        ).all()
        for robot in active_robots:
            robot.online_state = "OFFLINE"
            affected_vehicles.append(robot.vehicle_id)
            db.add(
                RobotConnectionLog(
                    robot_id=robot.id,
                    state="OFFLINE",
                    boot_id=robot.boot_id,
                    reason="CLOUD_LINK_MASTER_OFF",
                )
            )
            try:
                raw = get_redis().get(f"robot:{robot.vehicle_id}:latest")
                if raw:
                    latest = json.loads(raw)
                    if isinstance(latest, dict):
                        latest["online_state"] = "OFFLINE"
                        latest["cloud_link_paused"] = True
                        get_redis().set(
                            f"robot:{robot.vehicle_id}:latest",
                            json.dumps(latest, ensure_ascii=False),
                        )
            except Exception:
                pass
    write_audit(
        db,
        action="CLOUD_LINK_ENABLED" if payload.enabled else "CLOUD_LINK_DISABLED",
        resource_type="SYSTEM",
        user_id=auth.user.id,
        resource_id="cloud-link-master",
        before=before,
        after={**after, "affected_vehicles": affected_vehicles},
        **request_meta(request),
    )
    db.commit()
    result = _cloud_link_payload(db)
    append_event("system.cloud_link", result)
    for vid in affected_vehicles:
        append_event("vehicle.offline", {"vehicle_id": vid, "state": "OFFLINE", "reason": "CLOUD_LINK_MASTER_OFF"})
    return result


def build_operation_context(db, robot: Robot) -> dict:
    """Server-authoritative mission interruption context for one robot.

    The frontend must read this instead of scanning historical tasks. At any
    moment a robot has either a running mission, an interrupted mission, or
    nothing.
    """
    active_states = {"CREATED", "QUEUED", "ACCEPTED", "EXECUTING", "NEEDS_REVIEW"}

    def cursor_of(task: Task) -> dict:
        return (task.parameters_json or {}).get("live_route_cursor") or {}

    def checkpoint_of(task: Task) -> dict:
        return (task.parameters_json or {}).get("live_checkpoint") or {}

    base = {
        "state": "IDLE",
        "kind": None,
        "task_id": None,
        "patrol_plan_id": None,
        "last_completed_waypoint_index": None,
        "target_waypoint_index": None,
        "waypoint_total": None,
        "checkpoint_index": None,
        "checkpoint_total": None,
        "current_slot_code": None,
        "next_slot_code": None,
        "interrupted_reason": None,
        "can_continue": False,
        "can_return": True,
    }

    if robot.estop_active:
        base["state"] = "ESTOPPED"

    active = db.scalar(
        select(Task)
        .where(
            Task.robot_id == robot.id,
            Task.type.in_({"PATROL", "RETURN_DOCK"}),
            Task.status.in_(active_states),
        )
        .order_by(Task.created_at.desc())
    )
    if active:
        base["state"] = "RUNNING"
        base["kind"] = "PATROL" if active.type == "PATROL" else "RETURN"
        base["task_id"] = active.id
        base["patrol_plan_id"] = (active.parameters_json or {}).get("patrol_plan_id")
        return base

    patrol = db.scalar(
        select(Task)
        .where(
            Task.robot_id == robot.id,
            Task.type == "PATROL",
            Task.status == "CANCELLED",
        )
        .order_by(Task.created_at.desc())
    )
    if patrol and (patrol.parameters_json or {}).get("resume_state") == "AVAILABLE":
        cursor = cursor_of(patrol)
        checkpoint = checkpoint_of(patrol)
        base.update(
            {
                "state": "PAUSED" if base["state"] != "ESTOPPED" else base["state"],
                "kind": "PATROL",
                "task_id": patrol.id,
                "patrol_plan_id": (patrol.parameters_json or {}).get("patrol_plan_id"),
                "last_completed_waypoint_index": cursor.get(
                    "last_completed_waypoint_index", cursor.get("waypoint_index")
                ),
                "target_waypoint_index": cursor.get("target_waypoint_index"),
                "waypoint_total": cursor.get("waypoint_total"),
                "checkpoint_index": checkpoint.get("index"),
                "checkpoint_total": checkpoint.get("total"),
                "current_slot_code": checkpoint.get("current_slot_code"),
                "next_slot_code": checkpoint.get("next_slot_code"),
                "interrupted_reason": (patrol.parameters_json or {}).get("interruption_reason"),
                "can_continue": True,
                "can_return": True,
            }
        )
        return base

    ret = db.scalar(
        select(Task)
        .where(
            Task.robot_id == robot.id,
            Task.type == "RETURN_DOCK",
            Task.status == "CANCELLED",
        )
        .order_by(Task.created_at.desc())
    )
    if ret and (ret.parameters_json or {}).get("resume_state") == "AVAILABLE":
        base["state"] = "PAUSED" if base["state"] != "ESTOPPED" else base["state"]
        base["kind"] = "RETURN"
        base["task_id"] = ret.id
        base["can_continue"] = False
        base["can_return"] = True
        return base

    return base


def assemble_robot_state(robot: Robot, raw: str | None) -> dict:
    """Merge DB-authoritative identity/config fields over the Redis realtime cache.

    Redis latest is an intentionally compact realtime projection; it never
    carries ``enabled`` and may lag the DB on other platform fields. A disabled
    robot with live Redis data must still report enabled=false, never undefined.
    """
    state = json.loads(raw) if raw else serialize_model(robot)
    state.update(
        {
            "id": robot.id,
            "robot_id": robot.id,
            "vehicle_id": robot.vehicle_id,
            "name": robot.name,
            "model": robot.model,
            "enabled": robot.enabled,
            "agent_protocol": robot.agent_protocol,
            "agent_state": robot.agent_state_json,
            "last_seen_at": robot.last_seen_at.isoformat() if robot.last_seen_at else None,
            "current_map_id": robot.current_map_id,
            "current_map_version": robot.current_map_version,
        }
    )
    # online_state 是 DB 权威字段：Redis projection 只是缓存，绝不能覆盖 DB 状态。
    state["online_state"] = robot.online_state
    # WEB-R1C: boot session is DB-authoritative too; the console binds readiness to it.
    state["boot_id"] = robot.boot_id
    # 其它 realtime 字段仍从 DB fallback（Redis 有值则用 Redis）
    state.setdefault("mode", robot.current_mode)
    state.setdefault("current_mode", robot.current_mode)
    state.setdefault("battery", robot.battery)
    state.setdefault("estop_active", robot.estop_active)
    # WEB-R3: ONE server-side measurement semantic for every page. Only the vehicle_agent v1
    # contract defines a smoke unit (smog.percentage, 0–100 %). Canonical 1.3 sensor.smoke has no
    # verified unit: unit None, and no business threshold (300 ppm applies only to a ppm reading).
    v1 = robot.agent_protocol == "VEHICLE_AGENT_V1"
    state["measurement_semantics"] = {
        "smoke": {
            "unit": "%" if v1 else None,
            "unit_verified": v1,
            "threshold": None,
            "threshold_note": "300 ppm 阈值仅在单位确认为 ppm 后启用",
        },
        "battery": {"unit": "%", "unit_verified": True, "threshold": 50},
    }
    return state


@router.get("/api/v1/robots/{robot_id}/operation-readiness")
def robot_operation_readiness(
    robot_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    """WEB-R1B: polled by the console (valid ~2 s). Scoped like every robot read."""
    from app.modules.robots.router import find_robot

    robot = find_robot(db, robot_id, auth)
    return operation_readiness(
        robot,
        robot_readiness(db, robot),
        settings=get_settings(),
        permissions=set(auth.permissions),
        now=datetime.now(UTC),
    )


@router.get("/api/v1/monitor/snapshot")
def monitor_snapshot(
    db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    # WEB-R1-MIN：地图站点与普通账号可见范围使用同一个“运营站点”定义。
    site = (
        db.scalar(select(Site).where(Site.active.is_(True)).order_by(Site.code))
        if unrestricted(auth)
        else (
            db.scalar(select(Site).where(Site.id.in_(auth.site_ids)).order_by(Site.code))
            if auth.site_ids
            else None
        )
    )
    visible = scoped_robot_ids(db, auth)
    map_row = (
        # WEB-R1B: a map with an active (published) version wins; a draft-only V2.1 import
        # must never displace the operating map just because its code sorts first.
        db.scalar(
            select(Map)
            .where(Map.site_id == site.id)
            .order_by(Map.active_version_id.is_(None), Map.code)
        )
        if site
        else None
    )
    version = (
        db.get(MapVersion, map_row.active_version_id)
        if map_row and map_row.active_version_id
        else None
    )
    version_id = version.id if version else None
    robot_query = select(Robot).order_by(Robot.vehicle_id)
    if visible is not None:
        robot_query = robot_query.where(Robot.id.in_(visible or {""}))
    robots = db.scalars(robot_query).all()
    latest = []
    for robot in robots:
        raw = get_redis().get(f"robot:{robot.vehicle_id}:latest")
        state = assemble_robot_state(robot, raw)
        capability = db.get(RobotCapability, robot.id)
        integration = db.get(RobotIntegrationProfile, robot.id)
        state["supported_commands"] = capability.supported_commands_json if capability else []
        state["sensors"] = capability.sensors_json if capability else []
        state["media"] = capability.media_json if capability else []
        state["integration"] = serialize_model(integration) if integration else None
        readiness = robot_readiness(db, robot)
        state.update(readiness)
        # WEB-R1B: the single console authority; legacy keys above stay for compatibility only
        state["operation_readiness"] = operation_readiness(
            robot,
            readiness,
            settings=get_settings(),
            permissions=set(auth.permissions),
            now=datetime.now(UTC),
        )
        state["deployment_environment"] = get_settings().firebot_deployment_env
        # G3：模拟来源标识只由服务端登记决定（SIMULATED_VEHICLE_IDS），不从 source_kind=MOCK
        # 推断，也不接受车端自报——Web 据此显示 SIMULATED，真实车辆永远为 None。
        state["simulation"] = (
            {"simulated": True, "label": "SIMULATED", "source": "simulated_vehicle_ids"}
            if get_settings().is_simulated_vehicle(robot.vehicle_id)
            else None
        )
        if (
            integration
            and integration.source_kind == "ROS_COMPAT"
            and not (integration.bidirectional_bridge_verified)
        ):
            state["supported_commands"] = []
        state["control_disabled_reason"] = (
            None
            if state["control_enabled"]
            else (integration.read_only_reason if integration else "未建立集成配置")
        )
        now = datetime.now(UTC)
        data_channels = {}
        for row in db.scalars(
            select(RobotDataChannel).where(RobotDataChannel.robot_id == robot.id)
        ).all():
            serialized = serialize_model(row)
            serialized["support_state"] = effective_channel_state(row, integration, now)
            data_channels[row.channel] = serialized
        state["data_channels"] = data_channels
        # W3 §6.1: 阈值提示投影（服务端权威阈值；每通道独立时效，心跳不续期旧通道）。
        # 温度无已验证来源：basis=NO_VERIFIED_SOURCE，不造值。
        from app.modules.robots.preview_alarms import preview_alarms_for

        smoke_sem = state["measurement_semantics"]["smoke"]
        latest_smoke = None
        if data_channels.get("sensor"):
            sample = db.scalar(
                select(SensorSample)
                .where(SensorSample.robot_id == robot.id)
                .order_by(SensorSample.server_received_at.desc())
                .limit(1)
            )
            latest_smoke = sample.smoke if sample else None
        state["preview_alarms"] = preview_alarms_for(
            battery=robot.battery,
            battery_channel=data_channels.get("battery"),
            smoke=latest_smoke,
            smoke_unit=smoke_sem["unit"],
            smoke_unit_verified=smoke_sem["unit_verified"],
            smoke_channel=data_channels.get("sensor"),
        )
        state["sensor_profiles"] = [
            serialize_model(row)
            for row in db.scalars(
                select(RobotSensorProfile).where(RobotSensorProfile.robot_id == robot.id)
            ).all()
        ]
        latest.append(state)
    severity_order = case(
        (FireEvent.severity == "CRITICAL", 4),
        (FireEvent.severity == "HIGH", 3),
        (FireEvent.severity == "MEDIUM", 2),
        (FireEvent.severity == "LOW", 1),
        else_=0,
    )
    state_order = case(
        (FireEvent.state == "NEW", 4),
        (FireEvent.state == "ACKNOWLEDGED", 3),
        (FireEvent.state == "CONFIRMED", 2),
        else_=1,
    )
    alarm_query = (
        select(FireEvent)
        .where(FireEvent.state.not_in({"RESOLVED", "CLOSED", "DISMISSED"}))
        .order_by(severity_order.desc(), state_order.desc(), FireEvent.last_seen_at.desc())
    )
    alarm_clause = alarm_scope_clause(db, auth)
    if alarm_clause is not None:
        alarm_query = alarm_query.where(alarm_clause)
    alarms = db.scalars(alarm_query).all()
    task_query = (
        select(Task)
        .where(Task.status.not_in({"SUCCEEDED", "FAILED", "CANCELLED"}))
        .order_by(Task.created_at.desc())
    )
    command_query = select(Command).order_by(Command.issued_at.desc()).limit(200)
    stream_query = select(StreamRegistry).order_by(StreamRegistry.camera_type)
    if visible is not None:
        task_query = task_query.where(Task.robot_id.in_(visible or {""}))
        command_query = command_query.where(Command.robot_id.in_(visible or {""}))
        stream_query = stream_query.where(StreamRegistry.robot_id.in_(visible or {""}))
    tasks = db.scalars(task_query).all()

    def version_rows(model):
        if not version_id or "map.read" not in auth.permissions:
            return []
        return [
            serialize_model(x)
            for x in db.scalars(select(model).where(model.map_version_id == version_id)).all()
        ]

    # R002 B2 (AUTH-31): prune response fields strictly by functional permissions
    can_map = "map.read" in auth.permissions
    can_alarm = "alarm.read" in auth.permissions
    can_task = "task.read" in auth.permissions
    can_loc = "robot.location.read" in auth.permissions
    can_tel = "robot.telemetry.read" in auth.permissions
    can_live = "media.live.read" in auth.permissions
    can_thermal = "media.thermal.read" in auth.permissions

    from app.modules.scenes.mapping_sessions import build_vehicle_context

    for robot, state in zip(robots, latest, strict=False):
        state["vehicle_context"] = build_vehicle_context(db, robot)
        if not can_loc:
            for k in ("x", "y", "theta", "pose", "localization_status"):
                state.pop(k, None)
        if not can_tel:
            state["data_channels"] = {}
            state["preview_alarms"] = []
            state.pop("battery", None)
        if not (can_live or can_thermal):
            state["media"] = []

    raw_streams = db.scalars(stream_query).all()
    filtered_streams = []
    for st in raw_streams:
        cam = (st.camera_type or "").upper()
        if "THERMAL" in cam or "IR" in cam:
            if can_thermal:
                filtered_streams.append(serialize_model(st))
        elif can_live:
            filtered_streams.append(serialize_model(st))

    return {
        "snapshot_watermark": current_watermark(),
        "site": serialize_model(site) if site else None,
        "map": serialize_model(map_row) if (map_row and can_map) else None,
        "map_version": serialize_model(version) if (version and can_map) else None,
        "parking_slots": version_rows(ParkingSlot),
        "inspection_points": version_rows(InspectionPoint),
        "extinguish_points": version_rows(ExtinguishPoint),
        "trajectories": version_rows(Trajectory),
        "navigation_presets": version_rows(NavigationPreset),
        "robots": latest,
        "alarms": [serialize_model(x) for x in alarms] if can_alarm else [],
        "tasks": [serialize_model(x) for x in tasks] if can_task else [],
        "commands": [serialize_model(x) for x in db.scalars(command_query).all()] if can_task else [],
        "operation_context": build_operation_context(db, robots[0]) if robots else None,
        "operation_contexts": {
            robot.vehicle_id: build_operation_context(db, robot) for robot in robots
        },
        "streams": filtered_streams,
        "cloud_link": _cloud_link_payload(db),
    }

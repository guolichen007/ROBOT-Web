from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.cloud_link import is_cloud_link_enabled
from app.core.errors import PlatformError
from app.core.events import get_redis, queue_redis_delete
from app.db.models import (
    Command,
    ManualControlSession,
    OutboxEvent,
    Robot,
    RobotCapability,
    RobotIntegrationProfile,
    Task,
)
from app.modules.commands.readiness import ROS_COMPAT_DOWNLINK_IMPLEMENTED, robot_readiness

ACTIVE_TASK_STATES = {"CREATED", "QUEUED", "ACCEPTED", "EXECUTING", "NEEDS_REVIEW"}
NON_TERMINAL_COMMAND_STATES = {"CREATED", "QUEUED", "PUBLISHED"}
SAFETY_EXEMPT_COMMANDS = {"emergency_stop", "stop_motion", "reset_estop", "clear_all_tasks"}


def clear_all_robot_runtime_state(
    db: Session,
    robot: Robot,
    *,
    reason: str = "CLEAR_ALL_TASKS",
    phase: str = "CLEARED_BY_OPERATOR",
) -> dict[str, int]:
    """最高优先级运行态归零：清除该车全部活动任务、残留手动租约与未终结业务命令。"""
    now = datetime.now(UTC)
    cleared_tasks = 0
    open_tasks = db.scalars(
        select(Task).where(
            Task.robot_id == robot.id,
            Task.status.in_(ACTIVE_TASK_STATES),
        )
    ).all()
    for task in open_tasks:
        task.status = "CANCELLED"
        task.phase = phase
        task.completed_at = now
        db.add(task)
        cleared_tasks += 1

    robot.current_task_id = None
    if not robot.estop_active:
        robot.current_mode = "IDLE"
    db.add(robot)

    redis = get_redis()
    released_leases = 0
    if redis.exists(f"manual:lease:{robot.id}"):
        queue_redis_delete(db, f"manual:lease:{robot.id}")
        released_leases += 1
    held_sessions = db.scalars(
        select(ManualControlSession).where(
            ManualControlSession.robot_id == robot.id,
            ManualControlSession.state == "HELD",
        )
    ).all()
    for sess in held_sessions:
        sess.state = "FORCE_RELEASED"
        sess.ended_at = now
        sess.end_reason = reason
        db.add(sess)
        released_leases = max(released_leases, 1)

    cancelled_commands = 0
    pending_cmds = db.scalars(
        select(Command).where(
            Command.robot_id == robot.id,
            Command.lifecycle_status.in_(NON_TERMINAL_COMMAND_STATES),
            Command.cmd.notin_(SAFETY_EXEMPT_COMMANDS),
        )
    ).all()
    for cmd_row in pending_cmds:
        cmd_row.lifecycle_status = "EXPIRED"
        cmd_row.ack_status = cmd_row.ack_status or "cancelled"
        cmd_row.ack_reason = f"CLEARED_BY_{reason}"
        cmd_row.terminal_at = now
        db.add(cmd_row)
        cancelled_commands += 1

    return {
        "cleared_tasks": cleared_tasks,
        "released_leases": released_leases,
        "cancelled_commands": cancelled_commands,
    }


def command_code() -> str:
    return f"C{datetime.now(UTC):%Y%m%d%H%M%S}-{str(uuid4())[:8]}"


def task_code(prefix: str = "T") -> str:
    return f"{prefix}{datetime.now(UTC):%Y%m%d%H%M%S}-{str(uuid4())[:8]}"


def _profile_governed_non_real(robot: Robot, action: str) -> bool:
    from app.core.vehicle_routing import RoutingError, execution_mode, execution_profile

    try:
        if execution_profile(robot.vehicle_id) is None:
            return False
        return execution_mode(robot.vehicle_id, action) in {"DIAGNOSTIC", "SOFTWARE_TEST"}
    except RoutingError:
        # 档外命令/畸形配置：交给 gate 统一拒绝（EXECUTION_PROFILE_DENIED）
        return True


def assert_robot_can_execute(
    db: Session, robot: Robot, action: str, ignore_task_id: str | None = None
) -> None:
    if not is_cloud_link_enabled():
        raise PlatformError(
            "CLOUD_LINK_DISABLED",
            "云端全局接收与控制总开关已关闭，请先开启并重新连接",
            details={"action": action},
        )
    if robot.agent_protocol == "VEHICLE_AGENT_V1" and _profile_governed_non_real(robot, action):
        # G2：逐车执行档内的诊断/软件测试命令——完整判定在 vehicle_agent_gate
        from app.modules.commands.vehicle_agent_gate import gate_reason

        reason = gate_reason(db, robot, action)
        if reason:
            raise PlatformError(reason, "车辆状态或执行档不允许此操作", details={"action": action})
        return
    if not robot.enabled:
        raise PlatformError("ROBOT_DISABLED", "机器人已禁用")
    if robot.online_state in {"STALE", "OFFLINE"} and action not in {
        "emergency_stop",
        "stop_motion",
    }:
        raise PlatformError(
            f"ROBOT_{robot.online_state}",
            f"机器人状态为 {robot.online_state}，拒绝执行 {action}",
            details={"state": robot.online_state, "action": action},
        )
    if robot.estop_active and action not in {
        "emergency_stop",
        "reset_estop",
        "shutdown_vehicle",
        "voice_speak",
        "voice_stop",
        "media_stream_control",
        "ping",
        "get_status",
        "get_telemetry",
    }:
        raise PlatformError("ROBOT_ESTOP_ACTIVE", "软件急停已锁存")
    if robot.agent_protocol == "VEHICLE_AGENT_V1":
        from app.modules.commands.vehicle_agent_gate import gate_reason

        reason = gate_reason(db, robot, action)
        if reason:
            raise PlatformError(
                reason, "车辆状态或控制合同不允许此操作", details={"action": action}
            )
        if action in {"patrol", "resume_patrol", "navigate", "homing"} and get_redis().exists(
            f"manual:lease:{robot.id}"
        ):
            raise PlatformError("MANUAL_LEASE_CONFLICT", "请先释放手动控制租约")
        return
    integration = db.get(RobotIntegrationProfile, robot.id)
    if not integration:
        raise PlatformError(
            "INTEGRATION_PROFILE_MISSING",
            "机器人尚未建立可信集成档案，拒绝执行车辆命令",
            details={"action": action},
        )
    if (
        integration
        and integration.source_kind == "ROS_COMPAT"
        and not all(
            (
                ROS_COMPAT_DOWNLINK_IMPLEMENTED,
                integration.bidirectional_bridge_verified,
                integration.command_path_verified,
                integration.cmd_vel_arbitration_verified,
                integration.ros_control_mode == 3,
            )
        )
    ):
        raise PlatformError(
            "ROS_COMPAT_READ_ONLY",
            integration.read_only_reason or "ROS1 兼容链路的下行、仲裁或 control_mode 尚未验证",
            details={
                "source_kind": integration.source_kind,
                "action": action,
                "bidirectional_bridge_verified": integration.bidirectional_bridge_verified,
                "command_path_verified": integration.command_path_verified,
                "cmd_vel_arbitration_verified": integration.cmd_vel_arbitration_verified,
                "ros_control_mode": integration.ros_control_mode,
            },
        )
    capability = db.get(RobotCapability, robot.id)
    if not capability:
        raise PlatformError(
            "CAPABILITY_DECLARATION_MISSING",
            "机器人尚未提供可信能力声明，拒绝执行车辆命令",
            details={"action": action},
        )
    readiness = robot_readiness(db, robot)
    if integration:
        if not integration.control_contract_verified:
            raise PlatformError(
                "CONTROL_CONTRACT_NOT_VERIFIED",
                integration.read_only_reason or "实车控制合同尚未验证，当前仅允许只读监控",
                details={"source_kind": integration.source_kind, "action": action},
            )
        if action in {"patrol", "extinguish", "return_dock", "cancel_task"} and not (
            integration.ack_contract_verified and integration.map_contract_verified
        ):
            raise PlatformError(
                "INTEGRATION_CONTRACT_INCOMPLETE",
                "ACK 或地图合同尚未验证，拒绝自动运动任务",
                details={
                    "ack_contract_verified": integration.ack_contract_verified,
                    "map_contract_verified": integration.map_contract_verified,
                },
            )
        if (
            action in {"emergency_stop", "stop_motion", "reset_estop"}
            and robot.online_state == "ONLINE"
            and not readiness["safety_command_ready"].get(action, False)
        ):
            raise PlatformError(
                "SAFETY_COMMAND_NOT_READY",
                "安全命令链路或对应车辆能力尚未验证",
                details={"action": action, "reasons": readiness["readiness_reasons"]},
            )
        if action == "manual_control" and not readiness["manual_control_ready"]:
            raise PlatformError(
                "MANUAL_CONTROL_NOT_READY",
                "手动控制链路、500ms watchdog 或运动参数尚未验证",
                details={"reasons": readiness["readiness_reasons"]},
            )
        if action in {"patrol", "extinguish", "return_dock", "cancel_task"} and not readiness[
            "autonomous_task_ready"
        ].get(action, False):
            raise PlatformError(
                "AUTONOMOUS_TASK_NOT_READY",
                "自动任务链路、地图或对应车辆能力尚未验证",
                details={"action": action, "reasons": readiness["readiness_reasons"]},
            )
    if action in {"patrol", "extinguish", "return_dock"} and get_redis().exists(
        f"manual:lease:{robot.id}"
    ):
        raise PlatformError("MANUAL_LEASE_CONFLICT", "机器人已有有效手动控制租约，请先显式释放")
    if action not in capability.supported_commands_json:
        raise PlatformError(
            "ROBOT_CAPABILITY_UNSUPPORTED",
            f"机器人能力声明不支持 {action}",
            details={"command": action},
        )
    active_query = select(Task).where(
        Task.robot_id == robot.id, Task.status.in_(ACTIVE_TASK_STATES)
    )
    if ignore_task_id:
        active_query = active_query.where(Task.id != ignore_task_id)
    active_task = db.scalar(active_query)
    if not active_task:
        return
    if action == "manual_control":
        raise PlatformError("ACTIVE_TASK_CONFLICT", "存在自动任务，请先显式取消任务再进入手动模式")
    if action == "patrol":
        raise PlatformError("ACTIVE_TASK_CONFLICT", "机器人已有活动业务任务")
    if action == "return_dock" and active_task.type == "EXTINGUISH":
        raise PlatformError("ACTIVE_TASK_CONFLICT", "灭火任务活动时不能回充")
    if action == "extinguish":
        raise PlatformError("ACTIVE_TASK_CONFLICT", "灭火任务不得静默覆盖现有任务，请先显式取消")


def build_command_payload(
    *,
    robot: Robot,
    operator_id: str,
    cmd: str,
    params: dict[str, Any],
    ttl_ms: int,
    priority: int,
    task_id: str | None = None,
    command_id: str | None = None,
    lease_id: str | None = None,
    control_session_id: str | None = None,
    seq: int = 0,
    execution_mode: str | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    if not robot.boot_id and cmd != "emergency_stop":
        raise PlatformError(
            "ROBOT_BOOT_SESSION_UNKNOWN",
            "机器人当前 boot 会话未知，拒绝发送命令",
            details={"vehicle_id": robot.vehicle_id, "command": cmd},
        )
    return {
        "schema_version": "vehicle-agent-v1"
        if robot.agent_protocol == "VEHICLE_AGENT_V1"
        else "1.2",
        "message_id": str(uuid4()),
        "type": "command",
        "vehicle_id": robot.vehicle_id,
        "target_boot_id": robot.boot_id,
        "command_id": command_id or command_code(),
        "correlation_id": str(uuid4()),
        "task_id": task_id,
        "lease_id": lease_id,
        "control_session_id": control_session_id,
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(milliseconds=ttl_ms)).isoformat(),
        "ttl_ms": ttl_ms,
        "priority": priority,
        "source": "WEB",
        "operator_id": operator_id,
        "cmd": cmd,
        "params": params,
        **({"seq": seq} if cmd == "manual_control" else {}),
        **({"execution_mode": execution_mode} if execution_mode else {}),
    }


def create_durable_command(
    db: Session,
    *,
    robot: Robot,
    operator_id: str,
    cmd: str,
    params: dict[str, Any],
    task_id: str | None = None,
    ttl_ms: int = 30_000,
    priority: int = 50,
) -> Command:
    assert_robot_can_execute(db, robot, cmd, ignore_task_id=task_id)
    mode = None
    if robot.agent_protocol == "VEHICLE_AGENT_V1":
        from app.core.vehicle_routing import RoutingError, execution_mode

        try:
            mode = execution_mode(robot.vehicle_id, cmd)
        except RoutingError as exc:
            raise PlatformError("EXECUTION_PROFILE_DENIED", "车辆执行档不允许此命令") from exc
    payload = build_command_payload(
        robot=robot,
        operator_id=operator_id,
        cmd=cmd,
        params=params,
        ttl_ms=ttl_ms,
        priority=priority,
        task_id=task_id,
        execution_mode=mode,
    )
    if robot.agent_protocol == "VEHICLE_AGENT_V1":
        from services.vehicle_agent_v1 import command_from_canonical

        try:
            command_from_canonical(payload)
        except ValueError as exc:
            raise PlatformError("INVALID_PARAM", "v1 命令参数不符合合同") from exc
    command = Command(
        command_id=payload["command_id"],
        correlation_id=payload["correlation_id"],
        robot_id=robot.id,
        task_id=task_id,
        cmd=cmd,
        priority=priority,
        payload_json=payload,
        lifecycle_status="QUEUED",
        issued_by=operator_id,
        issued_at=datetime.fromisoformat(payload["issued_at"]),
        expires_at=datetime.fromisoformat(payload["expires_at"]),
    )
    db.add(command)
    db.flush()
    db.add(
        OutboxEvent(
            aggregate_type="COMMAND",
            aggregate_id=command.command_id,
            event_type="COMMAND_PUBLISH",
            payload_json=payload,
        )
    )
    return command


def create_safety_command(
    db: Session,
    *,
    robot: Robot,
    operator_id: str,
    cmd: str,
    params: dict[str, Any] | None = None,
    task_id: str | None = None,
    ttl_ms: int = 3000,
    priority: int = 95,
) -> tuple[Command, dict[str, Any]]:
    """Authorize and persist a safety command without publishing it.

    Publishing is deliberately performed only after the caller commits the
    database transaction, so an authorization or commit failure has zero
    broker/Redis side effects.
    """

    assert_robot_can_execute(db, robot, cmd, ignore_task_id=task_id)
    payload = build_command_payload(
        robot=robot,
        operator_id=operator_id,
        cmd=cmd,
        params=params or {},
        ttl_ms=ttl_ms,
        priority=priority,
        task_id=task_id,
    )
    deliverable = robot.online_state not in {"STALE", "OFFLINE"}
    command = Command(
        command_id=payload["command_id"],
        correlation_id=payload["correlation_id"],
        robot_id=robot.id,
        task_id=task_id,
        cmd=cmd,
        priority=priority,
        payload_json=payload,
        lifecycle_status="CREATED" if deliverable else "PUBLISHED_UNCONFIRMED",
        ack_reason=None if deliverable else "OFFLINE_NOT_DELIVERED",
        issued_by=operator_id,
        issued_at=datetime.fromisoformat(payload["issued_at"]),
        expires_at=datetime.fromisoformat(payload["expires_at"]),
    )
    db.add(command)
    db.flush()
    return command, payload


def enqueue_safety_command(payload: dict[str, Any]) -> str:
    return str(
        get_redis().xadd(
            "firebot:safety_commands",
            {"command": json.dumps(payload, ensure_ascii=False)},
            maxlen=1000,
            approximate=True,
        )
    )

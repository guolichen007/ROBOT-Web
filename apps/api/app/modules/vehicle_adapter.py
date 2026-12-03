"""WEB-FIRST G4：统一 VehicleAdapter（内部接口）与真实车辆安全占位实现。

目的：实车接入时只需实现/完善车端 Adapter 与能力核验，不再重写 Web 业务系统。
本模块**不新建命令路由**：派发仍走既有唯一链路（Command / Outbox / dispatcher / 各协议适配器），
VehicleAdapter 只是把各协议的「状态 / 遥测 / 能力 / 准入 / 回执」读取面统一成同一结构，
并把所有写方法（场景加载、任务、取消、设备操作）收口到安全门：

- ``RealVehicleAdapter``：任何 REAL 动作恒返回 ``REAL_CONTROL_NOT_AUTHORIZED``——
  不创建 Command、不写 Outbox、不发布 MQTT、不调用 ROS、不触碰车辆。
- 现有协议（CANONICAL_MQTT / VEHICLE_AGENT_V1 / ROS_COMPAT / SIM_EXECUTOR）由
  ``ProtocolReadAdapter`` 统一只读投影；写方法同样不在本层派发（返回
  ``ROUTED_TO_EXISTING_PIPELINE_ONLY``，指向既有受门禁保护的端点），避免出现第二条下行路径。

统一返回结构 ``AdapterResult``：request_id / correlation_id / vehicle_id / boot_id /
protocol_version / adapter_name / accepted / execution_state / reason_code /
source_timestamp / received_at。``execution_state`` 严格区分：

HTTP_RECEIVED（HTTP 已接收）≠ SERVER_ACCEPTED（服务端接受）≠ VEHICLE_ACK（车端 ACK）≠
VEHICLE_EXECUTING（开始执行）≠ SUCCEEDED / FAILED（执行完成/失败）≠ UNKNOWN（结果未知）；
另有 REJECTED（门禁拒绝，未产生任何下行）。HTTP 202 或 MQTT publish 成功都不等于执行成功。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import uuid4

from app.core.config import is_synthetic_namespace

ExecutionState = Literal[
    "HTTP_RECEIVED",
    "SERVER_ACCEPTED",
    "VEHICLE_ACK",
    "VEHICLE_EXECUTING",
    "SUCCEEDED",
    "FAILED",
    "UNKNOWN",
    "REJECTED",
]
EXECUTION_STATES: tuple[str, ...] = (
    "HTTP_RECEIVED",
    "SERVER_ACCEPTED",
    "VEHICLE_ACK",
    "VEHICLE_EXECUTING",
    "SUCCEEDED",
    "FAILED",
    "UNKNOWN",
    "REJECTED",
)
# 命令生命周期（与 commands.lifecycle_status 对齐；TIMEOUT / NEEDS_REVIEW / PUBLISHED_UNCONFIRMED
# 是独立状态，不得折算为 FAILED / SUCCEEDED）
COMMAND_LIFECYCLE: tuple[str, ...] = (
    "CREATED",
    "QUEUED",
    "PUBLISHED",
    "ACK_ACCEPTED",
    "EXECUTING",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    "TIMEOUT",
    "PUBLISHED_UNCONFIRMED",
    "NEEDS_REVIEW",
)
TERMINAL_LIFECYCLE = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
# 结果未知：禁止盲目重发运动命令，必须先对账车辆实际状态
UNKNOWN_OUTCOME = frozenset({"TIMEOUT", "PUBLISHED_UNCONFIRMED", "NEEDS_REVIEW"})
MOTION_COMMANDS = frozenset(
    {"navigate", "patrol", "resume_patrol", "return_home", "homing", "manual_control", "mission"}
)
# 安全语义：五个不同概念，绝不互相替代
STOP_SEMANTICS: dict[str, str] = {
    "SOFTWARE_STOP": "软件停止：平台请求车辆停止当前动作（依赖通信链路，非安全链）",
    "MISSION_CANCEL": "任务取消：撤销任务意图；CANCEL_REQUESTED ≠ CANCELLED",
    "NAVIGATION_STOP": "导航停止：取消 move_base 目标；车辆可能仍有残余运动",
    "MOTION_STOP": "运动停止：速度归零并以连续静止帧确认",
    "HARDWARE_ESTOP": "硬件急停：车载独立安全回路；浏览器/普通 MQTT 不是唯一安全链路",
}
FRESH_S = 2.0
STALE_S = 10.0


@dataclass(frozen=True)
class AdapterResult:
    request_id: str
    correlation_id: str
    vehicle_id: str
    boot_id: str | None
    protocol_version: str | None
    adapter_name: str
    accepted: bool
    execution_state: ExecutionState
    reason_code: str | None
    source_timestamp: str | None
    received_at: str
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class VehicleAdapter(Protocol):
    """统一车辆适配接口（读 + 门控写）。实现不得绕过 OperationReadiness 与发布门禁。"""

    adapter_name: str

    def get_status(self) -> AdapterResult: ...
    def get_telemetry(self) -> AdapterResult: ...
    def get_capabilities(self) -> AdapterResult: ...
    def get_operation_readiness(self) -> AdapterResult: ...
    def request_scene_load(self, scene_id: str, *, request_id: str) -> AdapterResult: ...
    def get_scene_load_receipt(self, load_id: str) -> AdapterResult: ...
    def submit_mission(self, mission: dict[str, Any], *, request_id: str) -> AdapterResult: ...
    def get_mission_feedback(self, mission_id: str) -> AdapterResult: ...
    def cancel_mission(self, mission_id: str, *, request_id: str) -> AdapterResult: ...
    def send_device_operation(
        self, device: str, operation: str, *, request_id: str
    ) -> AdapterResult: ...
    def get_command_status(self, command_id: str) -> AdapterResult: ...


def _now() -> datetime:
    return datetime.now(UTC)


def freshness(
    observed_at: datetime | None, online_state: str | None, now: datetime | None = None
) -> str:
    """FRESH / STALE / OFFLINE / UNKNOWN。过期数据绝不显示为正常在线。"""
    if online_state == "OFFLINE":
        return "OFFLINE"
    if observed_at is None:
        return "UNKNOWN"
    age = ((now or _now()) - observed_at).total_seconds()
    if age < -1.0:
        return "UNKNOWN"  # 来自未来的时间戳 = 时钟不可信
    if age <= FRESH_S:
        return "FRESH"
    if age <= STALE_S:
        return "STALE"
    return "OFFLINE" if online_state != "ONLINE" else "STALE"


def estop_display(value: bool | None) -> str:
    """急停 NULL 必须显示未知，绝不当作 false。"""
    if value is None:
        return "UNKNOWN"
    return "ACTIVE" if value else "RELEASED"


def message_admissible(
    *,
    expected_vehicle_id: str,
    current_boot_id: str | None,
    last_seq: int | None,
    message: dict[str, Any],
    now: datetime | None = None,
    max_age_s: float = STALE_S,
) -> tuple[bool, str | None]:
    """上行消息准入（错车 / 错 boot / 迟到 / 重复 / 过期）。返回 (接受, 拒绝原因)。"""
    if message.get("vehicle_id") != expected_vehicle_id:
        return False, "WRONG_VEHICLE"
    boot = message.get("boot_id")
    if not boot:
        return False, "BOOT_ID_MISSING"
    if current_boot_id and boot != current_boot_id:
        # 新 boot 只能由 online/boot 会话报文建立；普通遥测携带新 boot = 会话未建立
        if message.get("kind") != "BOOT_SESSION":
            return False, "BOOT_ID_MISMATCH"
        return True, None
    seq = message.get("seq")
    if seq is None:
        return False, "SEQ_MISSING"
    if last_seq is not None and int(seq) <= last_seq:
        return False, "DUPLICATE_OR_LATE_SEQ"
    ts = message.get("source_timestamp")
    if not ts:
        return False, "SOURCE_TIMESTAMP_MISSING"
    observed = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    age = ((now or _now()) - observed).total_seconds()
    if age > max_age_s:
        return False, "MESSAGE_EXPIRED"
    if age < -1.0:
        return False, "SOURCE_TIMESTAMP_IN_FUTURE"
    return True, None


def command_admissible(
    command: dict[str, Any], *, vehicle_id: str, boot_id: str | None, now: datetime | None = None
) -> tuple[bool, str | None]:
    """下行命令合法性（错车 / 错 boot / 过期 / 缺幂等键）。只做判定，不派发。"""
    for key in ("request_id", "command_id", "correlation_id", "idempotency_key"):
        if not command.get(key):
            return False, f"{key.upper()}_MISSING"
    if command.get("vehicle_id") != vehicle_id:
        return False, "WRONG_VEHICLE"
    if not boot_id or command.get("target_boot_id") != boot_id:
        return False, "TARGET_BOOT_ID_MISMATCH"
    expires = command.get("expires_at")
    if not expires:
        return False, "EXPIRES_AT_MISSING"
    if datetime.fromisoformat(str(expires).replace("Z", "+00:00")) <= (now or _now()):
        return False, "COMMAND_EXPIRED"
    return True, None


def retry_decision(lifecycle_status: str, cmd: str) -> str:
    """结果未知时禁止盲目重发运动命令：必须先对账车辆实际状态。"""
    if lifecycle_status in TERMINAL_LIFECYCLE:
        return "NEW_INTENT_REQUIRED"
    if lifecycle_status in UNKNOWN_OUTCOME:
        return "RECONCILE_FIRST" if cmd in MOTION_COMMANDS else "RECONCILE_FIRST_NON_MOTION"
    return "IN_FLIGHT_DO_NOT_RESEND"


def lifecycle_to_execution_state(lifecycle_status: str) -> ExecutionState:
    return {
        "CREATED": "SERVER_ACCEPTED",
        "QUEUED": "SERVER_ACCEPTED",
        "PUBLISHED": "SERVER_ACCEPTED",  # 已发布 ≠ 车端收到
        "ACK_ACCEPTED": "VEHICLE_ACK",
        "EXECUTING": "VEHICLE_EXECUTING",
        "SUCCEEDED": "SUCCEEDED",
        "FAILED": "FAILED",
        "CANCELLED": "FAILED",
        "GATE_REJECTED": "REJECTED",
        "ACK_REJECTED": "REJECTED",
        "ACK_UNSUPPORTED": "REJECTED",
        "EXPIRED": "UNKNOWN",
        "TIMEOUT": "UNKNOWN",
        "PUBLISHED_UNCONFIRMED": "UNKNOWN",
        "NEEDS_REVIEW": "UNKNOWN",
    }.get(lifecycle_status, "UNKNOWN")  # type: ignore[return-value]


class _Base:
    adapter_name = "BASE"
    protocol_version: str | None = None

    def __init__(self, robot: Any, *, readiness: dict[str, Any] | None = None) -> None:
        self.robot = robot
        self.readiness = readiness

    def _result(
        self,
        *,
        accepted: bool,
        state: ExecutionState,
        reason: str | None,
        request_id: str | None = None,
        source_timestamp: datetime | None = None,
        detail: dict[str, Any] | None = None,
    ) -> AdapterResult:
        return AdapterResult(
            request_id=request_id or str(uuid4()),
            correlation_id=str(uuid4()),
            vehicle_id=self.robot.vehicle_id,
            boot_id=self.robot.boot_id,
            protocol_version=self.protocol_version,
            adapter_name=self.adapter_name,
            accepted=accepted,
            execution_state=state,
            reason_code=reason,
            source_timestamp=source_timestamp.isoformat() if source_timestamp else None,
            received_at=_now().isoformat(),
            detail=detail or {},
        )

    # ------------------------------------------------------------------ reads
    def get_status(self) -> AdapterResult:
        r = self.robot
        state = freshness(r.last_seen_at, r.online_state)
        return self._result(
            accepted=True,
            state="SUCCEEDED",
            reason=None,
            source_timestamp=r.last_seen_at,
            detail={
                "online_state": r.online_state,
                "freshness": state,
                "boot_id": r.boot_id,
                "last_seen": r.last_seen_at.isoformat() if r.last_seen_at else None,
                "estop": estop_display(r.estop_active),
                "map_identity": {
                    "map_id": r.current_map_id,
                    "map_version": r.current_map_version,
                    "loaded_scene_version_id": r.loaded_scene_version_id,
                    "loaded_scene_digest": r.loaded_scene_digest,
                },
            },
        )

    def get_telemetry(self) -> AdapterResult:
        return self.get_status()

    def get_capabilities(self) -> AdapterResult:
        return self._result(
            accepted=True,
            state="SUCCEEDED",
            reason=None,
            detail={"source": "app.modules.vehicle_capabilities.vehicle_capabilities"},
        )

    def get_operation_readiness(self) -> AdapterResult:
        if self.readiness is None:
            return self._result(accepted=False, state="UNKNOWN", reason="READINESS_NOT_EVALUATED")
        return self._result(
            accepted=True, state="SUCCEEDED", reason=None, detail={"readiness": self.readiness}
        )

    def get_scene_load_receipt(self, load_id: str) -> AdapterResult:
        return self._result(
            accepted=True,
            state="UNKNOWN",
            reason="SEE_SCENE_LOAD_RECEIPTS",
            detail={"load_id": load_id},
        )

    def get_mission_feedback(self, mission_id: str) -> AdapterResult:
        return self._result(
            accepted=True,
            state="UNKNOWN",
            reason="SEE_TASK_TIMELINE",
            detail={"mission_id": mission_id},
        )

    def get_command_status(self, command_id: str) -> AdapterResult:
        return self._result(
            accepted=True,
            state="UNKNOWN",
            reason="SEE_COMMAND_LIFECYCLE",
            detail={"command_id": command_id},
        )

    # ------------------------------------------------------------------ gated writes
    def _refuse(self, request_id: str, reason: str, **detail: Any) -> AdapterResult:
        return self._result(
            accepted=False, state="REJECTED", reason=reason, request_id=request_id, detail=detail
        )

    def request_scene_load(self, scene_id: str, *, request_id: str) -> AdapterResult:
        raise NotImplementedError

    def submit_mission(self, mission: dict[str, Any], *, request_id: str) -> AdapterResult:
        raise NotImplementedError

    def cancel_mission(self, mission_id: str, *, request_id: str) -> AdapterResult:
        raise NotImplementedError

    def send_device_operation(
        self, device: str, operation: str, *, request_id: str
    ) -> AdapterResult:
        raise NotImplementedError


class RealVehicleAdapter(_Base):
    """真实车辆安全占位：所有 REAL 动作恒 REAL_CONTROL_NOT_AUTHORIZED，零副作用。"""

    adapter_name = "REAL_VEHICLE_PLACEHOLDER"

    def _deny(self, request_id: str, action: str, **detail: Any) -> AdapterResult:
        return self._refuse(
            request_id,
            "REAL_CONTROL_NOT_AUTHORIZED",
            action=action,
            command_created=False,
            outbox_written=False,
            mqtt_published=False,
            ros_called=False,
            **detail,
        )

    def request_scene_load(self, scene_id: str, *, request_id: str) -> AdapterResult:
        return self._deny(request_id, "request_scene_load", scene_id=scene_id)

    def submit_mission(self, mission: dict[str, Any], *, request_id: str) -> AdapterResult:
        return self._deny(request_id, "submit_mission", mission_kind=mission.get("mission_kind"))

    def cancel_mission(self, mission_id: str, *, request_id: str) -> AdapterResult:
        return self._deny(request_id, "cancel_mission", mission_id=mission_id)

    def send_device_operation(
        self, device: str, operation: str, *, request_id: str
    ) -> AdapterResult:
        return self._deny(request_id, "send_device_operation", device=device, operation=operation)


class ProtocolReadAdapter(_Base):
    """既有协议（CANONICAL_MQTT / VEHICLE_AGENT_V1 / ROS_COMPAT / SIM_EXECUTOR）只读投影。

    写方法不在本层派发：返回 ROUTED_TO_EXISTING_PIPELINE_ONLY 并给出既有受门禁保护的端点，
    确保系统中只有一条下行链路（Command → Outbox → dispatcher → 协议适配器）。
    """

    EXISTING_ENDPOINTS = {
        "request_scene_load": "POST /api/v1/scenes/{scene_id}/load (SIM only)",
        "submit_mission": "POST /api/v1/scenes/{scene_id}/sim-missions (SIM_EXECUTOR only)",
        "cancel_mission": "POST /api/v1/scenes/sim-missions/{mission_id}/cancel",
        "send_device_operation": "OperationReadiness：DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED",
    }

    def __init__(
        self, robot: Any, *, protocol: str, readiness: dict[str, Any] | None = None
    ) -> None:
        super().__init__(robot, readiness=readiness)
        self.adapter_name = protocol
        self.protocol_version = {
            "CANONICAL_MQTT": "1.3",
            "VEHICLE_AGENT_V1": "vehicle-agent-v1",
            "ROS_COMPAT": "ros1-compat",
            "SIM_EXECUTOR": "2.1.0-draft.3",
        }.get(protocol)

    def _route(self, request_id: str, action: str, **detail: Any) -> AdapterResult:
        return self._refuse(
            request_id,
            "ROUTED_TO_EXISTING_PIPELINE_ONLY",
            action=action,
            endpoint=self.EXISTING_ENDPOINTS[action],
            command_created=False,
            **detail,
        )

    def request_scene_load(self, scene_id: str, *, request_id: str) -> AdapterResult:
        return self._route(request_id, "request_scene_load", scene_id=scene_id)

    def submit_mission(self, mission: dict[str, Any], *, request_id: str) -> AdapterResult:
        return self._route(request_id, "submit_mission")

    def cancel_mission(self, mission_id: str, *, request_id: str) -> AdapterResult:
        return self._route(request_id, "cancel_mission", mission_id=mission_id)

    def send_device_operation(
        self, device: str, operation: str, *, request_id: str
    ) -> AdapterResult:
        return self._route(request_id, "send_device_operation", device=device, operation=operation)


def adapter_for(robot: Any, *, readiness: dict[str, Any] | None = None) -> _Base:
    """选择适配器：非合成命名空间（真实车辆）一律 RealVehicleAdapter（REAL 恒拒绝）。"""
    if not is_synthetic_namespace(robot.vehicle_id):
        return RealVehicleAdapter(robot, readiness=readiness)
    protocol = robot.agent_protocol or "CANONICAL_MQTT"
    if protocol == "CANONICAL_MQTT" and robot.loaded_scene_version_id is not None:
        protocol = "SIM_EXECUTOR"
    return ProtocolReadAdapter(robot, protocol=protocol, readiness=readiness)


def stale_after(now: datetime | None = None) -> datetime:
    return (now or _now()) - timedelta(seconds=STALE_S)

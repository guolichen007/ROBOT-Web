from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import paho.mqtt.client as mqtt
from app.core.cloud_link import is_cloud_link_enabled
from app.core.config import get_settings
from app.core.events import get_redis, queue_event, queue_redis_delete, queue_redis_set
from app.core.logging import configure_logging
from app.core.metrics import (
    clock_skew,
    command_ack_latency,
    mqtt_duplicate_total,
    mqtt_ingress_rate,
    mqtt_invalid_total,
    mqtt_out_of_order_total,
    mqtt_payload_rejected_total,
    robot_boot_rejected_total,
)
from app.core.serialization import serialize_model
from app.core.service_identity import (
    heartbeat_key,
    in_v1_scope,
    instance_id,
    legacy_heartbeat_owner,
)
from app.db.models import (
    Command,
    FireEvent,
    ManualControlSession,
    Map,
    MapVersion,
    ParkingSlot,
    Robot,
    RobotBootSession,
    RobotCapability,
    RobotConnectionLog,
    RobotDataChannel,
    RobotIntegrationProfile,
    RobotNavigationDiagnostic,
    SensorSample,
    StopOperation,
    Task,
    TaskEvent,
    TelemetrySample,
)
from app.db.session import SessionLocal
from jsonschema import ValidationError
from sqlalchemy import select

from services.protocol import validate_message

settings = get_settings()
configure_logging("mqtt-ingress")
logger = logging.getLogger("mqtt-ingress")

# `message_id` is useful for event idempotency, but retaining every 10 Hz
# location UUID for a day costs ~864k Redis keys per robot. Sequence tracking
# already rejects high-rate duplicates, so keep only a short retry window for
# telemetry and a longer business window for durable events.
DEDUP_TTL_SECONDS = {
    "location": 120,
    "sensor": 120,
    "heartbeat": 120,
    "status": 600,
    "availability": 86400,
    "capabilities": 86400,
    "alarm": 86400,
    "command_ack": 86400,
    "task_status": 86400,
}


def dedup_ttl(message_type: str) -> int:
    return DEDUP_TTL_SECONDS.get(message_type, 600)


redis = get_redis()
BOOT_ESTABLISH_TYPES = {"availability", "heartbeat", "capabilities"}
BASE64_DATA_RE = re.compile(r"^data:(?:image|video)/[^;]+;base64,", re.IGNORECASE)


def increment_mqtt_metric(field: str) -> None:
    redis.hincrby("metrics:mqtt", field, 1)


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def json_depth(value, depth: int = 0) -> int:
    if isinstance(value, dict):
        return max([depth, *(json_depth(item, depth + 1) for item in value.values())])
    if isinstance(value, list):
        return max([depth, *(json_depth(item, depth + 1) for item in value)])
    return depth


def contains_video_payload(value) -> bool:
    if isinstance(value, str):
        return bool(BASE64_DATA_RE.match(value)) or (
            len(value) > 65_536 and "base64" in value[:128].lower()
        )
    if isinstance(value, dict):
        return any(contains_video_payload(item) for item in value.values())
    if isinstance(value, list):
        return any(contains_video_payload(item) for item in value)
    return False


def rate_allowed(vehicle_id: str, message_type: str) -> bool:
    bucket = int(time.time())
    key = f"ratelimit:mqtt:{vehicle_id}:{message_type}:{bucket}"
    count = redis.incr(key)
    if count == 1:
        redis.expire(key, 2)
    limit = (
        settings.mqtt_location_rate_limit_per_second
        if message_type == "location"
        else settings.mqtt_rate_limit_per_second
    )
    return int(count) <= limit


def robot_for(db, vehicle_id: str) -> Robot | None:
    return db.scalar(select(Robot).where(Robot.vehicle_id == vehicle_id))


def accept_boot_session(db, robot: Robot, msg: dict, received: datetime) -> bool:
    boot_id = msg["boot_id"]
    session = db.scalar(
        select(RobotBootSession).where(
            RobotBootSession.robot_id == robot.id, RobotBootSession.boot_id == boot_id
        )
    )
    if robot.boot_id == boot_id:
        if session:
            session.last_seen_at = received
        else:
            db.add(
                RobotBootSession(
                    robot_id=robot.id,
                    boot_id=boot_id,
                    first_seen_at=received,
                    last_seen_at=received,
                )
            )
        return True
    if session and session.ended_at is not None:
        robot_boot_rejected_total.inc()
        increment_mqtt_metric("invalid:ended_boot_session")
        return False
    if msg["type"] not in BOOT_ESTABLISH_TYPES:
        robot_boot_rejected_total.inc()
        increment_mqtt_metric("invalid:boot_not_established")
        return False
    if robot.boot_id:
        current = db.scalar(
            select(RobotBootSession).where(
                RobotBootSession.robot_id == robot.id,
                RobotBootSession.boot_id == robot.boot_id,
            )
        )
        if current and current.ended_at is None:
            current.ended_at = received
        invalidate_old_boot_leases(db, robot, boot_id)
        # R002-R11 A1（规则7）：boot 切换后旧 boot 的 battery/smoke 归一化视图与
        # legacy raw 遥测立即失效；新 boot 尚无样本时不得继续显示旧 boot 数值
        # （视图无 boot 字段，只能随 boot 切换清除；raw battery 若不清除会被
        # 后续无 battery 的 location/status 用 robot.battery 旧值反复复活）。
        raw_latest = redis.get(f"robot:{robot.vehicle_id}:latest")
        if raw_latest:
            try:
                old_latest = json.loads(raw_latest)
            except ValueError:
                old_latest = None
            if isinstance(old_latest, dict):
                cleared = False
                for key in (
                    "battery_view",
                    "smoke_view",
                    "battery",
                    "smoke",
                    "bottom_ir",
                    "top_ir",
                    "top_ir_max",
                    "battery_info",
                    "smog_status",
                    "thermal",
                    "robot_status",
                ):
                    if key in old_latest:
                        old_latest.pop(key)
                        cleared = True
                if cleared:
                    old_latest["boot_id"] = boot_id
                    # 必须即时写回：同一事务内后续 update_online 会重读 latest 并合并写回，
                    # 若走 queue_redis_set（提交时才执行），旧视图会被 update_online 的
                    # 陈旧快照复活（R002-R11 A1 E2E 实测）。
                    redis.set(
                        f"robot:{robot.vehicle_id}:latest",
                        json.dumps(old_latest, ensure_ascii=False),
                    )
        robot.battery = None
        robot.smoke = None
        # WEB-R1C: a reboot voids the confirmed scene load (must be re-loaded + re-confirmed)
        from services.sim_v21 import clear_loaded_scene, interrupt_on_reboot

        # WEB-R4-HF1-3 lock order Robot -> Task (explicit, not via autoflush)
        db.execute(select(Robot.id).where(Robot.id == robot.id).with_for_update())
        clear_loaded_scene(robot)
        # R002 RC1-FIX (Q03/Q07): On trusted boot change, close any non-terminal MappingSession
        # of the old boot and advance context_revision so old session pointers never survive reboot.
        from app.db.models import MappingSession

        old_sessions = db.scalars(
            select(MappingSession).where(
                MappingSession.robot_id == robot.id,
                MappingSession.status.notin_(("REJECTED", "ABORTED", "CLOSED")),
                MappingSession.boot_id != boot_id,
            )
        ).all()
        for old_sess in old_sessions:
            old_sess.status = "CLOSED"
            old_sess.closed_at = received
            old_sess.close_reason = f"BOOT_CHANGED:{boot_id}"
            old_sess.session_revision = int(old_sess.session_revision or 1) + 1
        if robot.current_mapping_session_id or old_sessions:
            robot.current_mapping_session_id = None
            robot.current_map_id = None
            robot.current_map_version = None
            robot.context_revision = int(robot.context_revision or 0) + 1
        # WEB-R4 P0-02: open scene missions of the old session -> NEEDS_REVIEW (never success,
        # never a silent cancel that would free the vehicle for a new motion task)
        interrupt_on_reboot(db, robot, boot_id, received)
    if not session:
        db.add(
            RobotBootSession(
                robot_id=robot.id,
                boot_id=boot_id,
                first_seen_at=received,
                last_seen_at=received,
            )
        )
    robot.boot_id = boot_id
    return True


def invalidate_old_boot_leases(db, robot: Robot, boot_id: str) -> None:
    if robot.boot_id and robot.boot_id != boot_id:
        raw = redis.get(f"manual:lease:{robot.id}")
        if raw:
            lease = json.loads(raw)
            queue_redis_delete(db, f"manual:lease:{robot.id}")
            session = db.scalar(
                select(ManualControlSession).where(
                    ManualControlSession.lease_id == lease["lease_id"]
                )
            )
            if session and session.state == "HELD":
                session.state = "FORCE_RELEASED"
                session.ended_at = datetime.now(UTC)
                session.end_reason = "ROBOT_REBOOT"
        queue_event(
            db,
            "vehicle.rebooted",
            {"vehicle_id": robot.vehicle_id, "old_boot_id": robot.boot_id, "boot_id": boot_id},
        )


def update_online(db, robot: Robot, state: str, message: dict, reason: str | None = None) -> None:
    previous = robot.online_state
    robot.online_state = state
    robot.last_seen_at = datetime.now(UTC)
    # 同步 Redis latest 的 online_state：DB 是权威，Redis 只作缓存投影。
    raw = redis.get(f"robot:{robot.vehicle_id}:latest")
    latest = json.loads(raw) if raw else {"vehicle_id": robot.vehicle_id, "robot_id": robot.id}
    latest["online_state"] = state
    # WEB-HARDWARE-READY-02：boot 切换后投影必须同步刷新，避免旧 boot_id 残留在 latest
    # 与 online_state 冲突（pose 安全仍由 pose_boot_id 独立校验）。
    latest["boot_id"] = message["boot_id"]
    queue_redis_set(db, f"robot:{robot.vehicle_id}:latest", json.dumps(latest, ensure_ascii=False))
    if previous != state:
        db.add(
            RobotConnectionLog(
                robot_id=robot.id, state=state, boot_id=message["boot_id"], reason=reason
            )
        )
        queue_event(
            db,
            f"vehicle.{state.lower()}",
            {"vehicle_id": robot.vehicle_id, "state": state, "reason": reason},
        )


POSE_PROVENANCE_KEYS = (
    "pose_observed_at",
    "pose_received_at",
    "pose_boot_id",
    "pose_source",
    "pose_provider",
    "pose_bridge_received_at",
)

# R1-POSE-01：canonical pose 的 Provider 枚举（与车端 FIREBOT_LOCATION_PROVIDER 一致）。
SUPPORTED_POSE_PROVIDERS = {"amcl_pose", "cartographer_tracked_pose"}


def pose_timestamp_contract(msg: dict) -> tuple[bool, str | None, datetime | None]:
    """Canonical pose 的 Provider/ROS-stamp 合同（R1 P0-1）。

    - provider key 完全不存在：legacy 历史消息，允许 envelope(source_ts) 兼容回退；
      若显式携带 ros_observed_at 但非法，仍 fail-closed（保持历史行为）。
    - provider key 存在：必须是受支持 Provider（amcl_pose / cartographer_tracked_pose），
      且必须提供可解析的 ros_observed_at。缺失值/null/空串/none/未知值/缺 stamp/非法 stamp
      一律拒绝 —— envelope timestamp 绝不冒充 ROS 观测时间；provider=null 不算 legacy。
    返回 (trusted, reject_reason, observed_ts)。
    """
    raw = msg.get("ros_observed_at")
    if "provider" not in msg:
        if raw:
            try:
                return True, None, parse_time(str(raw))
            except (TypeError, ValueError):
                return False, "POSE_ROS_STAMP_INVALID", None
        return True, None, None
    provider = msg.get("provider")
    if not isinstance(provider, str) or provider not in SUPPORTED_POSE_PROVIDERS:
        return False, "POSE_PROVIDER_UNSUPPORTED", None
    if not raw:
        return False, "POSE_ROS_STAMP_MISSING", None
    try:
        observed = parse_time(str(raw))
    except (TypeError, ValueError):
        return False, "POSE_ROS_STAMP_INVALID", None
    return True, None, observed


def handle_location(
    db,
    robot: Robot,
    msg: dict,
    source_ts: datetime,
    received: datetime,
    *,
    estop_unknown: bool = False,
    map_contract_verified: bool = True,
    source_kind: str = "CANONICAL",
) -> None:
    latest_raw = redis.get(f"robot:{robot.vehicle_id}:latest")
    latest = json.loads(latest_raw) if latest_raw else {}
    if estop_unknown:
        # A ROS1 read-only source has no software e-stop topic.  Never retain a
        # stale Mock/canonical false value after the source is switched.
        latest.pop("estop_active", None)
    pose = msg["position"]
    # R1-POSE-01：map 合同未核验路径（diagnostic only）不改历史行为，默认 trusted；
    # 核验路径由 pose_timestamp_contract 覆写。
    pose_trusted = True
    pose_reject_reason: str | None = None
    pose_projection = (
        {
            "position": msg["position"],
            "x": pose["x"],
            "y": pose["y"],
            "theta": pose["theta"],
        }
        if map_contract_verified
        else {"diagnostic_pose": msg["position"]}
    )
    if not map_contract_verified:
        for key in ("position", "x", "y", "theta", *POSE_PROVENANCE_KEYS):
            latest.pop(key, None)
        latest.pop("motion_samples", None)
    else:
        # WEB-R4 P0-03: independent stillness evidence = consecutive samples of one boot on one
        # map (reset on reboot / map change / seq regression; the same frame never counts twice)
        from services.sim_v21 import advance_motion_window, motion_sample

        latest["motion_samples"] = advance_motion_window(
            latest.get("motion_samples"), motion_sample(msg, source_ts, received)
        )
        # WEB-R2: pose-specific provenance. server_received_at / source_timestamp are shared by
        # sensor / odom / status samples and say nothing about how old the POSE is; teach and
        # the console map read only these keys (observation time, receive time, boot session).
        # WEB-HARDWARE-READY-02 P-05/P-06：edge 显式携带 ros_observed_at/bridge_received_at 时
        # 必须采用——envelope timestamp 绝不冒充 ROS stamp；显式携带但非法 → fail-closed
        # 丢弃可信 pose 投影（绝不回退 envelope 冒充观测时间）。
        # WEB-HARDWARE-READY-02 R1 P0-1（R1-POSE-01）：provider key 存在 → 新合同。
        # 缺失值/null/空串/none/未知 provider、缺 ROS stamp、非法 stamp 一律 fail-closed：
        # 清除旧可信 pose 投影、provenance 与 motion samples，使 pose_quality 不可能继续
        # 判 LIVE（envelope timestamp 绝不冒充 ROS 观测时间）；诊断字段可保留。
        pose_trusted, pose_reject_reason, observed_ts = pose_timestamp_contract(msg)
        bridge_received = None
        if msg.get("bridge_received_at"):
            try:
                bridge_received = parse_time(str(msg["bridge_received_at"]))
            except (TypeError, ValueError):
                bridge_received = None
        if not pose_trusted:
            for key in ("position", "x", "y", "theta", *POSE_PROVENANCE_KEYS):
                latest.pop(key, None)
            latest.pop("motion_samples", None)
            pose_projection = {"diagnostic_pose": msg["position"]}
            latest["pose_reject_reason"] = pose_reject_reason
        else:
            latest.pop("pose_reject_reason", None)
            provider = msg.get("provider")
            provenance = {
                "pose_observed_at": (observed_ts or source_ts).isoformat(),
                "pose_received_at": received.isoformat(),
                "pose_boot_id": msg["boot_id"],
                "pose_source": (
                    f"{source_kind}:{provider}" if provider else f"{source_kind}:location"
                ),
            }
            if provider:
                provenance["pose_provider"] = provider
            if bridge_received is not None:
                provenance["pose_bridge_received_at"] = bridge_received.isoformat()
            pose_projection.update(provenance)
    latest.update(
        {
            "vehicle_id": robot.vehicle_id,
            "robot_id": robot.id,
            "online_state": robot.online_state,
            **pose_projection,
            "linear": msg.get("linear_speed"),
            "angular": msg.get("angular_speed"),
            "linear_speed": msg.get("linear_speed"),
            "angular_speed": msg.get("angular_speed"),
            "battery": msg.get("battery", robot.battery),
            "site_code": msg["site_code"],
            "map_code": msg["map_code"],
            "map_version": msg["map_version"],
            "map_checksum": msg.get("map_checksum"),
            "frame_id": msg["frame_id"],
            "parking_slot_code": msg.get("parking_slot_code"),
            "localization_status": (
                msg.get("localization_status", "UNKNOWN")
                if map_contract_verified
                else "DEGRADED_MAP_UNVERIFIED"
            ),
            "map_contract_verified": map_contract_verified,
            "boot_id": msg["boot_id"],
            "seq": msg["seq"],
            "source_timestamp": source_ts.isoformat(),
            "server_received_at": received.isoformat(),
        }
    )
    if msg.get("battery") is not None:
        # R1-TEL-01：location 内的 legacy battery 同样进入归一化 view（typed 优先不覆盖）
        update_battery_view_legacy(latest, float(msg["battery"]), received)
        robot.battery = float(msg["battery"])
    queue_redis_set(db, f"robot:{robot.vehicle_id}:latest", json.dumps(latest, ensure_ascii=False))
    robot.current_map_version = msg["map_version"]
    if settings.firebot_deployment_env == "SIM":
        # WEB-R1C: retry platform-side success confirmation with this fresh sample
        from services.sim_v21 import confirm_pending, settle_pending_terminal

        redis.set(f"robot:{robot.vehicle_id}:latest", json.dumps(latest, ensure_ascii=False))
        # WEB-R4-HF1-3 lock order Robot -> Task (explicit, not via autoflush)
        db.execute(select(Robot.id).where(Robot.id == robot.id).with_for_update())
        confirm_pending(db, robot, received)
        # WEB-R4-HF1-2: a terminal claim ends the mission once the platform sees stillness
        settle_pending_terminal(db, robot, received)
    reported_map = db.scalar(
        select(Map).where(Map.site_id == robot.site_id, Map.code == msg["map_code"])
    )
    robot.current_map_id = reported_map.id if reported_map else None
    if redis.set(f"downsample:location:{robot.id}", "1", ex=1, nx=True):
        db.add(
            TelemetrySample(
                robot_id=robot.id,
                source_timestamp=source_ts,
                server_received_at=received,
                x=pose["x"] if pose_trusted else None,
                y=pose["y"] if pose_trusted else None,
                theta=pose["theta"] if pose_trusted else None,
                linear_speed=msg.get("linear_speed"),
                angular_speed=msg.get("angular_speed"),
                battery=msg.get("battery", robot.battery),
                localization_status=msg.get("localization_status", "UNKNOWN"),
                map_version=msg["map_version"],
                boot_id=msg["boot_id"],
                seq=msg["seq"],
            )
        )
    queue_event(db, "vehicle.location", latest)


def _get_or_create_data_channel(db, robot: Robot, channel_name: str) -> RobotDataChannel:
    """Lookup RobotDataChannel across pending session objects and DB to prevent duplicate INSERTs
    when one sensor packet touches the same channel twice (e.g., smoke + smog_status)."""
    for pending in getattr(db, "new", ()):
        if (
            isinstance(pending, RobotDataChannel)
            and pending.robot_id == robot.id
            and pending.channel == channel_name
        ):
            return pending
    channel = db.scalar(
        select(RobotDataChannel).where(
            RobotDataChannel.robot_id == robot.id,
            RobotDataChannel.channel == channel_name,
        )
    )
    if not channel:
        channel = RobotDataChannel(robot_id=robot.id, channel=channel_name)
        db.add(channel)
        if hasattr(db, "flush"):
            db.flush()
    return channel


def touch_field_channel(
    db, robot: Robot, channel_name: str, source_ts: datetime, received: datetime, source_kind: str
) -> dict:
    """字段级 channel：仅当消息确实包含该字段时才 touch/update。

    battery / smoke 的 freshness 独立于 heartbeat / availability / status 其它字段；
    心跳或 status 不含 battery 时绝不刷新 battery.last_received_at。
    返回一个用于 realtime event 的最小投影（不含 DB/Redis 业务投影）。
    """
    channel = _get_or_create_data_channel(db, robot, channel_name)
    channel.support_state = "CONNECTED"
    channel.quality = "GOOD"
    channel.source_kind = source_kind
    channel.last_source_timestamp = source_ts
    channel.last_received_at = received
    return {
        "channel": channel_name,
        "support_state": "CONNECTED",
        "quality": "GOOD",
        "source_kind": source_kind,
        "last_source_timestamp": source_ts.isoformat(),
        "last_received_at": received.isoformat(),
    }


def handle_status(
    db, robot: Robot, msg: dict, source_ts: datetime, received: datetime, source_kind: str
) -> None:
    """Update robot snapshot from a status message.

    v1.3 allows partial status (only the fields the vehicle really has), so
    missing fields are left untouched / NULL instead of being fabricated.
    """
    channel_delta: dict = {}
    if "mode" in msg:
        robot.current_mode = msg["mode"]
    if "battery" in msg:
        robot.battery = msg["battery"]
        channel_delta["battery"] = touch_field_channel(
            db, robot, "battery", source_ts, received, source_kind
        )
    if "estop_active" in msg:
        robot.estop_active = bool(msg["estop_active"])
        # 字段级通道新鲜度：estop 数据在持续流动时，其通道必须与字段同刷新；
        # 否则通道按 last_received_at 衰减为 NOT_CONNECTED，控制台对急停状态
        # fail-closed 锁定运动（DEF：estop 通道与字段数据脱钩）。
        channel_delta["estop"] = touch_field_channel(
            db, robot, "estop", source_ts, received, source_kind
        )
    if "active_task_id" in msg:
        robot.current_task_id = msg.get("active_task_id")
    raw = redis.get(f"robot:{robot.vehicle_id}:latest")
    latest = json.loads(raw) if raw else {"vehicle_id": robot.vehicle_id, "robot_id": robot.id}
    updates: dict = {}
    if "mode" in msg:
        updates["mode"] = robot.current_mode
    if "battery" in msg:
        updates["battery"] = robot.battery
    if "estop_active" in msg:
        updates["estop_active"] = robot.estop_active
    if "active_task_id" in msg:
        updates["active_task_id"] = robot.current_task_id
    latest.update(updates)
    # R1-TEL-01：legacy battery 写入归一化 view（typed 仍新鲜时不覆盖）
    if "battery" in msg:
        update_battery_view_legacy(latest, robot.battery, received)
    # Redis latest 保持业务值投影合同；data_channels 只进 realtime event，不进 Redis latest
    queue_redis_set(db, f"robot:{robot.vehicle_id}:latest", json.dumps(latest, ensure_ascii=False))
    event_payload = dict(latest)
    if channel_delta:
        event_payload["data_channels"] = channel_delta
    queue_event(db, "vehicle.status", event_payload)


def touch_sample_channel(
    db,
    robot: Robot,
    channel_name: str,
    sample: dict,
    source_ts: datetime,
    received: datetime,
    source_kind: str,
) -> dict:
    """typed 结构化样本的字段通道新鲜度。

    sample 含 "source_stamp" 键时以样本值为准：显式 None（BatteryInfo/Float32 无 Header）
    即 last_source_timestamp=None —— 绝不伪造 source stamp。
    """
    channel = _get_or_create_data_channel(db, robot, channel_name)
    channel.support_state = "CONNECTED"
    channel.quality = "GOOD"
    channel.source_kind = source_kind
    if isinstance(sample, dict) and "source_stamp" in sample:
        value = sample.get("source_stamp")
        channel.last_source_timestamp = parse_time(value) if value else None
    else:
        channel.last_source_timestamp = source_ts
    channel.last_received_at = received
    return {
        "channel": channel_name,
        "support_state": "CONNECTED",
        "quality": "GOOD",
        "source_kind": source_kind,
        "last_source_timestamp": (
            channel.last_source_timestamp.isoformat() if channel.last_source_timestamp else None
        ),
        "last_received_at": received.isoformat(),
    }


# R1-TEL-01：battery/smoke 单一数据源归一化投影。
# 每 channel 一条权威 view：{value, source, detail, sample_received_at, view_received_at}。
# typed 样本新鲜时 typed 优先（主值与详情同一条样本，绝不新旧混样）；
# typed 过期后 legacy 才接管（旧结构化 detail 一并丢弃）。
TYPED_VIEW_PRIORITY_MAX_AGE_S = 30.0
BATTERY_DETAIL_KEYS = (
    "battery_voltage",
    "battery_current",
    "battery_temperature",
    "battery_capacity",
    "battery_charge_state",
    "battery_cycle_count",
)
SMOKE_DETAIL_KEYS = ("raw_value", "alarm")


def _view_age_s(view: dict, received: datetime) -> float:
    raw = view.get("view_received_at")
    if not raw:
        return float("inf")
    try:
        return (received - parse_time(str(raw))).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def update_battery_view_typed(latest: dict, typed: dict, received: datetime) -> None:
    latest["battery_view"] = {
        "value": typed.get("battery_percentage"),
        "source": "typed",
        "detail": {key: typed.get(key) for key in BATTERY_DETAIL_KEYS},
        "sample_received_at": typed.get("received_at"),
        "view_received_at": received.isoformat(),
    }


def update_battery_view_legacy(latest: dict, value: float | None, received: datetime) -> None:
    view = latest.get("battery_view")
    if (
        isinstance(view, dict)
        and view.get("source") == "typed"
        and _view_age_s(view, received) <= TYPED_VIEW_PRIORITY_MAX_AGE_S
    ):
        return  # typed 仍新鲜：legacy 不覆盖（绝不混样）
    latest["battery_view"] = {
        "value": value,
        "source": "legacy",
        "detail": None,
        "sample_received_at": None,
        "view_received_at": received.isoformat(),
    }


def update_smoke_view_typed(latest: dict, typed: dict, received: datetime) -> None:
    latest["smoke_view"] = {
        "value": typed.get("percentage"),
        "source": "typed",
        "detail": {key: typed.get(key) for key in SMOKE_DETAIL_KEYS},
        "sample_received_at": typed.get("received_at"),
        "view_received_at": received.isoformat(),
    }


def update_smoke_view_legacy(latest: dict, value: float | None, received: datetime) -> None:
    view = latest.get("smoke_view")
    if (
        isinstance(view, dict)
        and view.get("source") == "typed"
        and _view_age_s(view, received) <= TYPED_VIEW_PRIORITY_MAX_AGE_S
    ):
        return  # typed 仍新鲜：legacy 不覆盖（绝不混样）
    latest["smoke_view"] = {
        "value": value,
        "source": "legacy",
        "detail": None,
        "sample_received_at": None,
        "view_received_at": received.isoformat(),
    }


def handle_sensor(
    db, robot: Robot, msg: dict, source_ts: datetime, received: datetime, source_kind: str
) -> None:
    """Store a sensor sample.

    v1.3 sensor is capability-driven: ``smoke`` is required, bottom_ir/top_ir_max
    are optional and only present when the vehicle actually has that sensor.
    WEB-HARDWARE-READY-02：typed provider 结构化样本（battery_info/smog_status/thermal/
    robot_status/odom_sample/map_meta/path_meta）随 sensor 上行；每 channel 独立新鲜度。
    """
    smoke = msg.get("smoke")
    bottom_ir = msg.get("bottom_ir")
    top_ir_max = msg.get("top_ir_max")
    channel_delta: dict = {}
    if smoke is not None and msg.get("smog_status") is None:
        channel_delta["smoke"] = touch_field_channel(
            db, robot, "smoke", source_ts, received, source_kind
        )
    structured_channels = (
        ("battery_info", "battery"),
        ("smog_status", "smoke"),
        ("thermal", "thermal"),
        ("robot_status", "robot_status"),
        ("odom_sample", "odom"),
        ("map_meta", "map"),
        ("path_meta", "path"),
    )
    structured: dict = {}
    for key, channel_name in structured_channels:
        sample = msg.get(key)
        if sample is not None:
            structured[key] = sample
            channel_delta[channel_name] = touch_sample_channel(
                db, robot, channel_name, sample, source_ts, received, source_kind
            )
    payload = dict(msg.get("payload") or {})
    payload.update(structured)
    db.add(
        SensorSample(
            robot_id=robot.id,
            source_timestamp=source_ts,
            server_received_at=received,
            smoke=smoke,
            bottom_ir=bottom_ir,
            top_ir_max=top_ir_max,
            payload_json=payload,
            boot_id=msg["boot_id"],
            seq=msg["seq"],
        )
    )
    raw = redis.get(f"robot:{robot.vehicle_id}:latest")
    latest = json.loads(raw) if raw else {"vehicle_id": robot.vehicle_id, "robot_id": robot.id}
    updates: dict = {"server_received_at": received.isoformat()}
    if smoke is not None:
        updates["smoke"] = smoke
    if bottom_ir is not None:
        updates["bottom_ir"] = bottom_ir
    if top_ir_max is not None:
        updates["top_ir"] = top_ir_max
        updates["top_ir_max"] = top_ir_max
    for skey, sval in structured.items():
        if skey == "robot_status" and isinstance(sval, dict):
            # 多上行进程（sensor_uplink + r002_ros_cloud_agent）会分别上报不同子字段，
            # 必须浅合并而不是整块覆盖，避免 5G 信号/电压与障碍物距离互相抹除；
            # 显式传入 None（如障碍清除 path_obstacle_distance=None）会正常覆写清除。
            merged_rs = dict(latest.get("robot_status") or {}) if isinstance(latest.get("robot_status"), dict) else {}
            merged_rs.update(sval)
            updates["robot_status"] = merged_rs
        else:
            updates[skey] = sval
    if isinstance(msg.get("cellular"), dict):
        merged_rs = dict(updates.get("robot_status") or latest.get("robot_status") or {})
        merged_rs.update(msg["cellular"])
        updates["robot_status"] = merged_rs
        updates["cellular"] = msg["cellular"]
    latest.update(updates)
    # R1-TEL-01：battery/smoke 单一数据源 view（typed 优先、legacy 接管、主值详情同样本）
    if "battery_info" in structured:
        update_battery_view_typed(latest, structured["battery_info"], received)
    if "smog_status" in structured:
        update_smoke_view_typed(latest, structured["smog_status"], received)
    if smoke is not None:
        update_smoke_view_legacy(latest, smoke, received)
    # Redis latest 保持业务值投影合同；data_channels 只进 realtime event
    queue_redis_set(db, f"robot:{robot.vehicle_id}:latest", json.dumps(latest, ensure_ascii=False))
    event_payload = dict(latest)
    if channel_delta:
        event_payload["data_channels"] = channel_delta
    queue_event(db, "vehicle.sensor", event_payload)


def process_internal_compat(topic: str, payload: bytes, received: datetime) -> bool:
    expected = topic.rsplit("/", 1)[-1]
    if not topic.startswith("_platform/compat/") or expected not in {
        "compat_availability",
        "compat_map",
        "compat_status",
        "compat_battery",
        "compat_odom",
        "compat_nav_status",
        "compat_nav_result",
    }:
        return False
    try:
        msg = json.loads(payload.decode("utf-8"))
        if msg.get("internal_contract") != "ros-compat-v1":
            raise ValueError("unknown internal contract")
        vehicle_id = msg["vehicle_id"]
        source_ts = parse_time(msg["timestamp"])
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        mqtt_invalid_total.labels(reason="invalid_internal_compat").inc()
        return True
    if expected == "compat_odom":
        # 50 Hz fast path: Redis latest + a bounded 10 Hz replayable delta.
        # SQL integration/capability/channel facts are refreshed separately.
        raw = redis.get(f"robot:{vehicle_id}:latest")
        latest = json.loads(raw) if raw else {"vehicle_id": vehicle_id}
        if (
            latest.get("agent_protocol") == "VEHICLE_AGENT_V1"
            or redis.get(f"vehicle-agent:protocol:{vehicle_id}") == "VEHICLE_AGENT_V1"
        ):
            return True
        latest.update(
            {
                "linear": msg.get("planar_speed"),
                "angular": msg.get("angular_z"),
                "linear_x": msg.get("linear_x"),
                "linear_y": msg.get("linear_y"),
                "angular_z": msg.get("angular_z"),
                "planar_speed": msg.get("planar_speed"),
                "linear_speed": msg.get("planar_speed"),
                "angular_speed": msg.get("angular_z"),
                "source_timestamp": source_ts.isoformat(),
                "server_received_at": received.isoformat(),
                "bridge_boot_id": msg.get("bridge_boot_id"),
                "seq": msg.get("seq"),
            }
        )
        redis.set(f"robot:{vehicle_id}:latest", json.dumps(latest, ensure_ascii=False))
        interval_ms = max(1, int(1000 / settings.ros_compat_ws_max_hz))
        if redis.set(f"ros_compat:ws_gate:{vehicle_id}", "1", px=interval_ms, nx=True):
            from app.core.events import append_event

            append_event("vehicle.odom", latest)
        if not redis.set(
            f"ros_compat:metadata_gate:{vehicle_id}:odom",
            "1",
            ex=settings.ros_compat_metadata_refresh_seconds,
            nx=True,
        ):
            return True
    with SessionLocal.begin() as db:
        robot = robot_for(db, vehicle_id)
        if not robot:
            mqtt_invalid_total.labels(reason="unknown_vehicle").inc()
            return True
        if robot.agent_protocol == "VEHICLE_AGENT_V1":
            return True
        profile = db.get(RobotIntegrationProfile, robot.id)
        if not profile:
            profile = RobotIntegrationProfile(robot_id=robot.id)
            db.add(profile)
        profile.source_kind = "ROS_COMPAT"
        profile.upstream_protocol = "ros-native-compat"
        profile.control_contract_verified = False
        profile.ack_contract_verified = False
        if expected != "compat_map":
            profile.map_contract_verified = False
        profile.bidirectional_bridge_verified = False
        profile.command_path_verified = False
        profile.cmd_vel_arbitration_verified = False
        profile.read_only_reason = "ROS 原生上行已接入；command/ACK 与地图合同尚未现场验证"
        profile.stale_seconds = settings.ros_compat_stale_seconds
        profile.offline_seconds = settings.ros_compat_offline_seconds
        profile.external_id = msg.get("external_id", profile.external_id)
        profile.bridge_boot_id = msg.get("bridge_boot_id", profile.bridge_boot_id)
        profile.last_source_timestamp = source_ts
        profile.last_received_at = received
        sequence_state = dict(profile.compat_sequence_state_json or {})
        sequence_state[expected.removeprefix("compat_")] = {
            "bridge_boot_id": msg.get("bridge_boot_id"),
            "seq": msg.get("seq"),
            "source_timestamp": source_ts.isoformat(),
        }
        profile.compat_sequence_state_json = sequence_state
        raw = redis.get(f"robot:{vehicle_id}:latest")
        robot.estop_active = None
        latest = json.loads(raw) if raw else {"vehicle_id": vehicle_id, "robot_id": robot.id}
        latest.pop("estop_active", None)
        capability = db.get(RobotCapability, robot.id)
        if not capability:
            capability = RobotCapability(
                robot_id=robot.id,
                protocol_version="ros1-readonly",
                supported_commands_json=[],
                sensors_json=[],
                media_json=[],
            )
            db.add(capability)
        capability.protocol_version = "ros1-readonly"
        capability.supported_commands_json = []
        capability.sensors_json = []
        capability.media_json = []
        capability.received_at = received
        channel_name = expected.removeprefix("compat_")
        if expected == "compat_availability":
            state = str(msg["state"]).lower()
            profile.availability_state = state
            accept_boot_session(
                db,
                robot,
                {"boot_id": msg["bridge_boot_id"], "type": "availability"},
                received,
            )
            robot.online_state = "ONLINE" if state == "online" else "OFFLINE"
            robot.last_seen_at = received
            latest["online_state"] = robot.online_state
        elif expected == "compat_map":
            profile.reported_site_code = msg["site_code"]
            profile.reported_map_code = msg["map_code"]
            profile.reported_map_version = msg["map_version"]
            profile.reported_map_checksum = msg["map_checksum"]
            map_row = db.scalar(
                select(Map).where(Map.site_id == robot.site_id, Map.code == msg["map_code"])
            )
            version = (
                db.get(MapVersion, map_row.active_version_id)
                if map_row and map_row.active_version_id
                else None
            )
            profile.map_contract_verified = bool(
                version
                and version.version == msg["map_version"]
                and version.checksum == msg["map_checksum"]
            )
            latest["map_contract_verified"] = profile.map_contract_verified
        elif expected == "compat_status":
            robot.current_mode = str(msg["mode"])
            latest["mode"] = robot.current_mode
            profile.ros_control_mode = msg.get("ros_control_mode")
            latest["ros_control_mode"] = profile.ros_control_mode
        elif expected == "compat_battery":
            robot.battery = float(msg["battery"])
            latest["battery"] = robot.battery
            latest["battery_diagnostics"] = msg.get("diagnostics", {})
        elif expected == "compat_odom":
            latest["linear"] = msg.get("planar_speed")
            latest["angular"] = msg.get("angular_z")
            latest["linear_x"] = msg.get("linear_x")
            latest["linear_y"] = msg.get("linear_y")
            latest["angular_z"] = msg.get("angular_z")
            latest["planar_speed"] = msg.get("planar_speed")
            latest["linear_speed"] = msg.get("planar_speed")
            latest["angular_speed"] = msg.get("angular_z")
        else:
            db.add(
                RobotNavigationDiagnostic(
                    robot_id=robot.id,
                    external_goal_id=msg.get("external_goal_id"),
                    diagnostic_type=expected.removeprefix("compat_"),
                    status=str(msg.get("status", "UNKNOWN")),
                    payload_json=msg.get("payload", {}),
                    source_timestamp=source_ts,
                    server_received_at=received,
                )
            )
        latest["server_received_at"] = received.isoformat()
        latest["source_timestamp"] = source_ts.isoformat()
        queue_redis_set(db, f"robot:{vehicle_id}:latest", json.dumps(latest, ensure_ascii=False))
        channel = db.scalar(
            select(RobotDataChannel).where(
                RobotDataChannel.robot_id == robot.id,
                RobotDataChannel.channel == channel_name,
            )
        )
        if not channel:
            channel = RobotDataChannel(robot_id=robot.id, channel=channel_name)
            db.add(channel)
        channel.support_state = "CONNECTED"
        channel.quality = "GOOD"
        channel.source_kind = "ROS_COMPAT"
        channel.last_source_timestamp = source_ts
        channel.last_received_at = received
        if expected == "compat_battery":
            channel.metadata_json = {"diagnostics": msg.get("diagnostics", {})}
        elif expected in {"compat_nav_status", "compat_nav_result"}:
            channel.metadata_json = {
                "external_goal_id": msg.get("external_goal_id"),
                "diagnostic_only": True,
            }
        for unsupported_channel in (
            "estop",
            "roof_rgb",
            "roof_thermal",
            "bottom_ir_video",
        ):
            unsupported = db.scalar(
                select(RobotDataChannel).where(
                    RobotDataChannel.robot_id == robot.id,
                    RobotDataChannel.channel == unsupported_channel,
                )
            )
            if not unsupported:
                unsupported = RobotDataChannel(robot_id=robot.id, channel=unsupported_channel)
                db.add(unsupported)
            unsupported.support_state = "UNSUPPORTED"
            unsupported.quality = "NOT_AVAILABLE"
            unsupported.source_kind = "ROS_COMPAT"
        for unknown_channel in ("smoke", "top_ir", "bottom_ir"):
            unknown = db.scalar(
                select(RobotDataChannel).where(
                    RobotDataChannel.robot_id == robot.id,
                    RobotDataChannel.channel == unknown_channel,
                )
            )
            if not unknown:
                unknown = RobotDataChannel(robot_id=robot.id, channel=unknown_channel)
                db.add(unknown)
            unknown.support_state = "NOT_CONNECTED"
            unknown.quality = "NOT_AVAILABLE"
            unknown.source_kind = "ROS_COMPAT"
        queue_event(db, f"vehicle.{channel_name}", latest)
    return True


ALARM_TERMINAL_STATES = {"RESOLVED", "CLOSED", "DISMISSED"}


def _resolve_alarm_slot_scoped(
    db, robot: Robot, reported_code: str | None
) -> tuple[ParkingSlot | None, str | None, str | None]:
    """Q08 (05 §1.1.3, AUTH-28): Resolve reported parking_slot_code strictly within the robot's
    current authoritative context (NEVER global ParkingSlot.code lookup!).

    Returns (legacy_parking_slot, scene_slot_uid, active_mapping_session_id).
    Ambiguous or missing context -> (None, None, active_session_id) so event is stored UNMATCHED.
    """
    from app.db.models import MappingSession, SceneParkingSlot

    active_session_id: str | None = None
    if robot.current_mapping_session_id:
        sess = db.get(MappingSession, robot.current_mapping_session_id)
        if (
            sess is not None
            and sess.status not in ("REJECTED", "ABORTED", "CLOSED")
            and sess.robot_id == robot.id
            and sess.site_id == robot.site_id
            and bool(robot.boot_id)
            and sess.boot_id == robot.boot_id
        ):
            active_session_id = sess.id

    if not reported_code:
        return None, None, active_session_id

    # 1. Authoritative V2 loaded scene on current boot
    if robot.loaded_scene_version_id and robot.boot_id and robot.loaded_scene_boot_id == robot.boot_id:
        mv = db.get(MapVersion, robot.loaded_scene_version_id)
        if mv is not None:
            m = db.get(Map, mv.map_id)
            if (
                m is not None
                and m.site_id == robot.site_id
                and (m.robot_id is None or m.robot_id == robot.id)
                and (not m.mapping_session_id or m.mapping_session_id == active_session_id)
            ):
                scene_slots = db.scalars(
                    select(SceneParkingSlot).where(
                        SceneParkingSlot.map_version_id == mv.id,
                        SceneParkingSlot.code == reported_code,
                    )
                ).all()
                scene_uid = scene_slots[0].slot_uid if len(scene_slots) == 1 else None
                legacy_matches = db.scalars(
                    select(ParkingSlot).where(
                        ParkingSlot.map_version_id == mv.id,
                        ParkingSlot.code == reported_code,
                    )
                ).all()
                legacy_slot = legacy_matches[0] if len(legacy_matches) == 1 else None
                return legacy_slot, scene_uid, active_session_id

    # 2. Legacy V1 current_map_id scoped strictly to robot.site_id
    if robot.current_map_id:
        m = db.get(Map, robot.current_map_id)
        if m is not None and m.site_id == robot.site_id:
            if m.active_version_id:
                matches = db.scalars(
                    select(ParkingSlot).where(
                        ParkingSlot.map_version_id == m.active_version_id,
                        ParkingSlot.code == reported_code,
                    )
                ).all()
            else:
                matches = db.scalars(
                    select(ParkingSlot)
                    .join(MapVersion, MapVersion.id == ParkingSlot.map_version_id)
                    .where(MapVersion.map_id == m.id, ParkingSlot.code == reported_code)
                ).all()
            if len(matches) == 1:
                return matches[0], None, active_session_id

    return None, None, active_session_id


def handle_alarm(db, robot: Robot, msg: dict, received: datetime) -> None:
    """车端火警入库（Q08：严格按当前可信上下文匹配车位并冻结归属，禁止全局 ParkingSlot.code 查询）。"""
    by_message = db.scalar(
        select(FireEvent).where(FireEvent.source_message_id == msg["message_id"])
    )
    if by_message:
        return
    reported_code = msg.get("parking_slot_code")
    slot, scene_slot_uid, active_session_id = _resolve_alarm_slot_scoped(db, robot, reported_code)
    if not slot and not scene_slot_uid:
        logger.warning(
            "alarm refers to unknown or ambiguous parking slot in current robot context; stored as UNMATCHED",
            extra={"vehicle_id": robot.vehicle_id, "reported_slot_code": reported_code},
        )
    location_key = (
        slot.id
        if slot
        else (f"SCENE:{scene_slot_uid}" if scene_slot_uid else f"UNMATCHED:{reported_code or '-'}")
    )
    session_scope_key = active_session_id or "NO_SESSION"
    by_event = db.scalar(
        select(FireEvent)
        .where(
            FireEvent.robot_id == robot.id,
            FireEvent.source_event_id == msg.get("event_id"),
            FireEvent.site_id_snapshot == robot.site_id,
            FireEvent.mapping_session_id_snapshot == active_session_id,
            FireEvent.state.not_in(ALARM_TERMINAL_STATES),
        )
        .order_by(FireEvent.last_seen_at.desc())
    )
    fingerprint = hashlib.sha256(
        f"{robot.id}:{robot.site_id}:{session_scope_key}:{location_key}:{msg['fire_type']}".encode()
    ).hexdigest()
    if by_event:
        by_event.last_seen_at = received
        by_event.occurrence_count += 1
        by_event.confidence = msg.get("confidence")
        queue_event(db, "alarm.updated", serialize_model(by_event))
        return
    row = db.scalar(
        select(FireEvent)
        .where(
            FireEvent.fingerprint == fingerprint,
            FireEvent.last_seen_at >= received - timedelta(minutes=5),
            FireEvent.state.not_in(ALARM_TERMINAL_STATES),
        )
        .order_by(FireEvent.last_seen_at.desc())
    )
    if row:
        row.last_seen_at = received
        row.occurrence_count += 1
        row.confidence = msg.get("confidence")
        queue_event(db, "alarm.updated", serialize_model(row))
        return
    sensor_snap = dict(msg.get("sensor_snapshot") or {})
    if scene_slot_uid:
        sensor_snap["scene_slot_uid"] = scene_slot_uid
    row = FireEvent(
        event_code=f"FE-{received:%Y%m%d%H%M%S}-{str(uuid4())[:6]}",
        robot_id=robot.id,
        parking_slot_id=slot.id if slot else None,
        location_state="MATCHED" if slot else "UNMATCHED",
        reported_slot_code=reported_code,
        detection_method="AUTO",
        fire_type=msg["fire_type"],
        confidence=msg.get("confidence"),
        severity=msg["severity"],
        fingerprint=fingerprint,
        source_message_id=msg["message_id"],
        source_event_id=msg["event_id"],
        state="NEW",
        first_seen_at=received,
        last_seen_at=received,
        source_position_json=msg["position"],
        media_snapshot_json=msg.get("media", {}),
        sensor_snapshot_json=sensor_snap,
        site_id_snapshot=robot.site_id,
        mapping_session_id_snapshot=active_session_id,
        attribution_state="FROZEN",
    )
    db.add(row)
    db.flush()
    queue_event(db, "alarm.created", serialize_model(row))


def handle_capabilities(db, robot: Robot, msg: dict, received: datetime) -> None:
    row = db.get(RobotCapability, robot.id)
    values = {
        "protocol_version": msg["protocol_version"],
        "supported_commands_json": msg["supported_commands"],
        "sensors_json": msg["sensors"],
        "media_json": msg["media"],
        "received_at": received,
    }
    if not row:
        row = RobotCapability(robot_id=robot.id, **values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
    queue_event(db, "vehicle.capabilities", {"vehicle_id": robot.vehicle_id, **values})


TERMINAL_COMMAND_STATUSES = frozenset(
    {"SUCCEEDED", "FAILED", "CANCELLED", "ACK_REJECTED", "ACK_UNSUPPORTED", "EXPIRED"}
)
TERMINAL_TASK_STATUSES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
TASK_STATUS_RANK = {
    "CREATED": 0,
    "QUEUED": 1,
    "DISPATCHED": 2,
    "ACCEPTED": 3,
    "EXECUTING": 4,
    "SUCCEEDED": 5,
    "FAILED": 5,
    "CANCELLED": 5,
}


def handle_ack(db, robot: Robot, msg: dict, received: datetime) -> None:
    command = db.scalar(
        select(Command).where(Command.command_id == msg["command_id"], Command.robot_id == robot.id)
    )
    if not command:
        logger.warning(
            "ACK for unknown command",
            extra={"vehicle_id": robot.vehicle_id, "command_id": msg["command_id"]},
        )
        return
    if command.ack_at or command.lifecycle_status in TERMINAL_COMMAND_STATUSES:
        return
    command.ack_at = received
    command.ack_status = msg["status"]
    command.ack_reason = msg.get("reason_code") or msg.get("reason")
    if msg.get("reason") or msg.get("reason_code"):
        command.ack_payload_json = {
            "ack_source": "vehicle",
            "reason_code": msg.get("reason_code"),
            "reason": msg.get("reason"),
        }
    if msg["status"] == "accepted":
        command.lifecycle_status = "ACK_ACCEPTED"
    elif msg["status"] == "unsupported":
        command.lifecycle_status = "ACK_UNSUPPORTED"
        command.terminal_at = received
    else:
        command.lifecycle_status = "ACK_REJECTED"
        command.terminal_at = received
    if command.task_id:
        linked_task = db.get(Task, command.task_id)
        if linked_task and linked_task.robot_id == robot.id and linked_task.status in {"CREATED", "QUEUED"}:
            if msg["status"] == "accepted":
                linked_task.status = "ACCEPTED"
                linked_task.phase = "VEHICLE_ACCEPTED"
                linked_task.accepted_at = received
                db.add(
                    TaskEvent(
                        task_id=linked_task.id,
                        status="ACCEPTED",
                        phase=str(msg.get("reason") or "车端已接收")[:64],
                        progress=float(linked_task.progress or 0),
                    )
                )
            else:
                linked_task.status = "FAILED"
                linked_task.phase = "VEHICLE_REJECTED"
                linked_task.failure_code = msg.get("reason_code")
                linked_task.failure_message = msg.get("reason")
                linked_task.completed_at = received
                db.add(
                    TaskEvent(
                        task_id=linked_task.id,
                        status="FAILED",
                        phase=str(msg.get("reason") or "车端拒绝执行")[:64],
                        progress=float(linked_task.progress or 0),
                    )
                )
            queue_event(db, "task.updated", serialize_model(linked_task))
    if command.published_at:
        command_ack_latency.observe((received - command.published_at).total_seconds())
    queue_event(db, "command.updated", serialize_model(command))


def handle_task_status(db, robot: Robot, msg: dict, received: datetime) -> None:
    task = db.get(Task, msg["task_id"])
    if not task or task.robot_id != robot.id:
        return
    internal_status = {
        "accepted": "ACCEPTED",
        "executing": "EXECUTING",
        "completed": "SUCCEEDED",
        "failed": "FAILED",
        "cancelled": "CANCELLED",
    }[msg["status"]]
    # CTL-P1B (C24): Terminal irreversibility & event_revision monotonicity.
    # Late or conflicting status after terminal is recorded as diagnostic event ONLY, never overwrites.
    params_cur = dict(task.parameters_json or {})
    incoming_rev = msg.get("event_revision")
    last_rev = params_cur.get("last_event_revision")
    if task.status in TERMINAL_TASK_STATUSES:
        db.add(
            TaskEvent(
                task_id=task.id,
                status=task.status,
                phase=f"CONFLICT_IGNORED:{internal_status}",
                progress=task.progress,
                payload_json={"conflict": True, "ignored_msg": msg},
            )
        )
        return
    if incoming_rev is not None and last_rev is not None and int(incoming_rev) <= int(last_rev):
        return
    # Q09: Legacy message without event_revision cannot overwrite a revisioned task
    if incoming_rev is None and last_rev is not None:
        return
    # Q09: Non-terminal status rank monotonicity — even a higher event_revision cannot regress
    # EXECUTING back to ACCEPTED (or any higher rank back to a lower rank).
    cur_rank = TASK_STATUS_RANK.get(task.status, 0)
    new_rank = TASK_STATUS_RANK.get(internal_status, 0)
    if new_rank < cur_rank:
        db.add(
            TaskEvent(
                task_id=task.id,
                status=task.status,
                phase=f"REGRESSION_IGNORED:{internal_status}",
                progress=task.progress,
                payload_json={"regression_ignored": True, "ignored_msg": msg},
            )
        )
        return
    if incoming_rev is not None:
        params_cur["last_event_revision"] = int(incoming_rev)
        task.parameters_json = params_cur
    reported_completed = internal_status == "SUCCEEDED"
    verify_navigation = (
        task.type in ("NAVIGATE_TO_PRESET", "RETURN_DOCK")
        and reported_completed
        and not bool(msg.get("dock_verified") or msg.get("final_pose_verified"))
    )
    if verify_navigation:
        # A vehicle-reported completion is not proof of final pose. The worker
        # requires fresh, well-localized telemetry for consecutive frames.
        task.status = "EXECUTING"
        task.phase = "VERIFYING_FINAL_POSE"
        task.progress = min(float(msg["progress"]), 99.0)
        parameters = dict(task.parameters_json or {})
        parameters["vehicle_completed_reported_at"] = received.isoformat()
        parameters["pose_verification_frames"] = 0
        task.parameters_json = parameters
    else:
        task.status = internal_status
        task.phase = msg["phase"]
        task.progress = msg["progress"]
    if internal_status == "ACCEPTED":
        task.accepted_at = received
    if internal_status == "EXECUTING" and not task.started_at:
        task.started_at = received
    if internal_status in {"SUCCEEDED", "FAILED", "CANCELLED"} and not verify_navigation:
        task.completed_at = received
    task.failure_code = msg.get("failure_code")
    task.failure_message = msg.get("failure_message")
    if msg.get("checkpoint_index") is not None:
        parameters = dict(task.parameters_json or {})
        parameters["live_checkpoint"] = {
            "index": msg.get("checkpoint_index"),
            "total": msg.get("checkpoint_total"),
            "current_slot_code": msg.get("current_slot_code"),
            "next_slot_code": msg.get("next_slot_code"),
        }
        task.parameters_json = parameters
    if msg.get("waypoint_index") is not None or msg.get("target_waypoint_index") is not None:
        parameters = dict(task.parameters_json or {})
        parameters["live_route_cursor"] = {
            "waypoint_index": msg.get("waypoint_index"),
            "waypoint_total": msg.get("waypoint_total"),
            "target_waypoint_index": msg.get("target_waypoint_index"),
            "last_completed_waypoint_index": msg.get("last_completed_waypoint_index"),
        }
        task.parameters_json = parameters

    # Interrupted missions become resumable; a completed return consumes them.
    parameters = dict(task.parameters_json or {})
    if (
        internal_status == "CANCELLED"
        and task.type == "PATROL"
        and parameters.get("live_route_cursor")
    ):
        # 人工停止（stop-operation 针对该任务）取消的巡检不得自动变为可续跑：
        # 区分合法中断（障碍/急停等，无 stop 操作记录）与故意停止。故意停止后必须
        # 返回等待区再发起（PATROL_START_REQUIRES_WAITING_AREA），否则旧取消会残留
        # 可续跑上下文、污染后续巡检资格（operationContext/PATROL_RESUME_REQUIRED 误锁）。
        stopped_by_operation = db.scalar(
            select(StopOperation.id).where(StopOperation.task_id == task.id).limit(1)
        )
        if stopped_by_operation is None:
            parameters["resume_state"] = "AVAILABLE"
            task.parameters_json = parameters
    elif internal_status == "CANCELLED" and task.type == "RETURN_DOCK":
        # A stopped return is resumable: the next return re-plans from the
        # current pose, no route cursor required.
        parameters["resume_state"] = "AVAILABLE"
        task.parameters_json = parameters
    elif internal_status == "SUCCEEDED" and task.type == "RETURN_DOCK":
        task.parameters_json = parameters
        previous = db.scalar(
            select(Task)
            .where(
                Task.robot_id == task.robot_id,
                Task.type == "PATROL",
                Task.status == "CANCELLED",
            )
            .order_by(Task.created_at.desc())
        )
        if previous:
            prev_params = dict(previous.parameters_json or {})
            if prev_params.get("resume_state") == "AVAILABLE":
                prev_params["resume_state"] = "CONSUMED_BY_RETURN"
                previous.parameters_json = prev_params
    db.add(
        TaskEvent(
            task_id=task.id,
            status=task.status,
            phase=task.phase,
            progress=task.progress,
            payload_json=msg,
        )
    )
    # task_status advances the initiating business command only. A later
    # stop_motion/cancel_task sharing task_id has its own ACK lifecycle and
    # must never be overwritten with the task terminal status.
    # Q09: Prefer explicit initiating_command_id (task parameter or msg.command_id) before fallback
    init_cmd_id = params_cur.get("initiating_command_id") or msg.get("command_id")
    command = None
    if init_cmd_id:
        command = db.scalar(
            select(Command).where(
                Command.command_id == str(init_cmd_id),
                Command.robot_id == robot.id,
                Command.cmd.in_({"patrol", "extinguish", "return_dock", "navigate_to_preset"}),
            )
        )
    if command is None:
        command = db.scalar(
            select(Command)
            .where(
                Command.task_id == task.id,
                Command.cmd.in_({"patrol", "extinguish", "return_dock"}),
            )
            .order_by(Command.issued_at.desc())
        )
    if command:
        command.lifecycle_status = "EXECUTING" if task.status == "EXECUTING" else task.status
        if task.status in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            command.terminal_at = received
    if task.fire_event_id:
        fire = db.get(FireEvent, task.fire_event_id)
        if fire and (not fire.robot_id or fire.robot_id == robot.id):
            if task.status in {"ACCEPTED", "EXECUTING"}:
                fire.state = "IN_PROGRESS" if task.status == "EXECUTING" else "DISPATCHED"
            elif task.status == "SUCCEEDED":
                # R6-10 (01 §3 & §4): Task completion NEVER auto-resolves FireEvent!
                # Independent sensor verification or authorized human alarm.resolve is required.
                snap = dict(fire.sensor_snapshot_json or {})
                snap["extinguish_task_succeeded"] = {
                    "task_id": task.id,
                    "observed_at": received.isoformat(),
                    "requires_independent_verification": True,
                }
                fire.sensor_snapshot_json = snap
                if fire.state not in {"RESOLVED", "CLOSED", "DISMISSED"}:
                    fire.state = "IN_PROGRESS"
            elif task.status in {"FAILED", "CANCELLED"}:
                if fire.state not in {"RESOLVED", "CLOSED", "DISMISSED"}:
                    fire.state = "CONFIRMED"
            queue_event(db, "alarm.updated", serialize_model(fire))
    queue_event(db, "task.updated", serialize_model(task))


def retained_field_message_droppable(msg_type: str, retain: bool) -> bool:
    """status/sensor 是字段与通道新鲜度载体；retained 副本是旧事实，必须丢弃
    （availability 的 retained LWT offline 保持权威，不在此列）。"""
    return bool(retain) and msg_type in {"status", "sensor"}


def process(topic: str, payload: bytes, *, retain: bool = False) -> None:
    received = datetime.now(UTC)
    if not is_cloud_link_enabled(redis):
        increment_mqtt_metric("paused:cloud_link_disabled")
        return
    if len(payload) > settings.max_mqtt_payload_bytes:
        mqtt_payload_rejected_total.labels(reason="payload_too_large").inc()
        increment_mqtt_metric("invalid:payload_too_large")
        return
    from services.vehicle_agent_ingress import process as process_vehicle_agent

    if process_vehicle_agent(topic, payload, handle_ack):
        return
    if process_internal_compat(topic, payload, received):
        return
    from services.sim_v21 import process as process_sim_v21

    if process_sim_v21(topic, payload):  # WEB-R1C: isolated SIM V2.1 namespace only
        return
    try:
        msg = json.loads(payload.decode("utf-8"))
        if json_depth(msg) > settings.max_json_depth:
            mqtt_payload_rejected_total.labels(reason="json_too_deep").inc()
            increment_mqtt_metric("invalid:json_too_deep")
            return
        if contains_video_payload(msg):
            mqtt_payload_rejected_total.labels(reason="video_payload_forbidden").inc()
            increment_mqtt_metric("invalid:video_payload_forbidden")
            return
        validate_message(msg)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        mqtt_invalid_total.labels(reason=type(exc).__name__).inc()
        increment_mqtt_metric(f"invalid:{type(exc).__name__}")
        logger.warning("invalid MQTT payload")
        return
    if not in_v1_scope(msg["vehicle_id"]):
        increment_mqtt_metric("invalid:out_of_scope")
        return
    expected = topic.rsplit("/", 1)[-1]
    source_kind = "ROS_COMPAT" if topic.startswith("_platform/compat/") else "CANONICAL_MQTT"
    if msg["type"] != expected:
        mqtt_invalid_total.labels(reason="topic_type_mismatch").inc()
        increment_mqtt_metric("invalid:topic_type_mismatch")
        return
    if retained_field_message_droppable(msg["type"], retain):
        # G1-P2-L0 A：retained 旧数据不是当前事实——status/sensor 为字段/通道新鲜度载体，
        # 不得以 retained 副本刷新 estop/battery/smoke 通道，也不得覆盖当前字段值
        # （与 vehicle-agent 内部链路 v1 retained status dropped 同语义）。
        # retained availability（LWT offline）保持权威，由 availability 分支处理。
        mqtt_payload_rejected_total.labels(reason="retained_status_dropped").inc()
        increment_mqtt_metric("invalid:retained_status_dropped")
        logger.warning(
            "v1 retained %s dropped (stale data, vehicle=%s)", msg["type"], msg["vehicle_id"]
        )
        return
    if not rate_allowed(msg["vehicle_id"], msg["type"]):
        mqtt_payload_rejected_total.labels(reason="rate_limit").inc()
        increment_mqtt_metric("invalid:rate_limit")
        return
    # availability（尤其 LWT offline）的 message_id 在 bridge 进程生命周期内固定，
    # 不能按 message_id 做长期去重（否则同一 boot 第二次相同 LWT offline 会被丢弃）。
    # 只保留 30s 的 in-flight pending 去重。
    dedup_key = None if msg["type"] == "availability" else f"dedup:message:{msg['message_id']}"
    pending_key = f"dedup:pending:{msg['message_id']}"
    if (dedup_key and redis.exists(dedup_key)) or not redis.set(pending_key, "1", ex=30, nx=True):
        mqtt_duplicate_total.inc()
        increment_mqtt_metric("duplicate")
        return
    last_key = f"seq:{msg['vehicle_id']}:{msg['boot_id']}:{expected}"
    last_seq = redis.get(last_key)
    # availability (online/offline) is not subject to the monotonic seq check:
    # the LWT offline payload is fixed before connect and cannot know the latest
    # seq; use message_id / server receive time for ordering (v1.3 constraint).
    if expected != "availability" and last_seq is not None and msg["seq"] <= int(last_seq):
        mqtt_out_of_order_total.inc()
        increment_mqtt_metric("out_of_order")
        redis.setex(dedup_key, dedup_ttl(msg["type"]), "1")
        redis.delete(pending_key)
        return
    source_ts = parse_time(msg["timestamp"])
    skew_ms = (received - source_ts).total_seconds() * 1000
    clock_skew.observe(abs(skew_ms))
    mqtt_ingress_rate.labels(type=msg["type"]).inc()
    increment_mqtt_metric(f"ingress:{msg['type']}")
    accepted = False
    try:
        with SessionLocal.begin() as db:
            robot = robot_for(db, msg["vehicle_id"])
            if not robot:
                mqtt_invalid_total.labels(reason="unknown_vehicle").inc()
                increment_mqtt_metric("invalid:unknown_vehicle")
            elif robot.agent_protocol == "VEHICLE_AGENT_V1":
                increment_mqtt_metric("invalid:agent_protocol_mismatch")
            elif not accept_boot_session(db, robot, msg, received):
                mqtt_invalid_total.labels(reason="ended_or_unknown_boot").inc()
            else:
                accepted = True
                # The payload stays canonical schema 1.2; provenance is carried by
                # the broker namespace and recorded platform-side, not invented as
                # an extra vehicle field.
                from app.db.models import RobotDataChannel, RobotIntegrationProfile

                profile = db.get(RobotIntegrationProfile, robot.id)
                if source_kind == "ROS_COMPAT" and (
                    not profile or profile.source_kind != source_kind
                ):
                    if not profile:
                        profile = RobotIntegrationProfile(robot_id=robot.id)
                        db.add(profile)
                    profile.source_kind = "ROS_COMPAT"
                    profile.upstream_protocol = "ros-native-compat"
                    profile.control_contract_verified = False
                    profile.ack_contract_verified = False
                    profile.map_contract_verified = False
                    profile.bidirectional_bridge_verified = False
                    profile.command_path_verified = False
                    profile.cmd_vel_arbitration_verified = False
                    profile.read_only_reason = (
                        "ROS 原生上行已接入；command/ACK 与地图合同尚未现场验证"
                    )
                    profile.stale_seconds = settings.ros_compat_stale_seconds
                    profile.offline_seconds = settings.ros_compat_offline_seconds
                if source_kind == "ROS_COMPAT":
                    robot.estop_active = None
                    capability = db.get(RobotCapability, robot.id)
                    if not capability:
                        capability = RobotCapability(
                            robot_id=robot.id,
                            protocol_version="ros1-readonly",
                            supported_commands_json=[],
                            sensors_json=[],
                            media_json=[],
                        )
                        db.add(capability)
                    capability.protocol_version = "ros1-readonly"
                    capability.supported_commands_json = []
                    capability.sensors_json = []
                    capability.media_json = []
                    capability.received_at = received
                channel_name = (
                    "pose"
                    if source_kind == "ROS_COMPAT" and msg["type"] == "location"
                    else msg["type"]
                )
                channel = db.scalar(
                    select(RobotDataChannel).where(
                        RobotDataChannel.robot_id == robot.id,
                        RobotDataChannel.channel == channel_name,
                    )
                )
                if not channel:
                    channel = RobotDataChannel(robot_id=robot.id, channel=channel_name)
                    db.add(channel)
                channel.support_state = "CONNECTED"
                channel.quality = "GOOD"
                channel.source_kind = source_kind
                channel.last_source_timestamp = source_ts
                channel.last_received_at = received
                if msg["type"] == "availability" and msg["state"] == "offline":
                    # 离线声明必须把 availability channel 显式置为 NOT_CONNECTED，
                    # 否则 J5-S1 的事件保持型语义会让错误 CONNECTED 长期保留。
                    channel.support_state = "NOT_CONNECTED"
                    update_online(db, robot, "OFFLINE", msg, msg.get("reason"))
                    queue_redis_delete(db, f"heartbeat:{robot.vehicle_id}")
                elif msg["type"] in {"heartbeat", "availability"}:
                    update_online(db, robot, "ONLINE", msg)
                    queue_redis_set(
                        db,
                        f"heartbeat:{robot.vehicle_id}",
                        received.isoformat(),
                        ttl_seconds=settings.robot_offline_seconds,
                    )
                handlers = {
                    "location": lambda: handle_location(
                        db,
                        robot,
                        msg,
                        source_ts,
                        received,
                        estop_unknown=source_kind == "ROS_COMPAT",
                        map_contract_verified=(
                            profile.map_contract_verified if source_kind == "ROS_COMPAT" else True
                        ),
                        source_kind=source_kind,
                    ),
                    "status": lambda: handle_status(
                        db, robot, msg, source_ts, received, source_kind
                    ),
                    "sensor": lambda: handle_sensor(
                        db, robot, msg, source_ts, received, source_kind
                    ),
                    "alarm": lambda: handle_alarm(db, robot, msg, received),
                    "capabilities": lambda: handle_capabilities(db, robot, msg, received),
                    "command_ack": lambda: handle_ack(db, robot, msg, received),
                    "task_status": lambda: handle_task_status(db, robot, msg, received),
                }
                if msg["type"] in handlers:
                    handlers[msg["type"]]()
    except Exception:
        redis.delete(pending_key)
        logger.exception("MQTT database transaction failed; message remains retryable")
        return
    if dedup_key:
        redis.setex(dedup_key, dedup_ttl(msg["type"]), "1")
    if accepted:
        redis.setex(last_key, 86400, msg["seq"])
    redis.delete(pending_key)


def sweep_stale_v1_robots() -> None:
    """G1-P2-RC1 P0-5：V1 车辆在 offline_seconds 内无任何上行（含旧 retained online
    在真实设备离线后被恢复的场景）必须退化为 OFFLINE，不得保留虚假 ONLINE。"""
    from app.db.models import Robot
    from app.db.session import SessionLocal

    threshold = datetime.now(UTC) - timedelta(seconds=settings.vehicle_agent_v1_offline_seconds)
    with SessionLocal() as db:
        stale = db.scalars(
            select(Robot)
            .where(
                Robot.agent_protocol == "VEHICLE_AGENT_V1",
                Robot.online_state == "ONLINE",
                Robot.last_seen_at.is_not(None),
                Robot.last_seen_at < threshold,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for robot in stale:
            robot.online_state = "OFFLINE"
            state = dict(robot.agent_state_json or {})
            state["availability"] = "offline"
            robot.agent_state_json = state
            raw = redis.get(f"robot:{robot.vehicle_id}:latest")
            if raw:
                latest = json.loads(raw)
                latest["online_state"] = "OFFLINE"
                queue_redis_set(db, f"robot:{robot.vehicle_id}:latest", json.dumps(latest))
            queue_event(db, "vehicle.offline", {"vehicle_id": robot.vehicle_id})
            logger.warning(
                "v1 robot %s stale -> OFFLINE (last_seen %s)",
                robot.vehicle_id,
                robot.last_seen_at,
            )
        db.commit()


def service_heartbeat(realtime_client, durable_client) -> None:
    last_sweep = 0.0
    while True:
        try:
            # 心跳绑定连接（R2-7）：healthcheck 暴露 unhealthy，恢复靠 paho 有界重连
            if realtime_client.is_connected() and durable_client.is_connected():
                stamp = datetime.now(UTC).isoformat()
                redis.setex(heartbeat_key("mqtt-ingress", instance_id()), 5, stamp)
                # 兼容键只由主实例写入（FIREBOT_LEGACY_HEARTBEAT=1）；专属实例不得
                # 掩盖原实例停机（系统健康读取的是主实例兼容键）。
                if legacy_heartbeat_owner():
                    redis.setex("service:mqtt-ingress:heartbeat", 5, stamp)
            if time.monotonic() - last_sweep >= 5:
                last_sweep = time.monotonic()
                try:
                    sweep_stale_v1_robots()
                except Exception:
                    logger.warning("v1 stale sweep failed", exc_info=True)
        except Exception:
            logger.warning("MQTT ingress heartbeat store unavailable", exc_info=True)
        time.sleep(1)


# R2-6 主题分流：realtime（clean session，高频遥测无离线 backlog）/
# durable（持久会话短时恢复业务事件）。
REALTIME_TOPICS = ("availability", "heartbeat", "capabilities", "location", "status", "sensor", "chassis")
DURABLE_TOPICS = ("alarm", "task_status", "command_ack")
V1_REALTIME_TOPICS = ("status", "telemetry", "availability")
V1_DURABLE_TOPICS = ("ack", "event")
COMPAT_REALTIME_TOPICS = (
    "compat_status",
    "compat_battery",
    "compat_odom",
    "compat_nav_status",
    "compat_nav_result",
)


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code != 0:
        logger.error("MQTT connect failed: %s", reason_code)
        return
    durable = bool(userdata)
    if durable:
        for topic in DURABLE_TOPICS:
            client.subscribe(f"robot/+/{topic}", qos=1)
            client.subscribe(f"_platform/compat/+/{topic}", qos=1)
        for topic in V1_DURABLE_TOPICS:
            client.subscribe(f"_platform/vehicle-agent-v1/+/{topic}", qos=1)
    else:
        for topic in REALTIME_TOPICS:
            client.subscribe(f"robot/+/{topic}", qos=1)
            client.subscribe(f"_platform/compat/+/{topic}", qos=1)
        for topic in V1_REALTIME_TOPICS:
            client.subscribe(f"_platform/vehicle-agent-v1/+/{topic}", qos=1)
        for topic in COMPAT_REALTIME_TOPICS:
            client.subscribe(f"_platform/compat/+/{topic}", qos=1)
    if durable and settings.firebot_deployment_env == "SIM":
        # WEB-R1C: V2.1 SIM namespace; never subscribed in a REAL deployment
        from services.sim_v21 import KINDS, TOPIC_PREFIX

        for kind in KINDS:
            client.subscribe(f"{TOPIC_PREFIX}+/{kind}", qos=1)
    logger.info("MQTT ingress %s connected", "durable" if durable else "realtime")


def handle_chassis_telemetry(vehicle_id: str, payload: bytes) -> bool:
    """Ingest robot/{vehicle_id}/chassis hardware telemetry into Redis + Robot summary (50-vehicle ready)."""
    from services.chassis_edge_bridge.schema import validate_chassis_payload

    try:
        raw = json.loads(payload.decode("utf-8"))
        msg = validate_chassis_payload(raw, vehicle_id)
    except (UnicodeDecodeError, ValueError) as exc:
        logger.warning("invalid chassis telemetry for %s: %s", vehicle_id, exc)
        increment_mqtt_metric("invalid:chassis")
        return False

    now = datetime.now(UTC)
    with SessionLocal() as db:
        robot = robot_for(db, vehicle_id)
        if not robot:
            increment_mqtt_metric("invalid:unknown_vehicle")
            return False
        bat = msg.get("battery") or {}
        if bat.get("percentage") is not None:
            robot.battery = float(bat["percentage"])
        smog = msg.get("smog") or {}
        if smog.get("percentage") is not None and hasattr(robot, "smoke"):
            robot.smoke = float(smog["percentage"])
        if msg.get("chassis_mode") and msg["chassis_mode"] != "UNKNOWN":
            robot.current_mode = msg["chassis_mode"]
        if msg.get("estop_active") is not None:
            robot.estop_active = bool(msg["estop_active"])
        robot.last_seen_at = now
        robot.online_state = "ONLINE"
        msg["server_received_at"] = now.isoformat()
        queue_redis_set(db, f"robot:{vehicle_id}:chassis", json.dumps(msg, ensure_ascii=False), ttl_seconds=300)
        queue_event(db, "vehicle.status", {"vehicle_id": vehicle_id, "chassis_mode": robot.current_mode, "online_state": "ONLINE"})
        db.commit()
    return True


def on_message(client, userdata, message):
    parts = message.topic.split("/")
    if len(parts) == 3 and parts[0] == "robot" and parts[2] == "chassis":
        handle_chassis_telemetry(parts[1], message.payload)
        return
    process(message.topic, message.payload, retain=bool(message.retain))


def make_client(client_id: str, durable: bool) -> mqtt.Client:
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=client_id,
        protocol=mqtt.MQTTv5,
        userdata=durable,
    )
    if settings.mqtt_username:
        client.username_pw_set(settings.mqtt_username, settings.effective_mqtt_password)
    settings.configure_mqtt_client(client)
    client.on_connect = on_connect
    client.on_message = on_message
    return client


def client_main(client, *, durable: bool, clean_start: bool) -> None:
    while True:
        try:
            client.connect(
                settings.mqtt_host,
                settings.mqtt_port,
                keepalive=30,
                clean_start=clean_start,
                properties=settings.mqtt_connect_properties(durable=durable),
            )
            client.loop_forever(retry_first_connection=True)
        except Exception:
            logger.exception("MQTT ingress %s loop failed", "durable" if durable else "realtime")
            time.sleep(3)


def main() -> None:
    # 双 client（R2-6）：realtime 高频遥测 clean session（断线不 backlog、恢复不先回放历史位置）；
    # durable 固定 client id + persistent session（600s）短时恢复
    # command_ack/task_status/alarm/event。
    iid = instance_id()
    realtime = make_client(f"firebot-mqtt-ingress-{iid}-realtime", durable=False)
    durable_client = make_client(f"firebot-mqtt-ingress-{iid}-durable", durable=True)
    threading.Thread(target=service_heartbeat, args=(realtime, durable_client), daemon=True).start()
    threading.Thread(
        target=client_main,
        args=(realtime,),
        kwargs={"durable": False, "clean_start": True},
        daemon=True,
    ).start()
    threading.Thread(
        target=client_main,
        args=(durable_client,),
        kwargs={"durable": True, "clean_start": False},
        daemon=True,
    ).start()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()

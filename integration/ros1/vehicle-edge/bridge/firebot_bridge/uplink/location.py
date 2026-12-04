"""location 消息（canonical pose 上行，严格 fail-closed）。

- 默认 FIREBOT_LOCATION_ENABLED=false：地图身份未明确确认前不发布 location。
- x/y/yaw 缺失或非有限、frame 与配置不符：一律不发布（绝不默认 0 或硬编码 map）。
- localization_status 只来自样本，缺失时 UNKNOWN（绝不默认 OK）。
- ROS 观测时间（ros_stamp_iso）与 bridge 接收时间分离；envelope timestamp 不冒充 ROS stamp。
- provider / provider_session / source_seq 随消息上送，云端按此做来源与序列校验。
"""
from __future__ import annotations

import math

from ..config import Config
from ..protocol import Protocol
from ..state import BridgeState


def _finite(value) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number)


def make_location(proto: Protocol, state: BridgeState, config: Config) -> dict | None:
    # 默认 FIREBOT_LOCATION_ENABLED=false：地图身份未明确确认前不发布 location。
    if not config.location_enabled:
        return None
    loc = state.last_location
    if not loc:
        return None
    pos = loc.get("position")
    if not isinstance(pos, dict):
        return None
    x, y, theta = pos.get("x"), pos.get("y"), pos.get("theta")
    # 缺失 / NaN / Inf 一律不发布——绝不落入「缺省 0」的危险投影。
    if not (_finite(x) and _finite(y) and _finite(theta)):
        return None
    frame_id = loc.get("frame_id")
    # wrong frame 拒绝（期望 frame 可配置，默认 map；绝不把 odom frame 冒充 map frame）。
    if frame_id != config.pose_frame_id:
        return None
    msg = proto.base("location")
    msg.update(
        {
            "position": {"x": float(x), "y": float(y), "theta": float(theta)},
            "site_code": config.site_code,
            "map_code": config.map_code,
            "map_version": config.map_version,
            "map_checksum": config.map_checksum,
            "frame_id": frame_id,
            "localization_status": loc.get("localization_status") or "UNKNOWN",
        }
    )
    if _finite(loc.get("linear")):
        msg["linear_speed"] = float(loc["linear"])
    if _finite(loc.get("angular")):
        msg["angular_speed"] = float(loc["angular"])
    if loc.get("provider"):
        msg["provider"] = loc["provider"]
    if state.location_provider_session:
        msg["provider_session"] = state.location_provider_session
    if loc.get("ros_stamp_iso"):
        # ROS 观测时间（header stamp），与 envelope timestamp 分离
        msg["ros_observed_at"] = loc["ros_stamp_iso"]
    if loc.get("bridge_received_at"):
        msg["bridge_received_at"] = loc["bridge_received_at"]
    if loc.get("source_seq") is not None and int(loc["source_seq"]) > 0:
        msg["source_seq"] = int(loc["source_seq"])
    bat = state.snapshot_telemetry()["battery"]
    if bat is not None:
        msg["battery"] = bat
    return msg

"""WEB-R3 single pose-quality and navigation-map-identity rules.

Used by the console map (GET /scenes/console/{vehicle}), the console status bar (same view),
当前位置示教 (teach_eligibility) and the platform's own VehicleSnapshot (sim_v21), so the four
can never disagree about whether a vehicle position is live.

Navigation-map identity is NOT the business scene version: a scene version changes whenever a
point or route is edited, the navigation map does not. Identity = map_code + map_checksum
(the vehicle's reported nav-map version is informational only).

Pose states:
  LIVE        fresh (receive AND vehicle observation), current boot, localisation OK, frame map,
              x/y/yaw present, identity MATCH
  UNVERIFIED  as LIVE but the map identity is not verified (no registered / reported checksum):
              may be drawn as a marked preview, never as a green live position
  STALE       position known but not fresh / other boot / localisation not OK / future stamp
  OFFLINE     vehicle offline: last position with its timestamp
  UNKNOWN     no position, or position without heading
  HIDDEN      map mismatch, unknown vehicle map, or a frame other than "map": never drawn
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

POSE_FUTURE_TOLERANCE_S = 1.0

# 定位 Provider 显式枚举（与车端 FIREBOT_LOCATION_PROVIDER 一致）。
PROVIDER_CARTOGRAPHER = "cartographer_tracked_pose"
PROVIDER_AMCL = "amcl_pose"


def ts(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def map_identity(latest: dict[str, Any], target: dict[str, Any] | None) -> dict[str, Any]:
    """target = {"map_code", "map_checksum", "scene_version"(info)} or None."""
    vehicle = {
        "map_code": latest.get("map_code"),
        "map_version": latest.get("map_version"),
        "map_checksum": latest.get("map_checksum"),
    }
    out: dict[str, Any] = {"vehicle": vehicle, "scene": target, "state": "UNKNOWN", "reason": None}
    if target is None:
        out["reason"] = "NO_SCENE"
    elif not vehicle["map_code"]:
        out["reason"] = "VEHICLE_MAP_UNKNOWN"
    elif vehicle["map_code"] != target["map_code"]:
        out.update(state="MISMATCH", reason="MAP_CODE_MISMATCH")
    elif not target.get("map_checksum"):
        out.update(state="UNVERIFIED", reason="SCENE_CHECKSUM_NOT_REGISTERED")
    elif not vehicle["map_checksum"]:
        out.update(state="UNVERIFIED", reason="VEHICLE_CHECKSUM_MISSING")
    elif vehicle["map_checksum"] != target["map_checksum"]:
        out.update(state="MISMATCH", reason="MAP_CHECKSUM_MISMATCH")
    else:
        out["state"] = "MATCH"
    return out


def pose_quality(
    robot: Any,
    latest: dict[str, Any],
    identity_state: str,
    *,
    now: datetime,
    stale_s: float,
) -> dict[str, Any]:
    observed = ts(latest.get("pose_observed_at"))
    received = ts(latest.get("pose_received_at"))
    x, y, theta = finite(latest.get("x")), finite(latest.get("y")), finite(latest.get("theta"))
    base: dict[str, Any] = {
        "state": "UNKNOWN",
        "reasons": [],
        "x": None,
        "y": None,
        "theta": None,
        "frame_id": latest.get("frame_id"),
        "observed_at": observed.isoformat() if observed else None,
        "received_at": received.isoformat() if received else None,
        "age_s": round((now - received).total_seconds(), 3) if received else None,
        "observed_age_s": round((now - observed).total_seconds(), 3) if observed else None,
        "boot_id": latest.get("pose_boot_id"),
        "source": latest.get("pose_source"),
        "provider": latest.get("pose_provider"),
        "localization_status": latest.get("localization_status"),
        "identity": identity_state,
    }
    if identity_state == "MISMATCH":
        base.update(state="HIDDEN", reasons=["MAP_MISMATCH"])
        return base
    if x is None or y is None or received is None:
        base["reasons"] = ["POSE_UNKNOWN"]
        return base
    if latest.get("frame_id") != "map":
        base.update(state="HIDDEN", reasons=["POSE_FRAME_NOT_MAP"])
        return base
    if identity_state == "UNKNOWN":
        base.update(state="HIDDEN", reasons=["VEHICLE_MAP_UNKNOWN"])
        return base
    if theta is None:
        base["reasons"] = ["POSE_YAW_MISSING"]
        return base
    base.update(x=x, y=y, theta=theta)
    reasons: list[str] = []
    if robot.online_state != "ONLINE":
        reasons.append(f"ROBOT_{robot.online_state or 'UNKNOWN'}")
    if (now - received).total_seconds() > stale_s:
        reasons.append("POSE_STALE")
    if observed is None:
        reasons.append("POSE_OBSERVED_AT_MISSING")
    elif (now - observed).total_seconds() > stale_s:
        # a freshly RECEIVED sample of an old observation is still old
        reasons.append("POSE_OBSERVATION_STALE")
    future = (received - now).total_seconds() > POSE_FUTURE_TOLERANCE_S or (
        observed is not None and (observed - now).total_seconds() > POSE_FUTURE_TOLERANCE_S
    )
    if future:
        reasons.append("POSE_FROM_FUTURE")
    if robot.boot_id is None or latest.get("pose_boot_id") != robot.boot_id:
        reasons.append("POSE_BOOT_MISMATCH")
    if str(latest.get("localization_status") or "").upper() not in {"OK", "VALID"}:
        reasons.append("LOCALIZATION_NOT_OK")
    if robot.online_state != "ONLINE":
        state = "OFFLINE"
    elif reasons:
        state = "STALE"
    elif identity_state != "MATCH":
        state = "UNVERIFIED"
        reasons.append(f"MAP_{identity_state}")
    else:
        state = "LIVE"
    if state == "LIVE" and latest.get("pose_provider") == PROVIDER_CARTOGRAPHER:
        # Cartographer PoseStamped 无 covariance/独立 quality source：只能 UNVERIFIED，
        # 绝不通过猜测升级为 LIVE。
        state = "UNVERIFIED"
        reasons.append("CARTOGRAPHER_NO_INDEPENDENT_QUALITY")
    base.update(state=state, reasons=reasons)
    return base

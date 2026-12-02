"""Firebot Web V2.1 contract helpers (DRAFT 2.1.0-draft.3, NOT FROZEN).

Pure functions only: no DB, no MQTT, no network. Safe to import from API, workers
and tests. Real wire protocol stays Canonical MQTT 1.3 until an independent review
freezes any extension (see docs/技术合同/web-v2.1/).
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

CONTRACT_VERSION = "2.1.0-draft.3"
CONTRACTS = (
    "VehicleSnapshot",
    "OperationReadiness",
    "SceneManifest",
    "SceneLoadRequest",
    "SceneLoadReceipt",
    "MissionRequest",
    "MissionFeedback",
    "DeviceOperation",
    "AlarmEvent",
    "NavigationDiagnostics",
)
SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "packages"
    / "protocol-schemas"
    / "firebot-v2.1"
    / "firebot-web-v2.1.contracts.schema.json"
)
TERMINAL_MISSION_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "REJECTED"})
# Legal MissionFeedback transitions. Platform-side initial state is DISPATCHED.
# Repeating the same state (progress update) is legal; going back (e.g. EXECUTING->ACCEPTED) is not.
# WEB-R4 P1-02: a queued (DISPATCHED) mission that the executor never started may be confirmed
# CANCELLED directly (the executor states it did not start); before R4 this was ILLEGAL_TRANSITION
# and a cancelled-before-start mission could never end.
MISSION_TRANSITIONS: dict[str, frozenset[str]] = {
    "DISPATCHED": frozenset({"ACCEPTED", "REJECTED", "CANCELLED"}),
    "ACCEPTED": frozenset(
        {"ACCEPTED", "EXECUTING", "WAITING_OBSTACLE", "PAUSED", "FAILED", "CANCELLED"}
    ),
    "EXECUTING": frozenset(
        {"EXECUTING", "WAITING_OBSTACLE", "PAUSED", "SUCCEEDED", "FAILED", "CANCELLED"}
    ),
    "WAITING_OBSTACLE": frozenset(
        {"WAITING_OBSTACLE", "EXECUTING", "PAUSED", "FAILED", "CANCELLED"}
    ),
    "PAUSED": frozenset({"PAUSED", "EXECUTING", "FAILED", "CANCELLED"}),
}
GOAL_REQUIRED_STATES = frozenset({"EXECUTING", "WAITING_OBSTACLE", "SUCCEEDED"})
FEEDBACK_MAX_AGE_S = 10.0
SNAPSHOT_MAX_AGE_S = 5.0
CLOCK_SKEW_S = 2.0
SUCCESS_POSE_MAX_AGE_S = 2.0
DEFAULT_XY_TOL_M = 0.2
DEFAULT_YAW_TOL_RAD = 0.15
# WEB-R4 P0-03 (R002_OPERATION_CONTRACT: 连续 3 帧核验真实终态): platform-side stillness evidence
# = at least 3 independent (strictly increasing seq AND observation time), fresh, valid samples of
# the CURRENT boot on the mission's navigation map, all below the speed thresholds and all observed
# after the vehicle's claim. One sample read twice is one sample.
STATIONARY_MIN_FRAMES = 3
STATIONARY_LINEAR_MPS = 0.01
STATIONARY_ANGULAR_RADPS = 0.01
STATIONARY_WINDOW_MAX_S = 5.0
# WEB-R4-HF1: sampling rules derived from the frozen bridge contract (location <= 10 Hz, i.e. a
# nominal period of >= 100 ms). Independent frames are at least half a nominal period apart (jitter
# tolerance); 3 frames must cover at least two nominal periods minus 10 % jitter (>= 180 ms of
# continuous stillness). These are EVIDENCE-QUALITY rules only — they do not claim anything about
# the vehicle's real braking behaviour, which stays a vehicle-side verification.
LOCATION_MAX_HZ = 10.0
STATIONARY_MIN_INTERVAL_S = 0.5 / LOCATION_MAX_HZ
STATIONARY_MIN_SPAN_S = 2 * 0.9 / LOCATION_MAX_HZ
# server receive time: never before the vehicle observation (beyond clock skew), never in the
# server's future, never delayed beyond the success freshness budget, never out of order
STATIONARY_MAX_LATENCY_S = SUCCESS_POSE_MAX_AGE_S
# Under a freeze only these may still be allowed, per scope. REAL freeze = ALL (incl. software
# e-stop: unauthorised remote e-stop is a remote command too; field e-stop is physical).
FREEZE_EXEMPT: dict[str, frozenset[str]] = {
    "ALL": frozenset(),
    "ALL_EXCEPT_STOP_MOTION": frozenset({"stop_motion", "protective_stop"}),
}
MOTION_ACTIONS = frozenset({"patrol_start", "patrol_resume", "navigate_to_point", "return_home"})
# Business thresholds (display/alarm rules). Smoke threshold only applies when unit verified as ppm.
BATTERY_LOW_PCT = 50.0
TEMPERATURE_HIGH_C = 80.0
SMOKE_HIGH_PPM = 300.0
# R002 DAY06-A6 §A1 — 1 m 右侧作业停车名义契约（OWNER 2026-12-02；废止旧 0.20–0.30 m 设计）。
# 名义值：规划/预览用；实测字段（measured_gap / minimum_verified_gap）一律 null 直到现场证据。
OPERATION_VEHICLE_LENGTH_M = 3.0  # R3 候选假设，非实测
OPERATION_VEHICLE_WIDTH_M = 1.5
OPERATION_NOMINAL_GAP_M = 1.0  # 右侧闭合车身外缘到目标车辆外缘净距
OPERATION_DOOR_DEPTH_M = 0.5  # OWNER 门帘展开；实际机构扫掠待测
OPERATION_PLANNING_XY_TOLERANCE_M = 0.2  # 现 TEB xy（信息展示，不作放宽依据）
OPERATION_PLANNING_YAW_TOLERANCE_RAD = 0.2
OPERATION_BOUNDARY_PARALLEL_TOL_RAD = math.pi / 9  # 20°：平行边界误差模型适用上限


class ContractError(ValueError):
    """Raised for any contract violation; .code is a stable machine code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _reject_constant(name: str) -> Any:
    raise ContractError("NON_FINITE_NUMBER", name)


def strict_loads(text: str | bytes) -> Any:
    """RFC 8259 strict JSON: NaN/Infinity literals rejected, duplicate keys rejected."""

    def no_dupes(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                raise ContractError("DUPLICATE_KEY", key)
            out[key] = value
        return out

    return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=no_dupes)


def _assert_finite(node: Any, path: str = "$") -> None:
    if isinstance(node, float) and not math.isfinite(node):
        raise ContractError("NON_FINITE_NUMBER", path)
    if isinstance(node, dict):
        for key, value in node.items():
            _assert_finite(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _assert_finite(value, f"{path}[{index}]")


@lru_cache(maxsize=1)
def bundle() -> dict[str, Any]:
    return strict_loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@cache
def validator(contract: str) -> Draft202012Validator:
    if contract not in CONTRACTS:
        raise ContractError("UNKNOWN_CONTRACT", contract)
    root = dict(bundle())
    root["$ref"] = f"#/$defs/{contract}"
    Draft202012Validator.check_schema(root)
    return Draft202012Validator(root, format_checker=FormatChecker())


def validate(contract: str, payload: Any) -> None:
    """Schema + finiteness + cross-field semantic rules. Raises ContractError."""
    _assert_finite(payload)
    errors = sorted(validator(contract).iter_errors(payload), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.absolute_path) or "$"
        raise ContractError("SCHEMA_INVALID", f"{where}: {first.message[:300]}")
    semantic = SEMANTIC_RULES.get(contract)
    if semantic:
        semantic(payload)


# ---------------------------------------------------------------- semantic rules


def _ts_order(earlier: str | None, later: str | None, code: str) -> None:
    from datetime import datetime

    if earlier and later and datetime.fromisoformat(later) < datetime.fromisoformat(earlier):
        raise ContractError(code, f"{later} < {earlier}")


DIGEST_ALG_V2 = "scene-digest/2"
_DIGEST_KEYS_V1 = (
    "scene_id",
    "scene_version",
    "nav_map",
    "points",
    "parking_slots",
    "routes",
    "corridors",
)


def scene_digest(manifest: dict[str, Any]) -> str:
    """Canonical digest: sorted keys, no whitespace, UTF-8, over the content subset.

    Versioned (WEB-R2 R2-3): a manifest WITHOUT ``digest_alg`` is a historical scene-digest/1
    document and keeps its original subset (published assets are never rewritten). A manifest
    with ``digest_alg = scene-digest/2`` additionally binds ``route_arrivals`` (per-waypoint
    PASS_THROUGH/STOP), so changing any arrival changes the digest the vehicle must echo."""
    alg = manifest.get("digest_alg")
    keys: tuple[str, ...]
    if alg is None:
        keys = _DIGEST_KEYS_V1
    elif alg == DIGEST_ALG_V2:
        keys = (*_DIGEST_KEYS_V1, "route_arrivals", "digest_alg")
    else:
        raise ContractError("SCENE_DIGEST_ALG_UNKNOWN", str(alg))
    subset = {key: manifest[key] for key in keys}
    canonical = json.dumps(subset, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def split_scene_asset(doc: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Stored scene asset -> (manifest, route_arrivals). scene-digest/1 assets carried the
    arrivals OUTSIDE the digested manifest; scene-digest/2 manifests contain them."""
    if doc.get("digest_alg") == DIGEST_ALG_V2:
        return doc, doc.get("route_arrivals") or {}
    doc = dict(doc)
    arrivals = doc.pop("route_arrivals", None) or {}
    return doc, arrivals


_POLY_EPS = 1e-9


def polygon_ring_issues(poly: list[dict[str, float]], ref: str) -> list[dict[str, str]]:
    """W1 §5.2 parking-slot ring validity, shared by save-time and publish-time validation:
    ≥3 vertices, no duplicate vertices, no self-intersection (proper crossing or collinear
    overlap between non-adjacent edges), non-zero area. Finiteness / coordinate range /
    vertex-count bounds are enforced by the schema / Pydantic before this runs. Data is never
    silently repaired — the first defect found is returned as one issue.
    """
    n = len(poly)
    if n < 3:
        return [{"code": "POLYGON_TOO_FEW_VERTICES", "ref": ref}]

    def pt(i: int) -> tuple[float, float]:
        return (float(poly[i]["x"]), float(poly[i]["y"]))

    for i in range(n):
        for j in range(i + 1, n):
            ax, ay = pt(i)
            bx, by = pt(j)
            if abs(ax - bx) <= _POLY_EPS and abs(ay - by) <= _POLY_EPS:
                return [{"code": "POLYGON_DUPLICATE_VERTEX", "ref": f"{ref}:{i},{j}"}]

    def cross(ax: float, ay: float, bx: float, by: float) -> float:
        return ax * by - ay * bx

    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue  # adjacent edges share an endpoint
            a = pt(i)
            b = pt((i + 1) % n)
            c = pt(j)
            d = pt((j + 1) % n)
            o1 = cross(b[0] - a[0], b[1] - a[1], c[0] - a[0], c[1] - a[1])
            o2 = cross(b[0] - a[0], b[1] - a[1], d[0] - a[0], d[1] - a[1])
            o3 = cross(d[0] - c[0], d[1] - c[1], a[0] - c[0], a[1] - c[1])
            o4 = cross(d[0] - c[0], d[1] - c[1], b[0] - c[0], b[1] - c[1])
            if o1 * o2 < -_POLY_EPS and o3 * o4 < -_POLY_EPS:
                return [{"code": "POLYGON_SELF_INTERSECTION", "ref": ref}]
            if abs(o1) <= _POLY_EPS and abs(o2) <= _POLY_EPS:
                abx, aby = b[0] - a[0], b[1] - a[1]
                len2 = abx * abx + aby * aby
                if len2 > 0:
                    tc = ((c[0] - a[0]) * abx + (c[1] - a[1]) * aby) / len2
                    td = ((d[0] - a[0]) * abx + (d[1] - a[1]) * aby) / len2
                    if max(0.0, min(tc, td)) < min(1.0, max(tc, td)) - _POLY_EPS:
                        return [{"code": "POLYGON_SELF_INTERSECTION", "ref": ref}]

    area = 0.0
    for i in range(n):
        ax, ay = pt(i)
        bx, by = pt((i + 1) % n)
        area += ax * by - bx * ay
    if abs(area) <= _POLY_EPS:
        return [{"code": "POLYGON_ZERO_AREA", "ref": ref}]
    return []


def scene_reference_issues(manifest: dict[str, Any]) -> list[dict[str, str]]:
    """Referential integrity inside ONE scene version (no cross-version refs possible)."""
    issues: list[dict[str, str]] = []

    def dupes(items: list[dict[str, Any]], key: str, code: str) -> set[str]:
        seen: set[str] = set()
        for item in items:
            if item[key] in seen:
                issues.append({"code": code, "ref": str(item[key])})
            seen.add(item[key])
        return seen

    point_ids = dupes(manifest["points"], "point_id", "DUPLICATE_POINT_ID")
    dupes(manifest["points"], "code", "DUPLICATE_POINT_CODE")
    dupes(manifest["parking_slots"], "slot_id", "DUPLICATE_SLOT_ID")
    slot_codes = dupes(manifest["parking_slots"], "code", "DUPLICATE_SLOT_CODE")
    corridor_ids = dupes(manifest["corridors"], "corridor_id", "DUPLICATE_CORRIDOR_ID")
    dupes(manifest["routes"], "route_id", "DUPLICATE_ROUTE_ID")
    dupes(manifest["routes"], "code", "DUPLICATE_ROUTE_CODE")
    for point in manifest["points"]:
        slot = point.get("parking_slot_code")
        if slot and slot not in slot_codes:
            issues.append({"code": "POINT_SLOT_REF_MISSING", "ref": point["code"]})
    for route in manifest["routes"]:
        refs = route["point_refs"]
        for ref in refs:
            if ref not in point_ids:
                issues.append({"code": "ROUTE_POINT_REF_MISSING", "ref": f"{route['code']}:{ref}"})
        for a, b in zip(refs, refs[1:], strict=False):
            if a == b:
                issues.append(
                    {"code": "ROUTE_REPEATED_ADJACENT_POINT", "ref": f"{route['code']}:{a}"}
                )
        for ref in route["corridor_refs"]:
            if ref not in corridor_ids:
                issues.append(
                    {"code": "ROUTE_CORRIDOR_REF_MISSING", "ref": f"{route['code']}:{ref}"}
                )
    # W1 §5.2: publish requires EXACTLY one RETURN_HOME point (0 -> MISSING, >1 -> AMBIGUOUS).
    # Drafts may hold 0/many for repair; admission must never paper over a publish refusal.
    home_points = [p for p in manifest["points"] if p["kind"] == "RETURN_HOME"]
    if manifest["status"] != "DRAFT":
        if len(home_points) == 0:
            issues.append({"code": "RETURN_HOME_POINT_MISSING", "ref": "points"})
        elif len(home_points) > 1:
            issues.append({"code": "RETURN_HOME_POINT_AMBIGUOUS", "ref": "points"})
    for slot in manifest["parking_slots"]:
        issues.extend(polygon_ring_issues(slot["polygon"], slot["code"]))
    for corridor in manifest["corridors"]:
        line = corridor["centerline"]
        for a, b in zip(line, line[1:], strict=False):
            if math.hypot(b["x"] - a["x"], b["y"] - a["y"]) < 1e-3:
                issues.append({"code": "CORRIDOR_ZERO_LENGTH_SEGMENT", "ref": corridor["code"]})
                break
    return issues


def referenced_point_ids(manifest: dict[str, Any]) -> set[str]:
    return {ref for route in manifest["routes"] for ref in route["point_refs"]}


def can_delete_point(manifest: dict[str, Any], point_id: str) -> None:
    """Deleting a point that a route references is refused (反例: 删除被引用点位拒绝)."""
    if manifest["status"] != "DRAFT":
        raise ContractError("SCENE_NOT_DRAFT", manifest["status"])
    if point_id in referenced_point_ids(manifest):
        raise ContractError("POINT_REFERENCED_BY_ROUTE", point_id)


def _route_arrival_issues(manifest: dict[str, Any]) -> list[dict[str, str]]:
    if manifest.get("digest_alg") != DIGEST_ALG_V2:
        return []
    arrivals = manifest.get("route_arrivals") or {}
    issues = []
    routes = {r["route_id"]: r for r in manifest["routes"]}
    for route_id in set(routes) | set(arrivals):
        route = routes.get(route_id)
        values = arrivals.get(route_id)
        if route is None or values is None or len(values) != len(route["point_refs"]):
            issues.append({"code": "ROUTE_ARRIVALS_MISMATCH", "ref": route_id})
        elif values and values[-1] != "STOP":
            issues.append({"code": "ROUTE_FINAL_WAYPOINT_NOT_STOP", "ref": route_id})
    return issues


def _scene_rules(manifest: dict[str, Any]) -> None:
    issues = scene_reference_issues(manifest) + _route_arrival_issues(manifest)
    if manifest["status"] != "DRAFT":
        if issues:
            raise ContractError(
                "SCENE_REFERENCE_INVALID", issues[0]["code"] + ":" + issues[0]["ref"]
            )
        if manifest["digest"] != scene_digest(manifest):
            raise ContractError("SCENE_DIGEST_MISMATCH", "digest != canonical content digest")
        _ts_order(manifest["created_at"], manifest.get("published_at"), "PUBLISHED_BEFORE_CREATED")
    nav = manifest["nav_map"]
    if nav["free_thresh"] >= nav["occupied_thresh"]:
        raise ContractError("NAV_MAP_THRESHOLDS_INVALID", "free_thresh must be < occupied_thresh")


def _readiness_rules(r: dict[str, Any]) -> None:
    _ts_order(r["evaluated_at"], r["valid_until"], "READINESS_VALID_UNTIL_BEFORE_EVALUATED")
    _ts_order(r["based_on_snapshot_at"], r["evaluated_at"], "READINESS_BEFORE_ITS_SNAPSHOT")
    if r["control_frozen"]:
        exempt = FREEZE_EXEMPT[r["freeze_scope"]]
        for name, action in r["actions"].items():
            if action["allowed"] and name not in exempt:
                raise ContractError("FROZEN_BUT_ACTION_ALLOWED", name)
    if r["source"] != "SERVER_OPERATION_READINESS":
        for name in MOTION_ACTIONS:
            if r["actions"].get(name, {}).get("allowed"):
                raise ContractError("LEGACY_READINESS_CANNOT_ALLOW_MOTION", name)
    if r["boot_id"] is None:
        for name, action in r["actions"].items():
            if action["allowed"] and name != "emergency_stop":
                raise ContractError("BOOT_UNKNOWN_BUT_ACTION_ALLOWED", name)


def _scene_load_request_rules(r: dict[str, Any]) -> None:
    _ts_order(r["issued_at"], r["expires_at"], "LOAD_EXPIRES_BEFORE_ISSUED")


def _mission_request_rules(m: dict[str, Any]) -> None:
    _ts_order(m["issued_at"], m["expires_at"], "MISSION_EXPIRES_BEFORE_ISSUED")
    if m.get("resume_of") and m["execution_gen"] < 2:
        raise ContractError("RESUME_REQUIRES_NEW_EXECUTION_GEN", str(m["execution_gen"]))
    snap = m.get("route_snapshot")
    if snap:
        indexes = [w["index"] for w in snap["waypoints"]]
        if indexes != list(range(len(indexes))):
            raise ContractError("ROUTE_SNAPSHOT_INDEX_GAP", str(indexes[:10]))
        if snap["start_index"] >= len(indexes):
            raise ContractError("ROUTE_SNAPSHOT_START_OUT_OF_RANGE", str(snap["start_index"]))


def _mission_feedback_rules(f: dict[str, Any]) -> None:
    total, index = f["waypoint_total"], f["waypoint_index"]
    if index >= total:
        raise ContractError("WAYPOINT_INDEX_OUT_OF_RANGE", f"{index}/{total}")


def _device_rules(d: dict[str, Any]) -> None:
    if d["message"] == "REQUEST":
        _ts_order(d["issued_at"], d["expires_at"], "DEVICE_OP_EXPIRES_BEFORE_ISSUED")
        return
    result = d["result"]
    if result["state"] == "COMPLETED":
        expected = {"OPEN": "OPEN", "CLOSE": "CLOSED"}.get(d["action"])
        if expected and result["position"] != expected:
            raise ContractError("DEVICE_COMPLETED_WITHOUT_LIMIT_CONFIRMATION", result["position"])


def _alarm_rules(a: dict[str, Any]) -> None:
    _ts_order(a["first_seen_at"], a["last_seen_at"], "ALARM_LAST_SEEN_BEFORE_FIRST")
    if a["state"] != "NEW" and not a["handling"]:
        raise ContractError("ALARM_STATE_WITHOUT_HANDLING_RECORD", a["state"])
    m = a.get("measurement")
    if m and m["unit"] == "ppm" and m["threshold"] is not None and m["threshold"] != SMOKE_HIGH_PPM:
        raise ContractError("SMOKE_THRESHOLD_MISMATCH", str(m["threshold"]))


SEMANTIC_RULES = {
    "SceneManifest": _scene_rules,
    "SceneLoadRequest": _scene_load_request_rules,
    "OperationReadiness": _readiness_rules,
    "MissionRequest": _mission_request_rules,
    "MissionFeedback": _mission_feedback_rules,
    "DeviceOperation": _device_rules,
    "AlarmEvent": _alarm_rules,
}


# ---------------------------------------------------------------- state-machine guards


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def apply_feedback(
    task: dict[str, Any],
    feedback: dict[str, Any],
    *,
    now: datetime,
    current_boot_id: str | None,
    max_age_s: float = FEEDBACK_MAX_AGE_S,
) -> tuple[bool, str, dict[str, Any]]:
    """Pure reducer: (accepted, code, next_task). A rejected feedback returns the task unchanged.

    task keys: vehicle_id, environment, mission_id, command_id, execution_gen, boot_id,
               state (DISPATCHED|...), last_seq|None, waypoint_index|None, waypoint_total,
               goal_id|None (goal bound to the current waypoint), expires_at (optional)

    WEB-R4 P0-02: ``current_boot_id`` is the vehicle's CURRENT boot session as the platform knows
    it (required, no default). Feedback whose boot equals the task's boot but is no longer the
    vehicle's current session (the vehicle rebooted) is refused: the old session cannot advance
    or finish anything. Unknown current boot -> refused.
    """
    f = feedback
    if current_boot_id is None:
        return False, "BOOT_UNKNOWN", task
    if f["vehicle_id"] != task["vehicle_id"]:
        return False, "VEHICLE_MISMATCH", task
    if f["environment"] != task["environment"]:
        return False, "ENVIRONMENT_MISMATCH", task
    if f["mission_id"] != task["mission_id"]:
        return False, "MISSION_MISMATCH", task
    if f["command_id"] != task["command_id"]:
        return False, "COMMAND_MISMATCH", task
    if f["boot_id"] != task["boot_id"]:
        return False, "STALE_BOOT_ID", task
    if f["boot_id"] != current_boot_id:
        return False, "BOOT_NOT_CURRENT", task
    if f["execution_gen"] < task["execution_gen"]:
        return False, "STALE_EXECUTION_GEN", task
    if f["execution_gen"] > task["execution_gen"]:
        return False, "UNKNOWN_EXECUTION_GEN", task
    if task["state"] in TERMINAL_MISSION_STATES:
        return False, "TASK_ALREADY_TERMINAL", task
    # WEB-R4 P1-02: a mission nobody accepted before its request expired may not be started later
    # (CANCELLED / REJECTED of a never-started mission stay legal: they end it)
    if (
        task["state"] == "DISPATCHED"
        and task.get("expires_at")
        and f["state"] == "ACCEPTED"
        and now > _ts(task["expires_at"])
    ):
        return False, "MISSION_EXPIRED", task
    observed = _ts(f["observed_at"])
    if (now - observed).total_seconds() > max_age_s:
        return False, "FEEDBACK_TOO_OLD", task
    if (observed - now).total_seconds() > CLOCK_SKEW_S:
        return False, "FEEDBACK_FROM_FUTURE", task
    if task.get("last_seq") is not None and f["seq"] <= task["last_seq"]:
        return False, "STALE_SEQ", task  # covers exact replay of an already-applied message
    if f["waypoint_total"] != task["waypoint_total"]:
        return False, "WAYPOINT_TOTAL_MISMATCH", task
    current_wp = task.get("waypoint_index")
    if current_wp is not None and f["waypoint_index"] < current_wp:
        return False, "WAYPOINT_REGRESSION", task
    if f["waypoint_index"] > (-1 if current_wp is None else current_wp) + 1:
        return False, "WAYPOINT_SKIPPED", task  # pass-through points are still reported in order
    same_wp = current_wp is not None and f["waypoint_index"] == current_wp
    bound = task.get("goal_id") if same_wp else None
    if bound is not None:
        if f.get("goal_id") is None:
            return False, "GOAL_REQUIRED", task
        if f["goal_id"] != bound:
            return False, "STALE_GOAL_ID", task
    if f["state"] in GOAL_REQUIRED_STATES and not f.get("goal_id"):
        return False, "GOAL_REQUIRED", task
    used = list(task.get("goals_used") or [])
    if task.get("goal_id") and task["goal_id"] not in used:
        used.append(task["goal_id"])  # the currently bound goal is always "used"
    if not same_wp and f.get("goal_id") and f["goal_id"] in used:
        return False, "GOAL_REUSED", task  # a new waypoint needs a new nav goal
    if f["state"] == "SUCCEEDED" and f["waypoint_index"] != f["waypoint_total"] - 1:
        return False, "INTERMEDIATE_SUCCEEDED", task
    if f["state"] not in MISSION_TRANSITIONS.get(task["state"], frozenset()):
        return False, "ILLEGAL_TRANSITION", task
    nxt = dict(task)
    nxt.update(
        state=f["state"],
        last_seq=f["seq"],
        waypoint_index=f["waypoint_index"],
        goal_id=f.get("goal_id") or bound,
        goals_used=used + [f["goal_id"]] if f.get("goal_id") and f["goal_id"] not in used else used,
        progress=f["progress"],
        succeeded_reported_at=f["observed_at"] if f["state"] == "SUCCEEDED" else None,
    )
    return True, "OK", nxt


def _angle_diff(a: float, b: float) -> float:
    return abs((a - b + math.pi) % (2 * math.pi) - math.pi)


def stationary_evidence(
    samples: list[dict[str, Any]] | None,
    *,
    boot_id: str | None,
    map_code: str | None,
    map_checksum: str | None,
    since: datetime | None,
    now: datetime,
) -> tuple[bool, str]:
    """WEB-R4 P0-03: continuous stillness proven by >= STATIONARY_MIN_FRAMES independent samples.

    sample keys: seq, boot_id, observed_at, received_at, linear_mps, angular_mps, map_code,
    map_checksum. The LAST ``STATIONARY_MIN_FRAMES`` samples are judged (the producer resets the
    window on reboot, map change or sequence regression, so the list is consecutive)."""
    if not samples or len(samples) < STATIONARY_MIN_FRAMES:
        return False, "STATIONARY_EVIDENCE_INSUFFICIENT"
    window = samples[-STATIONARY_MIN_FRAMES:]
    prev_seq: int | None = None
    prev_at: datetime | None = None
    prev_rx: datetime | None = None
    for sample in window:
        if boot_id is None or sample.get("boot_id") != boot_id:
            return False, "STATIONARY_EVIDENCE_BOOT_MISMATCH"
        if (
            map_code is None
            or map_checksum is None
            or sample.get("map_code") != map_code
            or sample.get("map_checksum") != map_checksum
        ):
            return False, "STATIONARY_EVIDENCE_MAP_MISMATCH"
        seq, at_raw = sample.get("seq"), sample.get("observed_at")
        if not isinstance(seq, int) or not at_raw or not sample.get("received_at"):
            return False, "STATIONARY_EVIDENCE_INVALID"
        at = _ts(at_raw)
        rx = _ts(sample["received_at"])
        if (prev_seq is not None and seq <= prev_seq) or (prev_at is not None and at <= prev_at):
            # the same frame read twice (or an out-of-order frame) is not new evidence
            return False, "STATIONARY_EVIDENCE_NOT_INDEPENDENT"
        if prev_at is not None and (at - prev_at).total_seconds() < STATIONARY_MIN_INTERVAL_S:
            return False, "STATIONARY_EVIDENCE_TOO_DENSE"  # faster than the contract rate
        if (
            (rx - now).total_seconds() > CLOCK_SKEW_S
            or (at - rx).total_seconds() > CLOCK_SKEW_S
            or (rx - at).total_seconds() > STATIONARY_MAX_LATENCY_S
            or (prev_rx is not None and rx < prev_rx)
        ):
            return False, "STATIONARY_EVIDENCE_RECEIVED_INVALID"
        prev_seq, prev_at, prev_rx = seq, at, rx
        linear, angular = sample.get("linear_mps"), sample.get("angular_mps")
        if (
            not isinstance(linear, int | float)
            or not isinstance(angular, int | float)
            or not math.isfinite(linear)
            or not math.isfinite(angular)
        ):
            return False, "STATIONARY_EVIDENCE_INVALID"
        if abs(linear) >= STATIONARY_LINEAR_MPS or abs(angular) >= STATIONARY_ANGULAR_RADPS:
            return False, "NOT_STATIONARY"
        if (at - now).total_seconds() > CLOCK_SKEW_S:
            return False, "MOTION_FROM_FUTURE"
        if since is not None and at < since:
            return False, "MOTION_PREDATES_CLAIM"
    newest, oldest = _ts(window[-1]["observed_at"]), _ts(window[0]["observed_at"])
    if (newest - oldest).total_seconds() < STATIONARY_MIN_SPAN_S:
        return False, "STATIONARY_EVIDENCE_SPAN_TOO_SHORT"
    if (now - newest).total_seconds() > SUCCESS_POSE_MAX_AGE_S:
        return False, "MOTION_STALE"
    if (now - oldest).total_seconds() > STATIONARY_WINDOW_MAX_S:
        return False, "MOTION_STALE"
    return True, "OK"


def confirm_mission_success(
    request: dict[str, Any], task: dict[str, Any], snapshot: dict[str, Any], *, now: datetime
) -> tuple[bool, str]:
    """Platform-side success: the vehicle's SUCCEEDED is a claim. Success requires the last
    must-reach (STOP) waypoint, the platform's own fresh pose within tolerance, measured
    stillness and the same nav map, all observed after the claim."""
    if task["state"] != "SUCCEEDED" or not task.get("succeeded_reported_at"):
        return False, "NOT_REPORTED_SUCCEEDED"
    # R1C-4 #3: the task being confirmed must be THIS request's task (same mission, command,
    # execution generation, vehicle, environment) — a SUCCEEDED of another mission proves nothing
    for key in ("mission_id", "command_id", "execution_gen", "vehicle_id", "environment"):
        if task.get(key) != request.get(key):
            return False, "MISSION_IDENTITY_MISMATCH"
    if request["mission_kind"] == "PATROL":
        waypoints = request["route_snapshot"]["waypoints"]
        last = waypoints[-1]
        if last.get("arrival", "PASS_THROUGH") != "STOP":
            return False, "FINAL_WAYPOINT_NOT_STOP"
        # R1C-4 #4: the vehicle-reported progress must actually be AT the target (last) waypoint
        # of this route snapshot; a task still at an earlier waypoint is not a completed patrol
        if (
            task.get("waypoint_total") != len(waypoints)
            or task.get("waypoint_index") != last["index"]
        ):
            return False, "TARGET_WAYPOINT_NOT_REACHED"
        target, wp = last["pose"], last
    else:
        target, wp = request["target"]["pose"], request["target"]
    if snapshot["vehicle_id"] != request["vehicle_id"] or snapshot["boot_id"] != task["boot_id"]:
        return False, "SNAPSHOT_IDENTITY_MISMATCH"
    if snapshot["link"]["state"] != "ONLINE":
        return False, "LINK_NOT_ONLINE"
    pose, motion = snapshot["pose"], snapshot["motion"]
    if pose["quality"] != "LIVE" or pose["localization"] != "OK" or pose["value"] is None:
        return False, "POSE_NOT_LIVE"
    # WEB-R4 P0-04: navigation-map identity = map_code + map_checksum, frozen in the request.
    # A request without a frozen map_code cannot prove the vehicle stood on the same map.
    if not request.get("nav_map_code"):
        return False, "NAV_MAP_IDENTITY_INCOMPLETE"
    if (
        pose["map_checksum"] != request["nav_map_checksum"]
        or pose["map_code"] != request["nav_map_code"]
    ):
        return False, "NAV_MAP_MISMATCH"
    claim = _ts(task["succeeded_reported_at"])
    observed = _ts(pose["observed_at"])
    # R1C-4 #2: an observation from the future is not evidence (clock fault or forgery)
    if (observed - now).total_seconds() > CLOCK_SKEW_S:
        return False, "POSE_FROM_FUTURE"
    if (now - observed).total_seconds() > SUCCESS_POSE_MAX_AGE_S:
        return False, "POSE_STALE"
    if observed < claim:
        return False, "POSE_PREDATES_CLAIM"
    if motion["quality"] != "LIVE" or motion["stationary"] is not True:
        return False, "NOT_STATIONARY"
    # R1C-4 #1: stillness is evidence only when IT is fresh and observed after the claim —
    # an ancient "stationary" sample must never confirm arrival
    if not motion.get("observed_at"):
        return False, "NOT_STATIONARY"
    moved = _ts(motion["observed_at"])
    if (moved - now).total_seconds() > CLOCK_SKEW_S:
        return False, "MOTION_FROM_FUTURE"
    if (now - moved).total_seconds() > SUCCESS_POSE_MAX_AGE_S:
        return False, "MOTION_STALE"
    if moved < claim:
        return False, "MOTION_PREDATES_CLAIM"
    ok, code = stationary_evidence(
        motion.get("evidence"),
        boot_id=task["boot_id"],
        map_code=request["nav_map_code"],
        map_checksum=request["nav_map_checksum"],
        since=claim,
        now=now,
    )
    if not ok:
        return False, code
    value = pose["value"]
    if math.hypot(value["x"] - target["x"], value["y"] - target["y"]) > wp.get(
        "xy_tolerance_m", DEFAULT_XY_TOL_M
    ):
        return False, "POSITION_OUT_OF_TOLERANCE"
    if _angle_diff(value["yaw"], target["yaw"]) > wp.get("yaw_tolerance_rad", DEFAULT_YAW_TOL_RAD):
        return False, "YAW_OUT_OF_TOLERANCE"
    return True, "OK"


def feedback_applies(
    task: dict[str, Any], feedback: dict[str, Any], *, now: datetime, current_boot_id: str | None
) -> tuple[bool, str]:
    ok, code, _ = apply_feedback(task, feedback, now=now, current_boot_id=current_boot_id)
    return ok, code


def scene_load_confirms(
    manifest: dict[str, Any],
    request: dict[str, Any],
    receipt: dict[str, Any],
    *,
    current_boot_id: str | None,
) -> tuple[bool, str]:
    """A scene becomes a vehicle's executable basis ONLY via a LOADED receipt that answers
    exactly THIS load operation (load_id) on THIS vehicle/environment/boot, inside its window.

    WEB-R2 R2-3: EVERY result (LOADED, REJECTED, FAILED) must first pass the identity, boot,
    load and time checks; only then does the result decide. A REJECTED/FAILED receipt from an
    old boot, for another scene/digest, or stamped outside the load window (e.g. a 2020 clock)
    is refused like any other stale receipt and can never finalise the load request."""
    if manifest["status"] != "PUBLISHED":
        return False, "SCENE_NOT_PUBLISHED"
    if (request["scene_id"], request["scene_version"], request["scene_digest"]) != (
        manifest["scene_id"],
        manifest["scene_version"],
        manifest["digest"],
    ) or request["nav_map_checksum"] != manifest["nav_map"]["map_checksum"]:
        return False, "REQUEST_SCENE_MISMATCH"
    if receipt["load_id"] != request["load_id"]:
        return False, "RECEIPT_LOAD_MISMATCH"
    if receipt["vehicle_id"] != request["vehicle_id"]:
        return False, "RECEIPT_VEHICLE_MISMATCH"
    if receipt["environment"] != request["environment"]:
        return False, "RECEIPT_ENVIRONMENT_MISMATCH"
    if (
        current_boot_id is None
        or receipt["boot_id"] != current_boot_id
        or request["target_boot_id"] != current_boot_id
    ):
        return False, "RECEIPT_STALE_BOOT_ID"
    if (receipt["scene_id"], receipt["scene_version"]) != (
        manifest["scene_id"],
        manifest["scene_version"],
    ):
        return False, "RECEIPT_SCENE_MISMATCH"
    if receipt["scene_digest"] != manifest["digest"]:
        return False, "RECEIPT_DIGEST_MISMATCH"
    if receipt["nav_map_checksum"] != manifest["nav_map"]["map_checksum"]:
        return False, "RECEIPT_NAV_MAP_MISMATCH"
    issued, expires = _ts(request["issued_at"]), _ts(request["expires_at"])
    stamps = ["reported_at"]
    if receipt["result"] == "LOADED" or receipt.get("loaded_at"):
        stamps.append("loaded_at")
    for key in stamps:
        if not receipt.get(key):
            return False, "RECEIPT_OUTSIDE_LOAD_WINDOW"
        at = _ts(receipt[key])
        if at < issued or at > expires:
            return False, "RECEIPT_OUTSIDE_LOAD_WINDOW"
    if receipt["result"] != "LOADED":
        return False, f"RECEIPT_{receipt['result']}"
    return True, "OK"


def apply_scene_receipt(
    vehicle_scene: dict[str, Any],
    manifest: dict[str, Any],
    receipt: dict[str, Any],
    *,
    received_at: datetime,
) -> tuple[bool, str, dict[str, Any]]:
    """vehicle_scene: {current_boot_id, latest_request, state (PENDING|LOADED_CONFIRMED|
    LOAD_REJECTED|EXPIRED), loaded_scene_id/version/digest}. A stale or duplicate receipt
    never overwrites a newer load or an already-final result.

    WEB-R4 P1-01: ``received_at`` is the SERVER receive time (required). The receipt's own
    stamps may lie inside the load window, but a receipt that ARRIVES after the request expired
    answers a request that no longer exists and never confirms (or rejects) anything."""
    latest = vehicle_scene["latest_request"]
    if receipt["load_id"] != latest["load_id"]:
        return False, "RECEIPT_STALE_LOAD", vehicle_scene
    if vehicle_scene["state"] != "PENDING":
        return False, "RECEIPT_ALREADY_FINAL", vehicle_scene
    if (received_at - _ts(latest["expires_at"])).total_seconds() > 0:
        return False, "RECEIPT_RECEIVED_AFTER_EXPIRY", vehicle_scene
    ok, code = scene_load_confirms(
        manifest, latest, receipt, current_boot_id=vehicle_scene["current_boot_id"]
    )
    nxt = dict(vehicle_scene)
    if not ok:
        if code in {"RECEIPT_REJECTED", "RECEIPT_FAILED"}:
            nxt.update(state="LOAD_REJECTED", reason=code)
            return True, code, nxt
        return False, code, vehicle_scene
    nxt.update(
        state="LOADED_CONFIRMED",
        loaded_scene_id=manifest["scene_id"],
        loaded_scene_version=manifest["scene_version"],
        loaded_scene_digest=manifest["digest"],
    )
    return True, "OK", nxt


def mission_admissible(
    manifest: dict[str, Any] | None,
    snapshot: dict[str, Any],
    readiness: dict[str, Any],
    action: str,
    *,
    now: datetime,
    snapshot_max_age_s: float = SNAPSHOT_MAX_AGE_S,
) -> tuple[bool, str]:
    """Server-side admission for a mission. Map CRUD/publish/load is NOT motion authorization:
    the (fresh, unexpired) readiness action must independently be allowed."""
    if manifest is None:
        return False, "SCENE_MISSING"
    if manifest["status"] != "PUBLISHED":
        return False, "SCENE_NOT_ACTIVE"  # ARCHIVED / DRAFT can never back a new mission
    if now >= _ts(readiness["valid_until"]):
        return False, "READINESS_EXPIRED"
    if (_ts(readiness["evaluated_at"]) - now).total_seconds() > CLOCK_SKEW_S:
        return False, "READINESS_FROM_FUTURE"
    if readiness["source"] != "SERVER_OPERATION_READINESS":
        return False, "READINESS_NOT_AUTHORITATIVE"
    if (_ts(snapshot["generated_at"]) - now).total_seconds() > CLOCK_SKEW_S:
        return False, "SNAPSHOT_FROM_FUTURE"
    if (now - _ts(snapshot["generated_at"])).total_seconds() > snapshot_max_age_s:
        return False, "SNAPSHOT_STALE"
    if readiness["based_on_snapshot_at"] != snapshot["generated_at"]:
        return False, "READINESS_NOT_FROM_THIS_SNAPSHOT"
    if (
        readiness["vehicle_id"] != snapshot["vehicle_id"]
        or readiness["environment"] != snapshot["environment"]
        or readiness["boot_id"] != snapshot["boot_id"]
    ):
        return False, "READINESS_SNAPSHOT_MISMATCH"
    if snapshot["boot_id"] is None:
        return False, "BOOT_UNKNOWN"
    if snapshot["link"]["state"] != "ONLINE":
        return False, "LINK_NOT_ONLINE"
    pose = snapshot["pose"]
    if pose["quality"] != "LIVE" or pose["localization"] != "OK":
        return False, "POSE_NOT_LIVE"
    # R1C-4 #5: a freshly generated snapshot may still carry an old pose sample; the pose
    # observation itself must be fresh (same budget as the snapshot) and not from the future
    if not pose.get("observed_at"):
        return False, "POSE_NOT_LIVE"
    pose_at = _ts(pose["observed_at"])
    if (pose_at - now).total_seconds() > CLOCK_SKEW_S:
        return False, "POSE_FROM_FUTURE"
    if (now - pose_at).total_seconds() > snapshot_max_age_s:
        return False, "POSE_STALE"
    if (
        pose["map_checksum"] != manifest["nav_map"]["map_checksum"]
        or pose["map_code"] != manifest["nav_map"]["map_code"]
    ):
        return False, "NAV_MAP_MISMATCH"  # WEB-R4 P0-04: identity = map_code + checksum
    if readiness["control_frozen"]:
        return False, "CONTROL_FROZEN"
    scene = snapshot["scene"]
    if scene["load_state"] != "LOADED_CONFIRMED":
        return False, "SCENE_NOT_LOADED_ON_VEHICLE"
    if (scene["loaded_scene_id"], scene["loaded_scene_version"], scene["loaded_scene_digest"]) != (
        manifest["scene_id"],
        manifest["scene_version"],
        manifest["digest"],
    ):
        return False, "SCENE_LOADED_VERSION_MISMATCH"
    entry = readiness["actions"].get(action)
    if not entry or not entry["allowed"]:
        return False, "READINESS_DENIED"
    return True, "OK"


# ---------------------------------------------------------------- business thresholds


def threshold_alarms(snapshot: dict[str, Any]) -> list[str]:
    """Exact boundaries: battery < 50 %, temperature > 80 degC, smoke > 300 ppm (verified only).
    Only LIVE readings raise; UNKNOWN/STALE never fabricate an alarm."""
    out: list[str] = []
    battery = snapshot.get("battery_pct")
    if battery and battery["quality"] == "LIVE" and battery["value"] < BATTERY_LOW_PCT:
        out.append("BATTERY_LOW")
    temp = snapshot.get("temperature_c")
    if temp and temp["quality"] == "LIVE" and temp["value"] > TEMPERATURE_HIGH_C:
        out.append("TEMPERATURE_HIGH")
    smoke = snapshot.get("smoke")
    if (
        smoke
        and smoke["quality"] == "LIVE"
        and smoke["unit"] == "ppm"
        and smoke["unit_verified"] is True
        and smoke["value"] > SMOKE_HIGH_PPM
    ):
        out.append("SMOKE_HIGH")
    return out

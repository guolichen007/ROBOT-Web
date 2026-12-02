"""Generate Firebot Web V2.1 contract test vectors (deterministic).

usage: python packages/protocol-schemas/firebot-v2.1/build_vectors.py
Writes vectors/<Contract>.vectors.json = {"valid": [...], "invalid": [...]}.
Each invalid vector carries the expected ContractError.code.

Rules for samples:
- SIM samples use firebot-sim-r002-01 and a SYNTHETIC Gazebo scene (SIM_GAZEBO_R002).
  They are NOT R002 field coordinates and MUST NOT be used to build REAL tasks.
- REAL samples (firebot-vehicle-02) only show default-deny / unknown states;
  no REAL scene exists yet.
- DEMO_PARKING coordinates are deliberately not used anywhere.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from services.contracts_v21 import CONTRACT_VERSION, scene_digest  # noqa: E402

OUT = Path(__file__).resolve().parent / "vectors"
CV = CONTRACT_VERSION
SIM = "firebot-sim-r002-01"
REAL = "firebot-vehicle-02"
T0 = "2026-11-26T09:00:00+08:00"
T1 = "2026-11-26T09:00:05+08:00"
T2 = "2026-11-26T09:00:30+08:00"
BOOT = "6f1d2c3b-0a9e-4b8c-8d7e-1f2a3b4c5d6e"
BOOT_OLD = "0b0b0b0b-0a9e-4b8c-8d7e-1f2a3b4c5d6e"
OPER = "11111111-2222-4333-8444-555555555555"
SCENE = "a1000000-0000-4000-8000-000000000001"
P = [f"b1000000-0000-4000-8000-00000000000{i}" for i in range(1, 6)]
SLOT = "c1000000-0000-4000-8000-000000000001"
ROUTE = "d1000000-0000-4000-8000-000000000001"
CORR = "e1000000-0000-4000-8000-000000000001"
MISSION = "f1000000-0000-4000-8000-000000000001"
OP = "f2000000-0000-4000-8000-000000000001"
ALARM = "f3000000-0000-4000-8000-000000000001"
RECEIPT = "f4000000-0000-4000-8000-000000000001"


def pose(x: float, y: float, yaw: float) -> dict:
    return {"x": x, "y": y, "yaw": yaw, "frame_id": "map"}


def obs(value, quality="LIVE", at=T1, **extra) -> dict:
    return {
        "value": value,
        "quality": quality,
        "observed_at": at if quality in ("LIVE", "STALE") else None,
        **extra,
    }


def mutate(base: dict, path: list, value, delete: bool = False) -> dict:
    doc = copy.deepcopy(base)
    node = doc
    for key in path[:-1]:
        node = node[key]
    if delete:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return doc


def inv(name: str, payload, code: str = "SCHEMA_INVALID") -> dict:
    return {"name": name, "payload": payload, "expect": code}


# ---------------------------------------------------------------- VehicleSnapshot
snap_sim = {
    "contract_version": CV,
    "kind": "VehicleSnapshot",
    "vehicle_id": SIM,
    "environment": "SIM",
    "generated_at": T1,
    "boot_id": BOOT,
    "link": {"state": "ONLINE", "last_seen_at": T1, "latency_ms": 42},
    "pose": {
        "quality": "LIVE",
        "observed_at": T1,
        "value": pose(3.2, -1.5, 1.5708),
        "localization": "OK",
        "map_code": "SIM_GAZEBO_R002",
        "map_version": "sim-1",
        "map_checksum": "sim-gazebo-r002-v1",
    },
    "battery_pct": obs(87.5),
    "smoke": obs(12.0, unit="UNVERIFIED", unit_verified=False, raw_source_field="sensor.smoke"),
    "temperature_c": obs(None, "UNSUPPORTED"),
    "estop": {"active": False, "quality": "LIVE", "observed_at": T1},
    "motion": {"stationary": True, "quality": "LIVE", "observed_at": T1},
    "devices": [
        {
            "device": "LIDAR",
            "state": "OK",
            "quality": "LIVE",
            "observed_at": T1,
            "fault_code": None,
        },
        {
            "device": "FIRE_SHIELD",
            "state": "UNKNOWN",
            "quality": "UNKNOWN",
            "observed_at": None,
            "fault_code": None,
        },
    ],
    "active_mission_id": None,
    "scene": {
        "loaded_scene_id": SCENE,
        "loaded_scene_version": 1,
        "loaded_scene_digest": None,
        "load_state": "LOAD_PENDING",
    },
}
snap_real_unknown = {
    "contract_version": CV,
    "kind": "VehicleSnapshot",
    "vehicle_id": REAL,
    "environment": "REAL",
    "generated_at": T1,
    "boot_id": None,
    "link": {"state": "UNKNOWN", "last_seen_at": None, "latency_ms": None},
    "pose": {
        "quality": "UNKNOWN",
        "observed_at": None,
        "value": None,
        "localization": "UNKNOWN",
        "map_code": None,
        "map_version": None,
        "map_checksum": None,
    },
    "battery_pct": obs(None, "UNKNOWN"),
    "smoke": obs(None, "UNKNOWN", unit="UNVERIFIED", unit_verified=False),
    "temperature_c": obs(None, "UNSUPPORTED"),
    "estop": {"active": None, "quality": "UNKNOWN", "observed_at": None},
    "motion": {"stationary": None, "quality": "UNKNOWN", "observed_at": None},
    "devices": [],
    "active_mission_id": None,
    "scene": {
        "loaded_scene_id": None,
        "loaded_scene_version": None,
        "loaded_scene_digest": None,
        "load_state": "NONE",
    },
}
snapshot_vectors = {
    "valid": [
        {"name": "sim_live", "payload": snap_sim},
        {"name": "real_unknown_never_zero", "payload": snap_real_unknown},
    ],
    "invalid": [
        inv("sim_env_with_real_vehicle_id", mutate(snap_sim, ["vehicle_id"], REAL)),
        inv("real_env_with_sim_vehicle_id", mutate(snap_real_unknown, ["vehicle_id"], SIM)),
        inv(
            "unknown_battery_filled_with_zero",
            mutate(snap_real_unknown, ["battery_pct", "value"], 0),
        ),
        inv("live_pose_without_value", mutate(snap_sim, ["pose", "value"], None)),
        inv("smoke_ppm_unverified", mutate(snap_sim, ["smoke", "unit"], "ppm")),
        inv("yaw_out_of_range", mutate(snap_sim, ["pose", "value", "yaw"], 7.0)),
        inv("frame_not_map", mutate(snap_sim, ["pose", "value", "frame_id"], "odom")),
        inv("battery_over_100", mutate(snap_sim, ["battery_pct", "value"], 101)),
        inv(
            "loaded_confirmed_without_digest",
            mutate(snap_sim, ["scene", "load_state"], "LOADED_CONFIRMED"),
        ),
        inv("estop_unknown_but_false", mutate(snap_real_unknown, ["estop", "active"], False)),
        inv(
            "motion_unknown_but_stationary",
            mutate(snap_real_unknown, ["motion", "stationary"], True),
        ),
        inv("live_pose_without_map_checksum", mutate(snap_sim, ["pose", "map_checksum"], None)),
    ],
    "invalid_raw": [
        {
            "name": "nan_yaw_literal",
            "text": json.dumps(snap_sim).replace('"yaw": 1.5708', '"yaw": NaN'),
            "expect": "NON_FINITE_NUMBER",
        },
        {
            "name": "infinity_x_literal",
            "text": json.dumps(snap_sim).replace('"x": 3.2', '"x": Infinity'),
            "expect": "NON_FINITE_NUMBER",
        },
        {
            "name": "duplicate_key",
            "text": json.dumps(snap_sim)[:-1] + ', "vehicle_id": "x"}',
            "expect": "DUPLICATE_KEY",
        },
    ],
}


# ---------------------------------------------------------------- OperationReadiness
def act(allowed: bool, perm: str, reasons=None, confirm="CLICK") -> dict:
    return {
        "allowed": allowed,
        "reasons": [] if allowed else (reasons or ["NOT_READY"]),
        "required_permission": perm,
        "permitted_for_user": True if allowed else False,
        "confirm": confirm,
    }


ready_real_deny = {
    "contract_version": CV,
    "kind": "OperationReadiness",
    "vehicle_id": REAL,
    "environment": "REAL",
    "evaluated_at": T1,
    "valid_until": T2,
    "boot_id": None,
    "source": "SERVER_OPERATION_READINESS",
    "based_on_snapshot_at": T1,
    "control_frozen": True,
    "freeze_scope": "ALL",
    "freeze_reasons": ["REAL_CONTROL_NOT_AUTHORIZED", "ROBOT_BOOT_SESSION_UNKNOWN"],
    "control_owner": None,
    "actions": {
        "stop_motion": act(False, "robot.control.stop", ["ROBOT_OFFLINE"]),
        "protective_stop": act(False, "robot.control.stop", ["PROTECTIVE_STOP_NOT_IMPLEMENTED"]),
        "emergency_stop": act(False, "robot.control.estop", ["ROBOT_OFFLINE"], "HOLD"),
        "patrol_start": act(
            False, "patrol.create", ["REAL_CONTROL_NOT_AUTHORIZED", "SCENE_NOT_LOADED_ON_VEHICLE"]
        ),
        "navigate_to_point": act(False, "patrol.create", ["REAL_CONTROL_NOT_AUTHORIZED"]),
        "return_home": act(False, "patrol.create", ["REAL_CONTROL_NOT_AUTHORIZED"]),
        "manual_control": act(False, "robot.control.manual", ["REAL_CONTROL_NOT_AUTHORIZED"]),
        "fire_shield_open": act(
            False, "robot.control.device", ["DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED"]
        ),
    },
}
ready_sim = {
    "contract_version": CV,
    "kind": "OperationReadiness",
    "vehicle_id": SIM,
    "environment": "SIM",
    "evaluated_at": T1,
    "valid_until": T2,
    "boot_id": BOOT,
    "source": "SERVER_OPERATION_READINESS",
    "based_on_snapshot_at": T1,
    "control_frozen": False,
    "freeze_scope": None,
    "freeze_reasons": [],
    "control_owner": {
        "user_id": OPER,
        "display_name": "SIM 操作员",
        "lease_id": OP,
        "expires_at": T2,
        "is_current_user": True,
    },
    "actions": {
        "stop_motion": act(True, "robot.control.stop"),
        "protective_stop": act(True, "robot.control.stop"),
        "emergency_stop": act(True, "robot.control.estop", confirm="HOLD"),
        "patrol_start": act(True, "patrol.create", confirm="DOUBLE"),
        "patrol_pause": act(False, "patrol.create", ["NO_ACTIVE_MISSION"]),
        "manual_control": act(False, "robot.control.manual", ["CONTROL_LEASE_REQUIRED"]),
    },
}
ready_sim_frozen_stop_only = {
    **ready_sim,
    "control_frozen": True,
    "freeze_scope": "ALL_EXCEPT_STOP_MOTION",
    "freeze_reasons": ["SIM_EXERCISE_FREEZE"],
    "actions": {
        "stop_motion": act(True, "robot.control.stop"),
        "protective_stop": act(True, "robot.control.stop"),
        "emergency_stop": act(False, "robot.control.estop", ["CONTROL_FROZEN"], "HOLD"),
        "patrol_start": act(False, "patrol.create", ["CONTROL_FROZEN"]),
    },
}
readiness_vectors = {
    "valid": [
        {"name": "real_default_deny", "payload": ready_real_deny},
        {"name": "sim_ready", "payload": ready_sim},
        {"name": "sim_frozen_stop_motion_only", "payload": ready_sim_frozen_stop_only},
    ],
    "invalid": [
        inv(
            "allowed_with_reasons",
            mutate(ready_sim, ["actions", "patrol_start", "reasons"], ["X_Y"]),
        ),
        inv(
            "denied_without_reason",
            mutate(ready_real_deny, ["actions", "patrol_start", "reasons"], []),
        ),
        inv(
            "stop_entry_missing",
            mutate(ready_sim, ["actions", "protective_stop"], None, delete=True),
        ),
        inv(
            "unknown_action",
            mutate(ready_sim, ["actions", "drive_anywhere"], act(True, "robot.read")),
        ),
        inv("frozen_without_reason", mutate(ready_real_deny, ["freeze_reasons"], [])),
        inv(
            "frozen_but_patrol_allowed",
            mutate(ready_real_deny, ["actions", "patrol_start"], act(True, "patrol.create")),
            "FROZEN_BUT_ACTION_ALLOWED",
        ),
        inv(
            "boot_unknown_but_navigate_allowed",
            mutate(
                mutate(ready_sim, ["boot_id"], None),
                ["actions", "navigate_to_point"],
                act(True, "patrol.create"),
            ),
            "BOOT_UNKNOWN_BUT_ACTION_ALLOWED",
        ),
        inv(
            "valid_until_before_evaluated",
            mutate(ready_sim, ["valid_until"], T0),
            "READINESS_VALID_UNTIL_BEFORE_EVALUATED",
        ),
        inv(
            "allowed_but_user_lacks_permission",
            mutate(ready_sim, ["actions", "patrol_start", "permitted_for_user"], False),
        ),
    ],
}

# ---------------------------------------------------------------- SceneManifest (SIM synthetic)
nav = {
    "map_code": "SIM_GAZEBO_R002",
    "map_version": "sim-1",
    "frame_id": "map",
    "resolution_m_per_px": 0.05,
    "origin": pose(-10.0, -10.0, 0.0),
    "width_px": 400,
    "height_px": 400,
    "image_sha256": "1" * 64,
    "yaml_sha256": "2" * 64,
    "map_checksum": "sim-gazebo-r002-v1",
    "occupied_thresh": 0.65,
    "free_thresh": 0.196,
    "negate": 0,
}
points = [
    {
        "point_id": P[0],
        "code": "HOME",
        "kind": "RETURN_HOME",
        "pose": pose(0.0, 0.0, 0.0),
        "taught_from": "MANUAL_INPUT",
    },
    {
        "point_id": P[1],
        "code": "INSP-01",
        "kind": "INSPECTION",
        "pose": pose(4.0, 0.0, 0.0),
        "parking_slot_code": "S-01",
        "xy_tolerance_m": 0.2,
        "yaw_tolerance_rad": 0.15,
    },
    {"point_id": P[2], "code": "INSP-02", "kind": "INSPECTION", "pose": pose(8.0, 0.0, 0.0)},
    {
        "point_id": P[3],
        "code": "FIRE-01",
        "kind": "FIRE_OPERATION",
        "pose": pose(4.0, 1.0, 1.5708),
        "parking_slot_code": "S-01",
    },
]
scene_draft = {
    "contract_version": CV,
    "kind": "SceneManifest",
    "scene_id": SCENE,
    "scene_version": 1,
    "base_scene_version": None,
    "status": "DRAFT",
    "site_code": "SIM_GAZEBO",
    "nav_map": nav,
    "points": points,
    "parking_slots": [
        {
            "slot_id": SLOT,
            "code": "S-01",
            "center": pose(4.0, 2.5, 1.5708),
            "enabled": True,
            "polygon": [
                {"x": 2.8, "y": 1.5},
                {"x": 5.2, "y": 1.5},
                {"x": 5.2, "y": 3.5},
                {"x": 2.8, "y": 3.5},
            ],
        }
    ],
    "routes": [
        {
            "route_id": ROUTE,
            "code": "R-MAIN",
            "point_refs": [P[0], P[1], P[2]],
            "closed": False,
            "corridor_refs": [CORR],
        }
    ],
    "corridors": [
        {
            "corridor_id": CORR,
            "code": "LANE-1",
            "kind": "RIGHT_LANE",
            "centerline": [{"x": 0.0, "y": -0.5}, {"x": 8.0, "y": -0.5}],
            "width_m": 1.6,
        }
    ],
    "validation": {
        "schema_ok": True,
        "references_ok": True,
        "traversability": "PENDING_VERIFICATION",
        "traversability_evidence": None,
        "checked_at": T0,
        "issues": [],
    },
    "digest": None,
    "created_at": T0,
    "published_at": None,
    "published_by": None,
}
scene_pub = copy.deepcopy(scene_draft)
scene_pub.update({"status": "PUBLISHED", "published_at": T1, "published_by": OPER})
scene_pub["digest"] = scene_digest(scene_pub)


def republish(doc: dict) -> dict:
    doc = copy.deepcopy(doc)
    doc["digest"] = scene_digest(doc)
    return doc


scene_vectors = {
    "valid": [
        {"name": "sim_draft", "payload": scene_draft},
        {"name": "sim_published_pending_traversability", "payload": scene_pub},
    ],
    "invalid": [
        inv("published_without_digest", mutate(scene_pub, ["digest"], None)),
        inv(
            "published_digest_tampered",
            mutate(scene_pub, ["points", 1, "pose", "x"], 4.5),
            "SCENE_DIGEST_MISMATCH",
        ),
        inv(
            "published_route_ref_missing",
            republish(mutate(scene_pub, ["routes", 0, "point_refs"], [P[0], P[4]])),
            "SCENE_REFERENCE_INVALID",
        ),
        inv(
            "published_dangling_corridor",
            republish(mutate(scene_pub, ["routes", 0, "corridor_refs"], [P[4]])),
            "SCENE_REFERENCE_INVALID",
        ),
        inv(
            "published_without_return_home",
            republish(
                mutate(
                    mutate(scene_pub, ["points"], points[1:]),
                    ["routes", 0, "point_refs"],
                    [P[1], P[2]],
                )
            ),
            "SCENE_REFERENCE_INVALID",
        ),
        inv(
            "published_traversability_failed",
            mutate(scene_pub, ["validation", "traversability"], "FAILED"),
        ),
        inv(
            "verified_without_evidence",
            mutate(scene_draft, ["validation", "traversability"], "VERIFIED"),
        ),
        inv("route_single_point", mutate(scene_draft, ["routes", 0, "point_refs"], [P[0]])),
        inv(
            "polygon_two_vertices",
            mutate(
                scene_draft, ["parking_slots", 0, "polygon"], [{"x": 0, "y": 0}, {"x": 1, "y": 1}]
            ),
        ),
        inv("resolution_zero", mutate(scene_draft, ["nav_map", "resolution_m_per_px"], 0)),
        inv("image_too_large", mutate(scene_draft, ["nav_map", "width_px"], 20000)),
        inv(
            "thresholds_inverted",
            mutate(scene_draft, ["nav_map", "free_thresh"], 0.9),
            "NAV_MAP_THRESHOLDS_INVALID",
        ),
        inv("point_coord_absurd", mutate(scene_draft, ["points", 1, "pose", "x"], 1e9)),
        inv("corridor_kind_left", mutate(scene_draft, ["corridors", 0, "kind"], "LEFT_LANE")),
        inv(
            "published_before_created",
            republish(mutate(scene_pub, ["published_at"], "2026-11-25T00:00:00+08:00")),
            "PUBLISHED_BEFORE_CREATED",
        ),
    ],
}

# ---------------------------------------------------------------- SceneLoadRequest / Receipt
LOAD = "f5000000-0000-4000-8000-000000000001"
LOAD_OTHER = "f5000000-0000-4000-8000-000000000002"
COMMAND = "f6000000-0000-4000-8000-000000000001"
COMMAND_OLD = "f6000000-0000-4000-8000-000000000002"
T_LOAD_EXP = "2026-11-26T09:01:00+08:00"
load_req = {
    "contract_version": CV,
    "kind": "SceneLoadRequest",
    "load_id": LOAD,
    "vehicle_id": SIM,
    "environment": "SIM",
    "target_boot_id": BOOT,
    "scene_id": SCENE,
    "scene_version": 1,
    "scene_digest": scene_pub["digest"],
    "nav_map_checksum": nav["map_checksum"],
    "issued_at": T0,
    "expires_at": T_LOAD_EXP,
    "operator_id": OPER,
}
load_request_vectors = {
    "valid": [{"name": "sim_load", "payload": load_req}],
    "invalid": [
        inv("missing_load_id", mutate(load_req, ["load_id"], None, delete=True)),
        inv("real_vehicle_in_sim", mutate(load_req, ["vehicle_id"], REAL)),
        inv(
            "expires_before_issued",
            mutate(load_req, ["expires_at"], "2026-11-26T08:00:00+08:00"),
            "LOAD_EXPIRES_BEFORE_ISSUED",
        ),
    ],
}
receipt_ok = {
    "contract_version": CV,
    "kind": "SceneLoadReceipt",
    "receipt_id": RECEIPT,
    "load_id": LOAD,
    "vehicle_id": SIM,
    "environment": "SIM",
    "boot_id": BOOT,
    "seq": 10,
    "scene_id": SCENE,
    "scene_version": 1,
    "scene_digest": scene_pub["digest"],
    "nav_map_checksum": nav["map_checksum"],
    "result": "LOADED",
    "reason_code": None,
    "loaded_at": T1,
    "reported_at": T1,
}
receipt_rej = mutate(
    mutate(
        mutate(receipt_ok, ["result"], "REJECTED"), ["reason_code"], "NAV_MAP_CHECKSUM_MISMATCH"
    ),
    ["loaded_at"],
    None,
)
SIM_OTHER = "firebot-sim-r002-02"


def confirm_case(name: str, expect: str, receipt=None, request=None, boot=BOOT) -> dict:
    return {
        "name": name,
        "request": request or load_req,
        "receipt": receipt or receipt_ok,
        "current_boot_id": boot,
        "expect": expect,
    }


receipt_vectors = {
    "valid": [
        {"name": "sim_loaded", "payload": receipt_ok},
        {"name": "sim_rejected", "payload": receipt_rej},
    ],
    "invalid": [
        inv("loaded_with_reason", mutate(receipt_ok, ["reason_code"], "SOMETHING")),
        inv("rejected_without_reason", mutate(receipt_rej, ["reason_code"], None)),
        inv("loaded_without_loaded_at", mutate(receipt_ok, ["loaded_at"], None, delete=True)),
        inv("digest_not_hex", mutate(receipt_ok, ["scene_digest"], "Z" * 64)),
        inv("missing_load_id", mutate(receipt_ok, ["load_id"], None, delete=True)),
    ],
    # scene_load_confirms(manifest=SceneManifest.valid[1], request, receipt, current_boot_id)
    "confirm_cases": [
        confirm_case("exact_match", "OK"),
        confirm_case(
            "CE3_other_vehicle",
            "RECEIPT_VEHICLE_MISMATCH",
            receipt=mutate(receipt_ok, ["vehicle_id"], SIM_OTHER),
        ),
        confirm_case(
            "CE3_other_load_operation",
            "RECEIPT_LOAD_MISMATCH",
            receipt=mutate(receipt_ok, ["load_id"], LOAD_OTHER),
        ),
        confirm_case(
            "receipt_before_request_issued",
            "RECEIPT_OUTSIDE_LOAD_WINDOW",
            receipt=mutate(
                mutate(receipt_ok, ["loaded_at"], "2026-11-26T08:59:00+08:00"),
                ["reported_at"],
                "2026-11-26T08:59:00+08:00",
            ),
        ),
        confirm_case(
            "receipt_after_request_expired",
            "RECEIPT_OUTSIDE_LOAD_WINDOW",
            receipt=mutate(receipt_ok, ["reported_at"], "2026-11-26T09:05:00+08:00"),
        ),
        confirm_case("vehicle_rebooted_since_receipt", "RECEIPT_STALE_BOOT_ID", boot=BOOT_OLD),
        confirm_case("boot_unknown", "RECEIPT_STALE_BOOT_ID", boot=None),
        confirm_case(
            "digest_mismatch",
            "RECEIPT_DIGEST_MISMATCH",
            receipt=mutate(receipt_ok, ["scene_digest"], "0" * 64),
        ),
        confirm_case(
            "request_for_other_scene_version",
            "REQUEST_SCENE_MISMATCH",
            request=mutate(load_req, ["scene_version"], 2),
        ),
        confirm_case("rejected_receipt", "RECEIPT_REJECTED", receipt=receipt_rej),
        # WEB-R2 R2-3: a REJECTED/FAILED receipt passes identity/boot/load/time checks FIRST
        confirm_case(
            "R2_rejected_from_previous_boot",
            "RECEIPT_STALE_BOOT_ID",
            receipt=mutate(receipt_rej, ["boot_id"], BOOT_OLD),
        ),
        confirm_case(
            "R2_rejected_while_boot_unknown", "RECEIPT_STALE_BOOT_ID", receipt_rej, boot=None
        ),
        confirm_case(
            "R2_rejected_dated_2020",
            "RECEIPT_OUTSIDE_LOAD_WINDOW",
            receipt=mutate(receipt_rej, ["reported_at"], "2020-01-01T00:00:00+08:00"),
        ),
        confirm_case(
            "R2_rejected_for_other_digest",
            "RECEIPT_DIGEST_MISMATCH",
            receipt=mutate(receipt_rej, ["scene_digest"], "0" * 64),
        ),
        confirm_case(
            "R2_failed_for_other_scene_version",
            "RECEIPT_SCENE_MISMATCH",
            receipt=mutate(mutate(receipt_rej, ["result"], "FAILED"), ["scene_version"], 2),
        ),
        confirm_case(
            "R2_failed_current_boot_in_window",
            "RECEIPT_FAILED",
            receipt=mutate(receipt_rej, ["result"], "FAILED"),
        ),
    ],
}

# ---------------------------------------------------------------- MissionRequest
mreq = {
    "contract_version": CV,
    "kind": "MissionRequest",
    "mission_id": MISSION,
    "command_id": COMMAND,
    "execution_gen": 1,
    "idempotency_key": "web-v21-sim-0001",
    "vehicle_id": SIM,
    "environment": "SIM",
    "target_boot_id": BOOT,
    "mission_kind": "PATROL",
    "scene_id": SCENE,
    "scene_version": 1,
    "scene_digest": scene_pub["digest"],
    "route_snapshot": {
        "route_id": ROUTE,
        "start_index": 0,
        "waypoints": [
            {"index": 0, "point_id": P[0], "pose": points[0]["pose"], "arrival": "PASS_THROUGH"},
            {"index": 1, "point_id": P[1], "pose": points[1]["pose"], "arrival": "PASS_THROUGH"},
            {"index": 2, "point_id": P[2], "pose": points[2]["pose"], "arrival": "STOP"},
        ],
    },
    "nav_map_checksum": nav["map_checksum"],
    "nav_map_code": nav["map_code"],
    "resume_of": None,
    "issued_at": T0,
    "expires_at": T2,
    "operator_id": OPER,
}
mreq_resume = {
    **mreq,
    "command_id": "f6000000-0000-4000-8000-000000000003",
    "execution_gen": 2,
    "idempotency_key": "web-v21-sim-0001-r2",
    "resume_of": MISSION,
    "route_snapshot": {**mreq["route_snapshot"], "start_index": 1},
}
mreq_nav = {k: v for k, v in mreq.items() if k != "route_snapshot"}
mreq_nav.update(
    {
        "mission_kind": "RETURN_HOME",
        "idempotency_key": "web-v21-sim-0002",
        "target": {"point_id": P[0], "pose": points[0]["pose"]},
    }
)
mission_vectors = {
    "valid": [
        {"name": "sim_patrol", "payload": mreq},
        {"name": "sim_patrol_resume_gen2", "payload": mreq_resume},
        {"name": "sim_return_home", "payload": mreq_nav},
    ],
    "invalid": [
        inv("patrol_without_route", mutate(mreq, ["route_snapshot"], None, delete=True)),
        inv("return_home_with_route", {**mreq_nav, "route_snapshot": mreq["route_snapshot"]}),
        inv("missing_target_boot", mutate(mreq, ["target_boot_id"], None, delete=True)),
        inv("missing_command_id", mutate(mreq, ["command_id"], None, delete=True)),
        inv("execution_gen_zero", mutate(mreq, ["execution_gen"], 0)),
        inv(
            "resume_without_new_gen",
            mutate(mreq_resume, ["execution_gen"], 1),
            "RESUME_REQUIRES_NEW_EXECUTION_GEN",
        ),
        inv("real_vehicle_in_sim", mutate(mreq, ["vehicle_id"], REAL)),
        inv(
            "waypoint_index_gap",
            mutate(mreq, ["route_snapshot", "waypoints", 2, "index"], 5),
            "ROUTE_SNAPSHOT_INDEX_GAP",
        ),
        inv(
            "start_out_of_range",
            mutate(mreq, ["route_snapshot", "start_index"], 3),
            "ROUTE_SNAPSHOT_START_OUT_OF_RANGE",
        ),
        inv(
            "expires_before_issued",
            mutate(mreq, ["expires_at"], "2026-11-26T08:00:00+08:00"),
            "MISSION_EXPIRES_BEFORE_ISSUED",
        ),
        inv("pixel_pose_frame", mutate(mreq_nav, ["target", "pose", "frame_id"], "screen")),
        inv("short_idempotency_key", mutate(mreq, ["idempotency_key"], "k")),
        inv("missing_nav_map_checksum", mutate(mreq, ["nav_map_checksum"], None, delete=True)),
        inv(
            "patrol_without_any_stop_waypoint",
            mutate(mreq, ["route_snapshot", "waypoints", 2, "arrival"], "PASS_THROUGH"),
        ),
    ],
}

# ---------------------------------------------------------------- MissionFeedback
GOAL1 = "move_base-1732582800-7"
GOAL2 = "move_base-1732582805-8"
fb = {
    "contract_version": CV,
    "kind": "MissionFeedback",
    "vehicle_id": SIM,
    "environment": "SIM",
    "boot_id": BOOT,
    "seq": 21,
    "mission_id": MISSION,
    "command_id": COMMAND,
    "execution_gen": 1,
    "goal_id": GOAL1,
    "state": "EXECUTING",
    "phase": "NAVIGATING",
    "progress": 33.3,
    "waypoint_index": 1,
    "waypoint_total": 3,
    "current_point_id": P[1],
    "observed_at": T1,
}
fb_accepted = {
    **fb,
    "seq": 20,
    "state": "ACCEPTED",
    "phase": "ACCEPTED",
    "progress": 0,
    "goal_id": None,
    "waypoint_index": 0,
    "current_point_id": None,
}
fb_wait = {
    **fb,
    "seq": 22,
    "state": "WAITING_OBSTACLE",
    "phase": "OBSTACLE_WAIT",
    "obstacle_since": T1,
}
fb_done = {
    **fb,
    "seq": 30,
    "state": "SUCCEEDED",
    "phase": "DONE",
    "progress": 100,
    "waypoint_index": 2,
    "goal_id": GOAL2,
    "current_point_id": P[2],
    "final_pose": points[2]["pose"],
    "stationary": True,
}
fb_fail = {
    **fb,
    "seq": 31,
    "state": "FAILED",
    "phase": "ABORTED",
    "failure_code": "NAV_GOAL_ABORTED",
    "failure_message": "planner aborted",
}

# apply_feedback(task, feedback, now) reducer cases. NOW = T1 + 1 s.
NOW = "2026-11-26T09:00:06+08:00"
task_exec = {
    "vehicle_id": SIM,
    "environment": "SIM",
    "mission_id": MISSION,
    "command_id": COMMAND,
    "execution_gen": 1,
    "boot_id": BOOT,
    "state": "EXECUTING",
    "last_seq": 20,
    "waypoint_index": 1,
    "waypoint_total": 3,
    "goal_id": GOAL1,
    "goals_used": [GOAL1],
}
task_dispatched = {
    **task_exec,
    "state": "DISPATCHED",
    "last_seq": None,
    "waypoint_index": None,
    "goal_id": None,
    "goals_used": [],
}


def apply_case(
    name: str,
    expect: str,
    feedback: dict,
    task: dict = task_exec,
    now: str = NOW,
    current_boot_id: str | None = BOOT,
):
    # WEB-R4 P0-02: every reducer case names the vehicle's CURRENT boot session explicitly
    return {
        "name": name,
        "task": task,
        "feedback": feedback,
        "now": now,
        "current_boot_id": current_boot_id,
        "expect": expect,
    }


feedback_vectors = {
    "valid": [
        {"name": n, "payload": p}
        for n, p in [
            ("accepted_no_goal_yet", fb_accepted),
            ("executing", fb),
            ("waiting_obstacle", fb_wait),
            ("succeeded", fb_done),
            ("failed", fb_fail),
        ]
    ],
    "invalid": [
        inv("failed_without_code", mutate(fb_fail, ["failure_code"], None, delete=True)),
        inv("obstacle_without_since", mutate(fb_wait, ["obstacle_since"], None, delete=True)),
        inv("succeeded_progress_not_100", mutate(fb_done, ["progress"], 90)),
        inv("succeeded_without_final_pose", mutate(fb_done, ["final_pose"], None, delete=True)),
        inv("succeeded_not_stationary", mutate(fb_done, ["stationary"], False)),
        inv("executing_without_goal", mutate(fb, ["goal_id"], None)),
        inv("missing_command_id", mutate(fb, ["command_id"], None, delete=True)),
        inv("missing_execution_gen", mutate(fb, ["execution_gen"], None, delete=True)),
        inv(
            "waypoint_out_of_range",
            mutate(fb, ["waypoint_index"], 3),
            "WAYPOINT_INDEX_OUT_OF_RANGE",
        ),
        inv("lowercase_state", mutate(fb, ["state"], "executing")),
    ],
    "apply_cases": [
        apply_case("fresh_progress_ok", "OK", {**fb, "seq": 22, "progress": 40}),
        apply_case("dispatched_to_accepted_ok", "OK", fb_accepted, task=task_dispatched),
        apply_case(
            "next_waypoint_binds_new_goal_ok",
            "OK",
            {**fb, "seq": 23, "waypoint_index": 2, "goal_id": GOAL2, "current_point_id": P[2]},
        ),
        # --- R1B independent review: draft.2 false accepts (#1 #2 #3)
        apply_case(
            "R1B_1_waypoint_jump_0_to_2",
            "WAYPOINT_SKIPPED",
            {**fb, "seq": 22, "waypoint_index": 2, "goal_id": GOAL2},
            task={**task_exec, "waypoint_index": 0},
        ),
        apply_case(
            "R1B_2_goal_reused_on_new_waypoint",
            "GOAL_REUSED",
            {**fb, "seq": 22, "waypoint_index": 2, "goal_id": GOAL1},
        ),
        apply_case(
            "R1B_2b_goal_reused_task_without_goals_used",
            "GOAL_REUSED",
            {**fb, "seq": 22, "waypoint_index": 2, "goal_id": GOAL1},
            task={k: v for k, v in task_exec.items() if k != "goals_used"},
        ),
        apply_case(
            "R1B_3_intermediate_succeeded",
            "INTERMEDIATE_SUCCEEDED",
            {**fb_done, "seq": 22, "waypoint_index": 1, "goal_id": GOAL1},
        ),
        apply_case(
            "pass_through_point_reported_in_order_ok",
            "OK",
            {**fb, "seq": 22, "waypoint_index": 1, "goal_id": GOAL1, "progress": 50},
            task={**task_exec, "waypoint_index": 0, "goal_id": "g0", "goals_used": ["g0"]},
        ),
        # --- the 5 reviewed counterexamples (CE1, CE2) + new HF1 cases
        apply_case(
            "CE1_bound_goal_null_goal_feedback",
            "GOAL_REQUIRED",
            {**fb, "seq": 22, "state": "PAUSED", "phase": "PAUSED", "goal_id": None},
        ),
        apply_case(
            "CE2_executing_back_to_accepted",
            "ILLEGAL_TRANSITION",
            {**fb, "seq": 22, "state": "ACCEPTED", "phase": "ACCEPTED"},
        ),
        apply_case(
            "accepted_straight_to_succeeded",
            "ILLEGAL_TRANSITION",
            {**fb_done, "seq": 21},
            task={**task_exec, "state": "ACCEPTED", "goal_id": None, "waypoint_index": 1},
        ),
        apply_case(
            "dispatched_straight_to_executing",
            "ILLEGAL_TRANSITION",
            {**fb, "waypoint_index": 0},
            task=task_dispatched,
        ),
        apply_case("old_goal_same_waypoint", "STALE_GOAL_ID", {**fb, "seq": 22, "goal_id": "x"}),
        apply_case(
            "waypoint_regression",
            "WAYPOINT_REGRESSION",
            {**fb, "seq": 22, "waypoint_index": 0},
        ),
        apply_case(
            "waypoint_total_changed",
            "WAYPOINT_TOTAL_MISMATCH",
            {**fb, "seq": 22, "waypoint_total": 4},
        ),
        apply_case("old_boot", "STALE_BOOT_ID", {**fb, "seq": 22, "boot_id": BOOT_OLD}),
        apply_case(
            "old_execution_gen",
            "STALE_EXECUTION_GEN",
            {**fb, "seq": 22},
            task={**task_exec, "execution_gen": 2},
        ),
        apply_case(
            "future_execution_gen", "UNKNOWN_EXECUTION_GEN", {**fb, "seq": 22, "execution_gen": 2}
        ),
        apply_case(
            "other_command", "COMMAND_MISMATCH", {**fb, "seq": 22, "command_id": COMMAND_OLD}
        ),
        apply_case("other_mission", "MISSION_MISMATCH", {**fb, "seq": 22, "mission_id": ALARM}),
        apply_case("other_vehicle", "VEHICLE_MISMATCH", {**fb, "seq": 22, "vehicle_id": SIM_OTHER}),
        apply_case("exact_replay", "STALE_SEQ", fb, task={**task_exec, "last_seq": 21}),
        apply_case("older_seq", "STALE_SEQ", {**fb, "seq": 19}),
        apply_case(
            "too_old",
            "FEEDBACK_TOO_OLD",
            {**fb, "seq": 22},
            now="2026-11-26T09:00:16+08:00",
        ),
        apply_case(
            "from_future",
            "FEEDBACK_FROM_FUTURE",
            {**fb, "seq": 22, "observed_at": "2026-11-26T09:00:09+08:00"},
        ),
        apply_case(
            "after_terminal",
            "TASK_ALREADY_TERMINAL",
            {**fb, "seq": 40},
            task={**task_exec, "state": "CANCELLED"},
        ),
    ],
}

# ---------------------------------------------------- DeviceOperation (fire shield, manual)
dreq = {
    "contract_version": CV,
    "kind": "DeviceOperation",
    "message": "REQUEST",
    "operation_id": OP,
    "vehicle_id": SIM,
    "environment": "SIM",
    "device": "FIRE_SHIELD",
    "action": "OPEN",
    "control_mode": "MANUAL",
    "target_boot_id": BOOT,
    "issued_at": T0,
    "expires_at": T1,
    "operator_id": OPER,
}
dres = {
    "contract_version": CV,
    "kind": "DeviceOperation",
    "message": "RESULT",
    "operation_id": OP,
    "vehicle_id": SIM,
    "environment": "SIM",
    "device": "FIRE_SHIELD",
    "action": "OPEN",
    "boot_id": BOOT,
    "seq": 40,
    "result": {
        "state": "COMPLETED",
        "position": "OPEN",
        "limit_open": True,
        "limit_closed": False,
        "observed_at": T1,
        "reason_code": None,
    },
}
device_vectors = {
    "valid": [
        {"name": "open_request", "payload": dreq},
        {"name": "open_completed_with_limit_switch", "payload": dres},
    ],
    "invalid": [
        inv("auto_mode_deferred", mutate(dreq, ["control_mode"], "AUTO")),
        inv("completed_without_limit_switch", mutate(dres, ["result", "limit_open"], None)),
        inv(
            "completed_but_position_unknown",
            mutate(mutate(dres, ["result", "position"], "UNKNOWN"), ["result", "limit_open"], None),
            "DEVICE_COMPLETED_WITHOUT_LIMIT_CONFIRMATION",
        ),
        inv(
            "failed_without_reason",
            mutate(
                mutate(dres, ["result", "state"], "FAILED"), ["result", "position"], "INTERMEDIATE"
            ),
        ),
        inv("request_carrying_result", {**dreq, "result": dres["result"]}),
        inv("unknown_device", mutate(dreq, ["device"], "NOZZLE")),
    ],
}

# ---------------------------------------------------------------- AlarmEvent
alarm_fire = {
    "contract_version": CV,
    "kind": "AlarmEvent",
    "alarm_id": ALARM,
    "vehicle_event_id": "evt-001",
    "vehicle_id": SIM,
    "environment": "SIM",
    "category": "FIRE",
    "severity": "CRITICAL",
    "state": "NEW",
    "source": "VEHICLE",
    "fire_type": "flame",
    "confidence": 0.92,
    "position": pose(4.0, 2.5, 0.0),
    "parking_slot_code": "S-01",
    "first_seen_at": T0,
    "last_seen_at": T1,
    "occurrence_count": 2,
    "handling": [],
}
alarm_batt = {
    **alarm_fire,
    "category": "BATTERY_LOW",
    "severity": "MEDIUM",
    "source": "PLATFORM_RULE",
    "fire_type": "unknown",
    "measurement": {
        "metric": "battery",
        "value": 48.0,
        "unit": "percent",
        "unit_verified": True,
        "threshold": 50.0,
        "observed_at": T1,
    },
}
alarm_smoke_unverified = {
    **alarm_fire,
    "category": "SMOKE_HIGH",
    "severity": "HIGH",
    "source": "VEHICLE",
    "fire_type": "smoke",
    "measurement": {
        "metric": "smoke",
        "value": 41.0,
        "unit": "UNVERIFIED",
        "unit_verified": False,
        "threshold": None,
        "observed_at": T1,
    },
}
alarm_acked = {
    **alarm_fire,
    "state": "ACKNOWLEDGED",
    "handling": [{"action": "ACKNOWLEDGE", "actor_id": OPER, "at": T1}],
}
alarm_vectors = {
    "valid": [
        {"name": n, "payload": p}
        for n, p in [
            ("fire_new", alarm_fire),
            ("battery_low_50", alarm_batt),
            ("smoke_raw_unverified", alarm_smoke_unverified),
            ("fire_acked", alarm_acked),
        ]
    ],
    "invalid": [
        inv("fake_ppm", mutate(alarm_smoke_unverified, ["measurement", "unit"], "ppm")),
        inv(
            "unverified_with_threshold",
            mutate(alarm_smoke_unverified, ["measurement", "threshold"], 300),
        ),
        inv("battery_in_ppm", mutate(alarm_batt, ["measurement", "unit"], "ppm")),
        inv(
            "acked_without_record",
            mutate(alarm_acked, ["handling"], []),
            "ALARM_STATE_WITHOUT_HANDLING_RECORD",
        ),
        inv(
            "last_seen_before_first",
            mutate(alarm_fire, ["last_seen_at"], "2026-11-25T00:00:00+08:00"),
            "ALARM_LAST_SEEN_BEFORE_FIRST",
        ),
        inv(
            "battery_low_without_measurement",
            mutate(alarm_batt, ["measurement"], None, delete=True),
        ),
        inv("zero_occurrence", mutate(alarm_fire, ["occurrence_count"], 0)),
    ],
}

# ---------------------------------------------------------------- NavigationDiagnostics
nd = {
    "contract_version": CV,
    "kind": "NavigationDiagnostics",
    "vehicle_id": SIM,
    "environment": "SIM",
    "boot_id": BOOT,
    "seq": 50,
    "observed_at": T1,
    "mission_id": MISSION,
    "goal_id": "move_base-1732582800-7",
    "planner_state": "BLOCKED",
    "localization": {"state": "OK", "xy_std_m": 0.05, "yaw_std_rad": 0.02},
    "obstacle": {"blocked": True, "nearest_m": 0.6, "since": T0},
    "distance_to_goal_m": 3.1,
    "recovery_count": 1,
    "cmd_vel_source": "NAV",
}
nd_idle = {
    **nd,
    "mission_id": None,
    "goal_id": None,
    "planner_state": "IDLE",
    "obstacle": {"blocked": None, "nearest_m": None, "since": None},
    "distance_to_goal_m": None,
    "recovery_count": 0,
}
nav_vectors = {
    "valid": [
        {"name": "blocked", "payload": nd},
        {"name": "idle_unknown_obstacle", "payload": nd_idle},
    ],
    "invalid": [
        inv("blocked_but_not_blocked", mutate(nd, ["obstacle", "blocked"], False)),
        inv("negative_distance", mutate(nd, ["distance_to_goal_m"], -1)),
        inv("missing_localization", mutate(nd, ["localization"], None, delete=True)),
    ],
}


def th(name: str, expect: list, **over) -> dict:
    snap = copy.deepcopy(snap_sim)
    for key, value in over.items():
        snap[key] = value
    return {"name": name, "snapshot": snap, "expect": expect}


def ppm(value: float, verified: bool = True, quality: str = "LIVE") -> dict:
    unit = "ppm" if verified else "UNVERIFIED"
    return obs(
        value if quality in ("LIVE", "STALE") else None, quality, unit=unit, unit_verified=verified
    )


# threshold_alarms(snapshot) exact boundaries: battery<50, temperature>80, smoke>300 ppm verified
snapshot_vectors["threshold_cases"] = [
    th("battery_50_exact_no_alarm", [], battery_pct=obs(50.0)),
    th("battery_49_99_low", ["BATTERY_LOW"], battery_pct=obs(49.99)),
    th("battery_stale_49_no_alarm", [], battery_pct=obs(49.0, "STALE")),
    th("battery_unknown_no_alarm", [], battery_pct=obs(None, "UNKNOWN")),
    th("temp_80_exact_no_alarm", [], temperature_c=obs(80.0)),
    th("temp_80_01_high", ["TEMPERATURE_HIGH"], temperature_c=obs(80.01)),
    th("temp_unsupported_no_alarm", [], temperature_c=obs(None, "UNSUPPORTED")),
    th("smoke_300_exact_verified_no_alarm", [], smoke=ppm(300.0)),
    th("smoke_300_01_verified_high", ["SMOKE_HIGH"], smoke=ppm(300.01)),
    th("smoke_1000_unverified_no_alarm", [], smoke=ppm(1000.0, verified=False)),
    th("smoke_stale_verified_no_alarm", [], smoke=ppm(900.0, quality="STALE")),
    th(
        "all_three",
        ["BATTERY_LOW", "TEMPERATURE_HIGH", "SMOKE_HIGH"],
        battery_pct=obs(10.0),
        temperature_c=obs(120.0),
        smoke=ppm(500.0),
    ),
]

# mission_admissible(manifest, snapshot, readiness, action, now) cases (SIM only)
snap_loaded = copy.deepcopy(snap_sim)
snap_loaded["scene"] = {
    "loaded_scene_id": SCENE,
    "loaded_scene_version": 1,
    "loaded_scene_digest": scene_pub["digest"],
    "load_state": "LOADED_CONFIRMED",
}
ADMIT_NOW = "2026-11-26T09:00:07+08:00"


def admit(
    name: str,
    expect: str,
    manifest=None,
    snapshot=None,
    readiness=None,
    now=ADMIT_NOW,
    action="patrol_start",
):
    return {
        "name": name,
        "manifest": scene_pub if manifest is None else manifest,
        "snapshot": snap_loaded if snapshot is None else snapshot,
        "readiness": ready_sim if readiness is None else readiness,
        "action": action,
        "now": now,
        "expect": expect,
    }


readiness_vectors["admission_cases"] = [
    admit("all_fresh_loaded_allowed_ok", "OK"),
    admit("CE4_readiness_expired", "READINESS_EXPIRED", now="2026-11-26T09:00:31+08:00"),
    admit("readiness_valid_until_exact_is_expired", "READINESS_EXPIRED", now=T2),
    admit(
        "readiness_from_future",
        "READINESS_FROM_FUTURE",
        readiness=mutate(ready_sim, ["evaluated_at"], "2026-11-26T09:00:20+08:00"),
    ),
    admit(
        "snapshot_stale",
        "SNAPSHOT_STALE",
        now="2026-11-26T09:00:11+08:00",
        readiness=mutate(ready_sim, ["valid_until"], "2026-11-26T09:05:00+08:00"),
    ),
    admit("CE5_archived_scene", "SCENE_NOT_ACTIVE", manifest={**scene_pub, "status": "ARCHIVED"}),
    admit("draft_scene", "SCENE_NOT_ACTIVE", manifest=scene_draft),
    admit("scene_not_loaded", "SCENE_NOT_LOADED_ON_VEHICLE", snapshot=snap_sim),
    admit(
        "loaded_other_version",
        "SCENE_LOADED_VERSION_MISMATCH",
        snapshot=mutate(snap_loaded, ["scene", "loaded_scene_version"], 2),
    ),
    admit(
        "readiness_other_boot",
        "READINESS_SNAPSHOT_MISMATCH",
        readiness=mutate(ready_sim, ["boot_id"], BOOT_OLD),
    ),
    admit("action_absent_is_deny", "READINESS_DENIED", action="navigate_to_point"),
    admit("action_denied", "READINESS_DENIED", action="patrol_pause"),
    admit(
        "frozen",
        "CONTROL_FROZEN",
        readiness={
            **ready_sim,
            "control_frozen": True,
            "freeze_scope": "ALL",
            "freeze_reasons": ["OWNER_FREEZE"],
        },
    ),
    # --- R1B independent review: draft.2 false accepts (#4 #5 #6) + readiness authority
    admit(
        "R1B_4_snapshot_map_checksum_mismatch",
        "NAV_MAP_MISMATCH",
        snapshot=mutate(snap_loaded, ["pose", "map_checksum"], "some-other-map-v9"),
    ),
    admit(
        "R1B_5_snapshot_10min_future",
        "SNAPSHOT_FROM_FUTURE",
        snapshot=mutate(snap_loaded, ["generated_at"], "2026-11-26T09:10:05+08:00"),
    ),
    admit(
        "R1B_6a_offline_link_with_valid_readiness",
        "LINK_NOT_ONLINE",
        snapshot=mutate(snap_loaded, ["link", "state"], "OFFLINE"),
    ),
    admit(
        "R1B_6b_stale_pose_with_valid_readiness",
        "POSE_NOT_LIVE",
        snapshot=mutate(snap_loaded, ["pose", "quality"], "STALE"),
    ),
    admit(
        "readiness_older_than_snapshot",
        "READINESS_NOT_FROM_THIS_SNAPSHOT",
        snapshot=mutate(snap_loaded, ["generated_at"], "2026-11-26T09:00:06+08:00"),
    ),
    admit(
        "legacy_readiness_source_never_admits",
        "READINESS_NOT_AUTHORITATIVE",
        readiness={**ready_sim, "source": "LEGACY_ROBOT_READINESS"},
    ),
    admit(
        "localization_lost",
        "POSE_NOT_LIVE",
        snapshot=mutate(snap_loaded, ["pose", "localization"], "LOST"),
    ),
    # --- WEB-R1C independent review (R1C-4 #5): a freshly generated snapshot can still carry an
    # old pose observation; the pose itself must be fresh (and not from the future)
    admit(
        "R1C_5_fresh_snapshot_stale_pose_observation",
        "POSE_STALE",
        snapshot=mutate(snap_loaded, ["pose", "observed_at"], "2026-11-26T08:59:00+08:00"),
    ),
    admit(
        "R1C_5b_pose_observation_from_future",
        "POSE_FROM_FUTURE",
        snapshot=mutate(snap_loaded, ["pose", "observed_at"], "2026-11-26T09:10:00+08:00"),
    ),
]

# confirm_mission_success(request, task, snapshot, now): the vehicle claim is never enough
SUCCESS_AT = "2026-11-26T09:00:05+08:00"
task_succeeded = {
    **task_exec,
    "state": "SUCCEEDED",
    "waypoint_index": 2,
    "goal_id": GOAL2,
    "goals_used": [GOAL1, GOAL2],
    "succeeded_reported_at": SUCCESS_AT,
}
snap_arrived = copy.deepcopy(snap_loaded)
snap_arrived["pose"]["observed_at"] = "2026-11-26T09:00:06+08:00"
snap_arrived["pose"]["value"] = pose(8.05, 0.02, 0.05)
# WEB-R4 P0-03: stillness = >= 3 independent consecutive samples of the current boot on the
# mission's nav map, all after the claim (05.0) and fresh at NOW (07.0)
STILL_AT = [
    "2026-11-26T09:00:05.6+08:00",
    "2026-11-26T09:00:05.8+08:00",
    "2026-11-26T09:00:06+08:00",
]


def still(seq: int, at: str, **over) -> dict:
    return {
        "seq": seq,
        "boot_id": BOOT,
        "observed_at": at,
        "received_at": at,
        "linear_mps": 0.0,
        "angular_mps": 0.0,
        "map_code": nav["map_code"],
        "map_checksum": nav["map_checksum"],
        **over,
    }


EVIDENCE = [still(100 + i, at) for i, at in enumerate(STILL_AT)]
snap_arrived["motion"] = {
    "stationary": True,
    "quality": "LIVE",
    "observed_at": "2026-11-26T09:00:06+08:00",
    "evidence": EVIDENCE,
}
SUCCESS_NOW = "2026-11-26T09:00:07+08:00"


def success(
    name, expect, request=mreq, task=task_succeeded, snapshot=snap_arrived, now=SUCCESS_NOW
):
    return {
        "name": name,
        "request": request,
        "task": task,
        "snapshot": snapshot,
        "now": now,
        "expect": expect,
    }


feedback_vectors["success_cases"] = [
    success("arrived_still_in_tolerance_ok", "OK"),
    success("not_reported_succeeded", "NOT_REPORTED_SUCCEEDED", task={**task_exec}),
    success(
        "position_30cm_off",
        "POSITION_OUT_OF_TOLERANCE",
        snapshot=mutate(snap_arrived, ["pose", "value", "x"], 8.3),
    ),
    success(
        "yaw_off",
        "YAW_OUT_OF_TOLERANCE",
        snapshot=mutate(snap_arrived, ["pose", "value", "yaw"], 0.6),
    ),
    success("pose_stale", "POSE_STALE", now="2026-11-26T09:00:09+08:00"),
    success(
        "pose_before_claim",
        "POSE_PREDATES_CLAIM",
        task={**task_succeeded, "succeeded_reported_at": "2026-11-26T09:00:06.5+08:00"},
    ),
    success(
        "still_moving",
        "NOT_STATIONARY",
        snapshot=mutate(snap_arrived, ["motion", "stationary"], False),
    ),
    success(
        "stillness_unknown",
        "NOT_STATIONARY",
        snapshot=mutate(
            mutate(
                mutate(snap_arrived, ["motion", "quality"], "UNKNOWN"),
                ["motion", "stationary"],
                None,
            ),
            ["motion", "observed_at"],
            None,
        ),
    ),
    success(
        "other_nav_map",
        "NAV_MAP_MISMATCH",
        snapshot=mutate(snap_arrived, ["pose", "map_checksum"], "some-other-map-v9"),
    ),
    success(
        "link_offline",
        "LINK_NOT_ONLINE",
        snapshot=mutate(snap_arrived, ["link", "state"], "OFFLINE"),
    ),
    success(
        "final_waypoint_pass_through_only",
        "FINAL_WAYPOINT_NOT_STOP",
        request=mutate(mreq, ["route_snapshot", "waypoints", 2, "arrival"], "PASS_THROUGH"),
    ),
    # --- WEB-R1C independent review: 5 false accepts of draft.3 (R1C-4)
    success(
        "R1C_1_ancient_motion_observation_not_stationary_evidence",
        "MOTION_STALE",
        snapshot=mutate(snap_arrived, ["motion", "observed_at"], "2026-11-26T08:00:00+08:00"),
    ),
    success(
        # stillness sample is fresh (1.5 s old) but was taken BEFORE the vehicle claimed success
        "R1C_1b_motion_predates_claim",
        "MOTION_PREDATES_CLAIM",
        task={**task_succeeded, "succeeded_reported_at": "2026-11-26T09:00:06.2+08:00"},
        snapshot=mutate(
            mutate(snap_arrived, ["pose", "observed_at"], "2026-11-26T09:00:06.5+08:00"),
            ["motion", "observed_at"],
            "2026-11-26T09:00:05.5+08:00",
        ),
    ),
    success(
        "R1C_2_pose_observed_in_future",
        "POSE_FROM_FUTURE",
        snapshot=mutate(snap_arrived, ["pose", "observed_at"], "2026-11-26T09:10:00+08:00"),
    ),
    success(
        "R1C_2b_motion_observed_in_future",
        "MOTION_FROM_FUTURE",
        snapshot=mutate(snap_arrived, ["motion", "observed_at"], "2026-11-26T09:10:00+08:00"),
    ),
    success(
        "R1C_3_request_task_mission_mismatch",
        "MISSION_IDENTITY_MISMATCH",
        request=mutate(mreq, ["mission_id"], "f1000000-0000-4000-8000-0000000000ff"),
    ),
    success(
        "R1C_3b_request_task_command_mismatch",
        "MISSION_IDENTITY_MISMATCH",
        request=mutate(mreq, ["command_id"], COMMAND_OLD),
    ),
    success(
        "R1C_3c_request_task_vehicle_mismatch",
        "MISSION_IDENTITY_MISMATCH",
        task={**task_succeeded, "vehicle_id": "firebot-sim-r002-02"},
    ),
    success(
        "R1C_4_task_still_at_first_waypoint",
        "TARGET_WAYPOINT_NOT_REACHED",
        task={**task_succeeded, "waypoint_index": 0},
    ),
    success(
        "R1C_4b_task_waypoint_total_differs_from_request",
        "TARGET_WAYPOINT_NOT_REACHED",
        task={**task_succeeded, "waypoint_total": 4, "waypoint_index": 3},
    ),
]

# apply_scene_receipt(vehicle_scene, manifest, receipt): only the latest load on the current boot
scene_pub_v2 = copy.deepcopy(scene_pub)
scene_pub_v2["scene_version"] = 2
scene_pub_v2["digest"] = scene_digest(scene_pub_v2)
load_req_v2 = {
    **load_req,
    "load_id": LOAD_OTHER,
    "scene_version": 2,
    "scene_digest": scene_pub_v2["digest"],
}
receipt_v2 = {
    **receipt_ok,
    "receipt_id": "f4000000-0000-4000-8000-000000000002",
    "load_id": LOAD_OTHER,
    "scene_version": 2,
    "scene_digest": scene_pub_v2["digest"],
}


def vstate(latest, state="PENDING", boot=BOOT) -> dict:
    return {
        "current_boot_id": boot,
        "latest_request": latest,
        "state": state,
        "loaded_scene_id": None,
        "loaded_scene_version": None,
        "loaded_scene_digest": None,
    }


def st(name, expect, state, receipt, manifest=scene_pub, received_at=T1):
    # WEB-R4 P1-01: the SERVER receive time is part of every case
    return {
        "name": name,
        "vehicle_scene": state,
        "manifest": manifest,
        "receipt": receipt,
        "received_at": received_at,
        "expect": expect,
    }


receipt_vectors["state_cases"] = [
    st("latest_load_confirmed_ok", "OK", vstate(load_req), receipt_ok),
    st(
        "old_load_receipt_after_newer_request",
        "RECEIPT_STALE_LOAD",
        vstate(load_req_v2),
        receipt_ok,
        scene_pub_v2,
    ),
    st(
        "duplicate_after_final",
        "RECEIPT_ALREADY_FINAL",
        vstate(load_req, "LOADED_CONFIRMED"),
        receipt_ok,
    ),
    st(
        "same_scene_version_other_digest",
        "RECEIPT_DIGEST_MISMATCH",
        vstate(load_req),
        mutate(receipt_ok, ["scene_digest"], "0" * 64),
    ),
    st(
        "receipt_from_previous_boot",
        "RECEIPT_STALE_BOOT_ID",
        vstate(load_req, boot=BOOT_OLD),
        receipt_ok,
    ),
    st("rejected_receipt_is_final", "RECEIPT_REJECTED", vstate(load_req), receipt_rej),
    # WEB-R2 R2-3 (OWNER repro): old boot + 2020 timestamp REJECTED must NOT finalise the load
    st(
        "R2_rejected_old_boot_2020_is_not_applied",
        "RECEIPT_STALE_BOOT_ID",
        vstate(load_req),
        mutate(
            mutate(receipt_rej, ["boot_id"], BOOT_OLD),
            ["reported_at"],
            "2020-01-01T00:00:00+08:00",
        ),
    ),
    st(
        "R2_rejected_2020_current_boot_is_not_applied",
        "RECEIPT_OUTSIDE_LOAD_WINDOW",
        vstate(load_req),
        mutate(receipt_rej, ["reported_at"], "2020-01-01T00:00:00+08:00"),
    ),
    st("newer_load_confirmed_ok", "OK", vstate(load_req_v2), receipt_v2, scene_pub_v2),
]

# ---------------------------------------------------------------- WEB-R4 independent review
# Function-level false accepts of R3 (b114b4f) pinned as vectors; each was True/OK before R4.
fb_cancel_queued = {
    **fb_accepted,
    "seq": 1,
    "state": "CANCELLED",
    "phase": "CANCELLED",
    "goal_id": None,
}
feedback_vectors["apply_cases"] += [
    apply_case(
        "R4_P0_02_feedback_of_previous_boot_session",
        "BOOT_NOT_CURRENT",
        {**fb, "seq": 22},
        current_boot_id="1b1b1b1b-0a9e-4b8c-8d7e-1f2a3b4c5d6e",
    ),
    apply_case(
        "R4_P0_02_current_boot_unknown", "BOOT_UNKNOWN", {**fb, "seq": 22}, current_boot_id=None
    ),
    apply_case(
        "R4_P1_02_queued_mission_cancel_confirmed_ok",
        "OK",
        fb_cancel_queued,
        task=task_dispatched,
    ),
    apply_case(
        "R4_P1_02_accept_after_request_expired",
        "MISSION_EXPIRED",
        fb_accepted,
        task={**task_dispatched, "expires_at": "2026-11-26T09:00:05+08:00"},
    ),
    apply_case(
        "R4_P1_02_cancel_after_request_expired_still_ends_it",
        "OK",
        fb_cancel_queued,
        task={**task_dispatched, "expires_at": "2026-11-26T09:00:05+08:00"},
    ),
]


def ev(*samples) -> dict:
    return mutate(snap_arrived, ["motion", "evidence"], list(samples))


feedback_vectors["success_cases"] += [
    success(
        "R4_P0_03_single_zero_speed_frame",
        "STATIONARY_EVIDENCE_INSUFFICIENT",
        snapshot=ev(EVIDENCE[-1]),
    ),
    success(
        "R4_P0_03_no_evidence_at_all",
        "STATIONARY_EVIDENCE_INSUFFICIENT",
        snapshot=mutate(snap_arrived, ["motion", "evidence"], None, delete=True),
    ),
    success(
        "R4_P0_03_same_frame_read_three_times",
        "STATIONARY_EVIDENCE_NOT_INDEPENDENT",
        snapshot=ev(EVIDENCE[-1], EVIDENCE[-1], EVIDENCE[-1]),
    ),
    success(
        "R4_P0_03_one_moving_frame_in_window",
        "NOT_STATIONARY",
        snapshot=ev(EVIDENCE[0], {**EVIDENCE[1], "linear_mps": 0.2}, EVIDENCE[2]),
    ),
    success(
        "R4_P0_03_speed_unknown_in_window",
        "STATIONARY_EVIDENCE_INVALID",
        snapshot=ev(EVIDENCE[0], {**EVIDENCE[1], "angular_mps": None}, EVIDENCE[2]),
    ),
    success(
        "R4_P0_03_evidence_from_previous_boot",
        "STATIONARY_EVIDENCE_BOOT_MISMATCH",
        snapshot=ev({**EVIDENCE[0], "boot_id": BOOT_OLD}, EVIDENCE[1], EVIDENCE[2]),
    ),
    success(
        "R4_P0_03_evidence_on_other_map",
        "STATIONARY_EVIDENCE_MAP_MISMATCH",
        snapshot=ev(EVIDENCE[0], {**EVIDENCE[1], "map_code": "OTHER_MAP"}, EVIDENCE[2]),
    ),
    success(
        "R4_P0_03_evidence_before_claim",
        "MOTION_PREDATES_CLAIM",
        snapshot=ev(still(99, "2026-11-26T09:00:04.9+08:00"), EVIDENCE[1], EVIDENCE[2]),
    ),
    success(
        "R4_P0_03_window_too_long",
        "MOTION_STALE",
        task={**task_succeeded, "succeeded_reported_at": "2026-11-26T09:00:00+08:00"},
        snapshot=ev(still(99, "2026-11-26T09:00:01+08:00"), EVIDENCE[1], EVIDENCE[2]),
    ),
    success(
        "R4_P0_04_other_map_code_same_checksum",
        "NAV_MAP_MISMATCH",
        snapshot=mutate(snap_arrived, ["pose", "map_code"], "OTHER_MAP"),
    ),
    success(
        "R4_P0_04_request_without_map_code",
        "NAV_MAP_IDENTITY_INCOMPLETE",
        request=mutate(mreq, ["nav_map_code"], None, delete=True),
    ),
]
# ---------------------------------------------------------------- WEB-R4-HF1 independent review
# Three stillness false accepts of R4 (3a2f124), each True/OK before HF1.
_MS = [
    "2026-11-26T09:00:05.998+08:00",
    "2026-11-26T09:00:05.999+08:00",
    "2026-11-26T09:00:06+08:00",
]
feedback_vectors["success_cases"] += [
    success(
        "HF1_1_three_frames_1ms_apart",
        "STATIONARY_EVIDENCE_TOO_DENSE",
        snapshot=ev(*[still(200 + i, at) for i, at in enumerate(_MS)]),
    ),
    success(
        "HF1_2_received_24h_in_the_future",
        "STATIONARY_EVIDENCE_RECEIVED_INVALID",
        snapshot=ev(
            EVIDENCE[0], EVIDENCE[1], {**EVIDENCE[2], "received_at": "2026-11-27T09:00:06+08:00"}
        ),
    ),
    success(
        "HF1_3_received_24h_before_observation",
        "STATIONARY_EVIDENCE_RECEIVED_INVALID",
        snapshot=ev(
            EVIDENCE[0], EVIDENCE[1], {**EVIDENCE[2], "received_at": "2026-11-25T09:00:06+08:00"}
        ),
    ),
    success(
        "HF1_4_span_shorter_than_two_periods",
        "STATIONARY_EVIDENCE_SPAN_TOO_SHORT",
        snapshot=ev(
            *[
                still(300 + i, at)
                for i, at in enumerate(
                    [
                        "2026-11-26T09:00:05.88+08:00",
                        "2026-11-26T09:00:05.94+08:00",
                        "2026-11-26T09:00:06+08:00",
                    ]
                )
            ]
        ),
    ),
    success(
        "HF1_5_received_order_regresses",
        "STATIONARY_EVIDENCE_RECEIVED_INVALID",
        snapshot=ev(
            EVIDENCE[0],
            {**EVIDENCE[1], "received_at": "2026-11-26T09:00:05.5+08:00"},
            EVIDENCE[2],
        ),
    ),
]

readiness_vectors["admission_cases"] += [
    admit(
        "R4_P0_04_admission_other_map_code_same_checksum",
        "NAV_MAP_MISMATCH",
        snapshot=mutate(snap_loaded, ["pose", "map_code"], "OTHER_MAP"),
    ),
]
receipt_vectors["state_cases"] += [
    st(
        "R4_P1_01_receipt_received_after_load_expired",
        "RECEIPT_RECEIVED_AFTER_EXPIRY",
        vstate(load_req),
        receipt_ok,
        received_at="2026-11-26T10:00:00+08:00",
    ),
    st(
        "R4_P1_01_receipt_received_exactly_at_expiry_ok",
        "OK",
        vstate(load_req),
        receipt_ok,
        received_at=T_LOAD_EXP,
    ),
]

ALL = {
    "VehicleSnapshot": snapshot_vectors,
    "OperationReadiness": readiness_vectors,
    "SceneManifest": scene_vectors,
    "SceneLoadRequest": load_request_vectors,
    "SceneLoadReceipt": receipt_vectors,
    "MissionRequest": mission_vectors,
    "MissionFeedback": feedback_vectors,
    "DeviceOperation": device_vectors,
    "AlarmEvent": alarm_vectors,
    "NavigationDiagnostics": nav_vectors,
}


def write_handoff() -> None:
    """Slim, machine-readable VM CC handoff index (core tier only; extensions never block nav)."""
    import hashlib

    here = Path(__file__).resolve().parent
    schema = here / "firebot-web-v2.1.contracts.schema.json"
    tiers = {k: v.get("x-tier") for k, v in json.loads(schema.read_text("utf-8"))["$defs"].items()}

    def sha(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    core = [k for k, t in tiers.items() if t in ("core", "core-optional")]
    index = {
        "contract_version": CV,
        "status": "DRAFT_NOT_FROZEN",
        "schema": {"path": schema.name, "sha256": sha(schema)},
        "core_contracts": core,
        "extension_contracts": [k for k, t in tiers.items() if t == "extension"],
        "vehicle_must_implement": ["SceneLoadReceipt", "MissionFeedback", "NavigationDiagnostics"],
        "platform_sends": ["SceneLoadRequest", "MissionRequest"],
        "case_files": {
            name: {
                "path": f"vectors/{name}.vectors.json",
                "sha256": sha(OUT / f"{name}.vectors.json"),
                "case_sets": sorted(ALL[name].keys()),
            }
            for name in core
        },
        "rules": {
            "feedback": "services/contracts_v21.py:apply_feedback",
            "scene_load": "services/contracts_v21.py:scene_load_confirms",
            "admission": "services/contracts_v21.py:mission_admissible",
            "thresholds": "services/contracts_v21.py:threshold_alarms",
        },
        "wire_mapping_1_3": {
            "MissionRequest": "robot/{vehicle_id}/command cmd=patrol, params.mission_kind, "
            "params.execution_gen, params.scene_id/scene_version/scene_digest/map_checksum",
            "MissionFeedback": "robot/{vehicle_id}/task_status + goal_id, command_id, "
            "execution_gen "
            "(1.3 extension, NOT FROZEN)",
            "SceneLoadRequest": "proposed robot/{vehicle_id}/scene (NOT FROZEN)",
            "SceneLoadReceipt": "proposed robot/{vehicle_id}/scene_receipt (NOT FROZEN)",
            "pose": "1.3 theta == contract yaw (rad, frame map, CCW from +X)",
        },
        "sim_namespace": "firebot-sim-*",
        "freshness_s": {"feedback_max_age": 10, "snapshot_max_age": 5, "clock_skew": 2},
    }
    out = here / "handoff"
    out.mkdir(exist_ok=True)
    # newline="\n"：Windows 文本模式默认把 \n 翻译成 \r\n，导致跨平台再生字节不一致
    # （handoff.json 记录 sha256 对拍；5cb496b 曾因此写入 CRLF 哈希使 CI 失败）。
    (out / "handoff.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n"
    )


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, vec in ALL.items():
        (OUT / f"{name}.vectors.json").write_text(
            json.dumps(vec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
    print("written", len(ALL), "vector files ->", OUT)
    write_handoff()

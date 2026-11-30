"""WEB-R1C R1C-4: isolated SIM ingress for the V2.1 contracts (SceneLoadReceipt, MissionFeedback).

Only the reviewed contract functions decide (services/contracts_v21.py): apply_scene_receipt,
apply_feedback, confirm_mission_success. This module only maps them onto persistence.

Isolation: topics live in `_sim/v21/{vehicle}/{kind}`; mqtt-ingress subscribes to them ONLY when
FIREBOT_DEPLOYMENT_ENV=SIM, and every handler re-checks SIM env + firebot-sim-* namespace +
environment=SIM in the payload. No platform->vehicle publish exists here (no new downlink).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from app.core.config import get_settings, is_synthetic_namespace
from app.core.events import get_redis
from app.db.models import (
    Map,
    MapVersion,
    Robot,
    SceneLoadReceiptRow,
    SceneLoadRequest,
    Task,
    TaskEvent,
)
from sqlalchemy import select

from services import contracts_v21 as c

TOPIC_PREFIX = "_sim/v21/"
KINDS = ("mission_feedback", "scene_receipt")
SIM_MISSION_TYPE = "SIM_V21_MISSION"
UNCONFIRMED = "SUCCEEDED_UNCONFIRMED"
# WEB-R4 P1-02: an exceptional mission is NEVER silently ended. It becomes NEEDS_REVIEW (not
# terminal: it keeps blocking new motion tasks) until an authorised operator closes it through the
# controlled disposition entry, which itself requires fresh platform stillness evidence.
NEEDS_REVIEW = "NEEDS_REVIEW"
REVIEW_PHASES = (
    "INTERRUPTED_REBOOT",
    "CONFIRM_TIMEOUT",
    "CANCEL_UNCONFIRMED",
    "TERMINAL_STOP_UNVERIFIED",
    "EXPIRED_UNCLAIMED_UNVERIFIED",
)
TERMINAL_STATUSES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
CONFIRM_TIMEOUT_S = 30.0
CANCEL_CONFIRM_TIMEOUT_S = 30.0
MOTION_WINDOW = 5


class SimIngressRefused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def sim_enabled() -> bool:
    return get_settings().firebot_deployment_env == "SIM"


def _guard(robot: Robot | None, payload: dict[str, Any]) -> Robot:
    if not sim_enabled():
        raise SimIngressRefused("SIM_INGRESS_DISABLED")
    if robot is None:
        raise SimIngressRefused("UNKNOWN_VEHICLE")
    if not is_synthetic_namespace(robot.vehicle_id) or payload.get("environment") != "SIM":
        raise SimIngressRefused("ENV_MISMATCH")
    if payload.get("vehicle_id") != robot.vehicle_id:
        raise SimIngressRefused("VEHICLE_MISMATCH")
    return robot


def _count(code: str) -> None:
    get_redis().hincrby("metrics:sim_v21", code, 1)


# ---------------------------------------------------------------- scene load receipt
def _manifest(db, version: MapVersion) -> dict[str, Any]:
    from app.modules.scenes.router import _verified_asset_bytes

    doc, _ = c.split_scene_asset(json.loads(_verified_asset_bytes(db, version)))
    return doc


def handle_scene_receipt(db, robot: Robot | None, receipt: dict[str, Any], now: datetime) -> str:
    robot = _guard(robot, receipt)
    c.validate("SceneLoadReceipt", receipt)
    latest = db.get(SceneLoadRequest, robot.latest_scene_load_id or "")
    if latest is None:
        return "RECEIPT_NO_LOAD_REQUEST"
    state = "PENDING" if latest.state == "PENDING" else latest.state
    vehicle_scene = {
        "current_boot_id": robot.boot_id,
        "latest_request": latest.payload_json,
        "state": state,
    }
    manifest = _manifest(db, db.get(MapVersion, latest.map_version_id))
    applied, code, nxt = c.apply_scene_receipt(vehicle_scene, manifest, receipt, received_at=now)
    if not applied:
        _count(code)
        if code == "RECEIPT_RECEIVED_AFTER_EXPIRY" and latest.state == "PENDING":
            latest.state = "EXPIRED"  # WEB-R4 P1-01: the request is over; a new load is needed
        return code  # stale / duplicate / mismatching receipts never overwrite anything
    db.add(
        SceneLoadReceiptRow(
            receipt_id=receipt["receipt_id"],
            load_id=receipt["load_id"],
            robot_id=robot.id,
            boot_id=receipt["boot_id"],
            seq=receipt["seq"],
            result=receipt["result"],
            reason_code=receipt.get("reason_code"),
            loaded_at=datetime.fromisoformat(receipt["loaded_at"])
            if receipt.get("loaded_at")
            else None,
            reported_at=datetime.fromisoformat(receipt["reported_at"]),
            received_at=now,
            confirm_code=code,
            payload_json=receipt,
        )
    )
    latest.state = nxt["state"]
    if nxt["state"] == "LOADED_CONFIRMED":
        robot.loaded_scene_version_id = latest.map_version_id
        robot.loaded_scene_digest = manifest["digest"]
        robot.loaded_scene_boot_id = robot.boot_id
    return code


def expire_scene_loads(db, robot: Robot, now: datetime) -> int:
    """WEB-R4 P1-01: a PENDING load request past its expiry is EXPIRED (never pending forever)."""
    rows = db.scalars(
        select(SceneLoadRequest).where(
            SceneLoadRequest.robot_id == robot.id,
            SceneLoadRequest.state == "PENDING",
            SceneLoadRequest.expires_at < now,
        )
    ).all()
    for row in rows:
        row.state = "EXPIRED"
    return len(rows)


def clear_loaded_scene(robot: Robot) -> None:
    """A reboot voids the vehicle's loaded scene (it must be re-loaded and re-confirmed)."""
    robot.loaded_scene_version_id = None
    robot.loaded_scene_digest = None
    robot.loaded_scene_boot_id = None


def scene_state(robot: Robot, db) -> dict[str, Any]:
    if robot.loaded_scene_version_id and robot.loaded_scene_boot_id == robot.boot_id:
        version = db.get(MapVersion, robot.loaded_scene_version_id)
        return {
            "loaded_scene_id": version.id,
            "loaded_scene_version": version.revision,
            "loaded_scene_digest": robot.loaded_scene_digest,
            "load_state": "LOADED_CONFIRMED",
        }
    pending = db.get(SceneLoadRequest, robot.latest_scene_load_id or "")
    if (
        pending is not None
        and pending.state == "PENDING"
        and pending.expires_at >= datetime.now(UTC)  # an expired request is not "pending"
    ):
        return {
            "loaded_scene_id": None,
            "loaded_scene_version": None,
            "loaded_scene_digest": None,
            "load_state": "LOAD_PENDING",
        }
    return {
        "loaded_scene_id": None,
        "loaded_scene_version": None,
        "loaded_scene_digest": None,
        "load_state": "NONE",
    }


# ---------------------------------------------------------------- motion evidence window
def motion_sample(msg: dict[str, Any], observed: datetime, received: datetime) -> dict[str, Any]:
    """One independent location observation (WEB-R4 P0-03). Speeds stay None when unknown."""
    return {
        "seq": msg.get("seq"),
        "boot_id": msg.get("boot_id"),
        "observed_at": observed.isoformat(),
        "received_at": received.isoformat(),
        "linear_mps": msg.get("linear_speed"),
        "angular_mps": msg.get("angular_speed"),
        "map_code": msg.get("map_code"),
        "map_checksum": msg.get("map_checksum"),
    }


def advance_motion_window(
    window: list[dict[str, Any]] | None, sample: dict[str, Any]
) -> list[dict[str, Any]]:
    """Consecutive samples of ONE boot on ONE map, strictly increasing seq and observation time.

    - the same frame again (same seq + observation): ignored, it is not new evidence
    - reboot, map change, sequence or clock regression: the window restarts from this sample
    """
    window = list(window or [])
    if not window:
        return [sample]
    last = window[-1]
    if sample["seq"] == last["seq"] and sample["observed_at"] == last["observed_at"]:
        return window
    if (
        sample["boot_id"] != last["boot_id"]
        or sample["map_code"] != last["map_code"]
        or sample["map_checksum"] != last["map_checksum"]
        or not isinstance(sample["seq"], int)
        or not isinstance(last["seq"], int)
        or sample["seq"] <= last["seq"]
        or datetime.fromisoformat(sample["observed_at"])
        <= datetime.fromisoformat(last["observed_at"])
    ):
        return [sample]
    return (window + [sample])[-MOTION_WINDOW:]


# ---------------------------------------------------------------- platform VehicleSnapshot
def loaded_nav_map(db, robot: Robot) -> dict[str, Any] | None:
    """Nav-map identity of the scene confirmed loaded on the vehicle's CURRENT boot."""
    if not robot.loaded_scene_version_id or robot.loaded_scene_boot_id != robot.boot_id:
        return None
    version = db.get(MapVersion, robot.loaded_scene_version_id)
    map_row = db.get(Map, version.map_id) if version else None
    if version is None or map_row is None:
        return None
    return {"map_code": map_row.code, "map_checksum": version.nav_map_checksum}


def vehicle_snapshot(
    db, robot: Robot, now: datetime, *, nav_map: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The platform's OWN view of the vehicle (Redis latest from ingress + DB).

    WEB-R4 P0-04: the pose is LIVE only when the vehicle's reported navigation map is the SAME
    map (map_code + map_checksum) as ``nav_map`` — the frozen mission map when confirming, the
    published manifest's map when admitting, else the scene loaded on the current boot. R3 passed
    a hard-coded "MATCH" here, so another map with the same checksum could confirm a mission."""
    from app.modules.scenes import console, pose_quality

    raw = get_redis().get(f"robot:{robot.vehicle_id}:latest")
    latest = json.loads(raw) if raw else {}
    target = nav_map if nav_map is not None else loaded_nav_map(db, robot)
    identity = pose_quality.map_identity(latest, target)
    quality = pose_quality.pose_quality(
        robot, latest, identity["state"], now=now, stale_s=console.stale_seconds(db, robot)
    )
    live = quality["state"] == "LIVE"
    observed = quality["observed_at"]
    pose_value = (
        {"x": quality["x"], "y": quality["y"], "yaw": quality["theta"], "frame_id": "map"}
        if live
        else None
    )
    # motion: the per-sample window kept by ingress; only samples of the CURRENT boot count
    evidence = [
        sample
        for sample in latest.get("motion_samples") or []
        if robot.boot_id and sample.get("boot_id") == robot.boot_id
    ][-MOTION_WINDOW:]
    newest = evidence[-1] if evidence else None
    linear = newest.get("linear_mps") if newest else None
    angular = newest.get("angular_mps") if newest else None
    stationary = (
        abs(float(linear)) < c.STATIONARY_LINEAR_MPS
        and abs(float(angular)) < c.STATIONARY_ANGULAR_RADPS
        if live and linear is not None and angular is not None
        else None
    )
    active = db.scalar(
        select(Task.parameters_json["mission_id"].as_string()).where(
            Task.robot_id == robot.id,
            Task.type == SIM_MISSION_TYPE,
            Task.status.not_in(TERMINAL_STATUSES),
        )
    )
    return {
        "contract_version": c.CONTRACT_VERSION,
        "kind": "VehicleSnapshot",
        "vehicle_id": robot.vehicle_id,
        "environment": "SIM" if is_synthetic_namespace(robot.vehicle_id) else "REAL",
        "generated_at": now.isoformat(),
        "boot_id": robot.boot_id,
        "link": {
            "state": robot.online_state
            if robot.online_state in ("ONLINE", "STALE", "OFFLINE")
            else "UNKNOWN",
            "last_seen_at": robot.last_seen_at.isoformat() if robot.last_seen_at else None,
            "latency_ms": None,
        },
        "pose": {
            "quality": "LIVE" if live else "UNKNOWN",
            "observed_at": observed if live else None,
            "value": pose_value,
            "localization": (latest.get("localization_status") if live else "UNKNOWN")
            if (latest.get("localization_status") in ("OK", "DEGRADED", "LOST", "UNKNOWN"))
            else "UNKNOWN",
            "map_code": latest.get("map_code") if live else None,
            "map_version": latest.get("map_version") if live else None,
            "map_checksum": latest.get("map_checksum") if live else None,
        },
        "battery_pct": {"value": None, "quality": "UNKNOWN", "observed_at": None},
        "estop": {"active": None, "quality": "UNKNOWN", "observed_at": None},
        "active_mission_id": active,
        "scene": scene_state(robot, db),
        "motion": {
            "stationary": stationary,
            "quality": "LIVE" if stationary is not None else "UNKNOWN",
            # the motion sample's OWN observation time (R3 reused the pose time here)
            "observed_at": newest["observed_at"] if newest and stationary is not None else None,
            "evidence": evidence if live else [],
        },
    }


# ---------------------------------------------------------------- mission feedback
STATUS = {
    "ACCEPTED": "ACCEPTED",
    "EXECUTING": "EXECUTING",
    "WAITING_OBSTACLE": "EXECUTING",
    "PAUSED": "EXECUTING",
    "SUCCEEDED": "EXECUTING",  # until the platform confirms it with its own evidence
    "FAILED": "FAILED",
    "REJECTED": "FAILED",
    "CANCELLED": "CANCELLED",
}


def _event(db, task: Task, payload: dict[str, Any]) -> None:
    db.add(
        TaskEvent(
            task_id=task.id,
            status=task.status,
            phase=task.phase,
            progress=task.progress,
            payload_json=payload,
        )
    )


def handle_mission_feedback(db, robot: Robot | None, fb: dict[str, Any], now: datetime) -> str:
    robot = _guard(robot, fb)
    c.validate("MissionFeedback", fb)
    task = db.scalar(
        select(Task)
        .where(
            Task.robot_id == robot.id,
            Task.type == SIM_MISSION_TYPE,
            Task.parameters_json["mission_id"].as_string() == fb["mission_id"],
        )
        .with_for_update()
    )
    if task is None:
        _count("MISSION_UNKNOWN")
        return "MISSION_UNKNOWN"
    params = dict(task.parameters_json)
    if task.status in TERMINAL_STATUSES:
        # e.g. expired unclaimed / closed after review: refused AND recorded like any rejection
        ok, code, nxt = False, "TASK_ALREADY_TERMINAL", params["v21"]
    else:
        # WEB-R4 P0-02: the vehicle's CURRENT boot is part of the decision (old session refused)
        ok, code, nxt = c.apply_feedback(params["v21"], fb, now=now, current_boot_id=robot.boot_id)
    if not ok:
        _count(code)
        rejected = dict(params.get("rejected") or {})
        rejected[code] = rejected.get(code, 0) + 1
        params["rejected"] = rejected
        task.parameters_json = params
        return code
    params["v21"] = nxt
    in_review = task.status == NEEDS_REVIEW
    terminal = nxt["state"] in ("FAILED", "REJECTED", "CANCELLED")
    if terminal:
        # WEB-R4-HF1-2: the executor's terminal report is a CLAIM. It ends the mission (and so
        # frees the vehicle for new motion) only with the platform's own stillness evidence
        # observed after the claim; otherwise NEEDS_REVIEW (TERMINAL_STOP_UNVERIFIED) until it.
        params["pending_terminal"] = {
            "status": STATUS[nxt["state"]],
            "phase": nxt["state"],
            "failure_code": fb.get("failure_code"),
            "since": fb["observed_at"],
            "claimed_at": now.isoformat(),
        }
        if nxt["state"] == "CANCELLED":
            params["cancel_reported_at"] = now.isoformat()
        task.progress = float(nxt.get("progress") or 0)
        task.parameters_json = params
        _event(db, task, {"feedback_seq": fb["seq"], "state": nxt["state"], "code": code})
        if not _settle(db, robot, task, now):
            _to_review(db, task, "TERMINAL_STOP_UNVERIFIED", now, reported=nxt["state"])
        return code
    if in_review and not terminal:
        # still under review: record the vehicle's report, keep the review flag (no silent reset)
        params.setdefault("review", {})["last_vehicle_state"] = nxt["state"]
    else:
        task.status = STATUS[nxt["state"]]
        task.phase = nxt["state"] if nxt["state"] != "SUCCEEDED" else UNCONFIRMED
    task.progress = float(nxt.get("progress") or 0)
    if nxt["state"] == "EXECUTING" and task.started_at is None:
        task.started_at = now
    task.parameters_json = params
    _event(db, task, {"feedback_seq": fb["seq"], "state": nxt["state"], "code": code})
    if nxt["state"] == "SUCCEEDED" and not in_review:
        params.setdefault("succeeded_claim_received_at", now.isoformat())
        task.parameters_json = params
        confirm_pending(db, robot, now, task=task)
    return code


def _request_nav_map(request: dict[str, Any]) -> dict[str, Any] | None:
    if not request.get("nav_map_code"):
        return None  # historical request without frozen map_code: never confirmable (P0-04)
    return {"map_code": request["nav_map_code"], "map_checksum": request["nav_map_checksum"]}


def confirm_pending(db, robot: Robot, now: datetime, task: Task | None = None) -> str | None:
    """Platform-side success confirmation; retried on each fresh location sample."""
    task = task or db.scalar(
        select(Task).where(
            Task.robot_id == robot.id,
            Task.type == SIM_MISSION_TYPE,
            Task.phase == UNCONFIRMED,
        )
    )
    if task is None:
        return None
    params = dict(task.parameters_json)
    request = params["request"]
    snapshot = vehicle_snapshot(db, robot, now, nav_map=_request_nav_map(request))
    ok, code = c.confirm_mission_success(request, params["v21"], snapshot, now=now)
    params["confirm_code"] = code
    if ok:
        task.status, task.phase, task.progress = "SUCCEEDED", "COMPLETED", 100
        task.completed_at = now
        params["terminal_evidence"] = {
            "pose": snapshot["pose"],
            "stationary_samples": snapshot["motion"]["evidence"][-c.STATIONARY_MIN_FRAMES :],
            "confirmed_at": now.isoformat(),
        }
        _event(db, task, {"confirmed": True, "code": code})
    task.parameters_json = params
    return code


# ---------------------------------------------------------------- terminal stop evidence (HF1-2)
def platform_stillness(
    robot: Robot, now: datetime, since: datetime | None
) -> tuple[bool, str, list[dict[str, Any]]]:
    """The platform's OWN proof that the vehicle stands still now: >= 3 independent fresh frames
    of the CURRENT boot on one map (contract stationary_evidence), observed after ``since``."""
    if robot.online_state != "ONLINE" or not robot.boot_id:
        return False, "VEHICLE_NOT_ONLINE", []
    raw = get_redis().get(f"robot:{robot.vehicle_id}:latest")
    latest = json.loads(raw) if raw else {}
    window = latest.get("motion_samples") or []
    ref = window[-1] if window else {}
    ok, code = c.stationary_evidence(
        window,
        boot_id=robot.boot_id,
        map_code=ref.get("map_code"),
        map_checksum=ref.get("map_checksum"),
        since=since,
        now=now,
    )
    return ok, code, window[-c.STATIONARY_MIN_FRAMES :]


def _settle(db, robot: Robot, task: Task, now: datetime) -> bool:
    """Close a pending terminal claim when the platform sees the vehicle still after it."""
    params = dict(task.parameters_json)
    pending = params.get("pending_terminal")
    if not pending:
        return False
    since = datetime.fromisoformat(pending["since"]) if pending.get("since") else None
    ok, code, window = platform_stillness(robot, now, since)
    params["pending_terminal"] = {**pending, "last_evidence_code": code}
    if not ok:
        task.parameters_json = params
        return False
    params["terminal_stop_evidence"] = {
        "stationary_samples": window,
        "confirmed_at": now.isoformat(),
    }
    if pending["status"] == "CANCELLED":
        params["cancel_confirmed_at"] = now.isoformat()
    task.status, task.phase = pending["status"], pending["phase"]
    task.failure_code = pending.get("failure_code") or task.failure_code
    task.completed_at = now
    task.parameters_json = params
    _event(db, task, {"terminal_settled": pending["phase"], "evidence": "STATIONARY_3_FRAMES"})
    return True


def settle_pending_terminal(db, robot: Robot, now: datetime) -> list[str]:
    """Retried on each fresh location sample (ingress) and every worker cycle."""
    done = []
    for task in _open_missions(db, robot):
        if task.status == NEEDS_REVIEW and (task.parameters_json or {}).get("pending_terminal"):
            if _settle(db, robot, task, now):
                done.append(task.id)
    return done


# ---------------------------------------------------------------- lifecycle (WEB-R4 P1-02)
def _to_review(db, task: Task, phase: str, now: datetime, **detail: Any) -> None:
    params = dict(task.parameters_json)
    params["review"] = {
        "phase": phase,
        "since": now.isoformat(),
        "previous_status": task.status,
        "previous_phase": task.phase,
        **detail,
    }
    task.status, task.phase = NEEDS_REVIEW, phase
    task.parameters_json = params
    _event(db, task, {"review": phase, **detail})


def _open_missions(db, robot: Robot) -> list[Task]:
    return list(
        db.scalars(
            select(Task)
            .where(
                Task.robot_id == robot.id,
                Task.type == SIM_MISSION_TYPE,
                Task.status.not_in(TERMINAL_STATUSES),
            )
            .with_for_update()
        ).all()
    )


def interrupt_on_reboot(db, robot: Robot, new_boot_id: str, now: datetime) -> int:
    """WEB-R4 P0-02: a vehicle reboot interrupts every open mission of the old session.

    The platform does NOT know whether the vehicle stopped: the mission is neither SUCCEEDED nor
    silently CANCELLED — it becomes NEEDS_REVIEW (still blocking new motion tasks)."""
    count = 0
    for task in _open_missions(db, robot):
        if task.status == NEEDS_REVIEW and task.phase == "INTERRUPTED_REBOOT":
            continue
        if (task.parameters_json.get("v21") or {}).get("boot_id") == new_boot_id:
            continue
        _to_review(db, task, "INTERRUPTED_REBOOT", now, new_boot_id=new_boot_id)
        count += 1
    return count


def sweep_missions(db, robot: Robot, now: datetime) -> list[str]:
    """Periodic lifecycle closure (task-worker every cycle; also before admission).

    - DISPATCHED past request expiry with no acceptance -> FAILED / EXPIRED_UNCLAIMED (the
      executor can no longer start it: late ACCEPTED is refused MISSION_EXPIRED)
    - vehicle claimed SUCCEEDED but the platform could not confirm within CONFIRM_TIMEOUT_S ->
      NEEDS_REVIEW / CONFIRM_TIMEOUT (with the last confirm code as the reason)
    - cancel requested but not confirmed within CANCEL_CONFIRM_TIMEOUT_S -> NEEDS_REVIEW /
      CANCEL_UNCONFIRMED
    Nothing here ever declares an unknown motion state "safely stopped"."""
    changed: list[str] = []
    expire_scene_loads(db, robot, now)
    changed += [f"{x}:TERMINAL_SETTLED" for x in settle_pending_terminal(db, robot, now)]
    for task in _open_missions(db, robot):
        params = dict(task.parameters_json)
        v21, request = params.get("v21") or {}, params.get("request") or {}
        if task.status == NEEDS_REVIEW:
            continue
        expires = request.get("expires_at")
        if v21.get("state") == "DISPATCHED" and expires and now > datetime.fromisoformat(expires):
            # WEB-R4-HF1-2: no ACCEPTED is NOT proof that nothing moved. The late ACCEPTED is
            # refused (MISSION_EXPIRED); the mission ends only with platform stillness evidence
            # observed after the expiry, else NEEDS_REVIEW until it (or a disposition).
            params["pending_terminal"] = {
                "status": "FAILED",
                "phase": "EXPIRED_UNCLAIMED",
                "failure_code": "MISSION_DISPATCH_EXPIRED",
                "since": expires,
                "claimed_at": now.isoformat(),
            }
            task.failure_message = "执行器未在任务有效期内领取"
            task.parameters_json = params
            if _settle(db, robot, task, now):
                changed.append(f"{task.id}:EXPIRED_UNCLAIMED")
            else:
                _to_review(db, task, "EXPIRED_UNCLAIMED_UNVERIFIED", now)
                changed.append(f"{task.id}:EXPIRED_UNCLAIMED_UNVERIFIED")
            continue
        claim = v21.get("succeeded_reported_at")
        if (
            task.phase == UNCONFIRMED
            and claim
            and (now - datetime.fromisoformat(claim)).total_seconds() > CONFIRM_TIMEOUT_S
        ):
            _to_review(
                db, task, "CONFIRM_TIMEOUT", now, last_confirm_code=params.get("confirm_code")
            )
            changed.append(f"{task.id}:CONFIRM_TIMEOUT")
            continue
        asked = params.get("cancel_requested_at")
        if (
            asked
            and v21.get("state") != "DISPATCHED"
            and (now - datetime.fromisoformat(asked)).total_seconds() > CANCEL_CONFIRM_TIMEOUT_S
        ):
            _to_review(db, task, "CANCEL_UNCONFIRMED", now, cancel_requested_at=asked)
            changed.append(f"{task.id}:CANCEL_UNCONFIRMED")
    return changed


class DispositionRefused(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


def dispose_mission(
    db, robot: Robot, task: Task, *, operator_id: str, note: str, now: datetime
) -> dict[str, Any]:
    """Controlled close of a NEEDS_REVIEW mission (no service restart, no hand-edited DB).

    Requires the platform's OWN current evidence that the vehicle stands still: >= 3 independent
    fresh samples of the CURRENT boot on one map. Without it the mission stays in review.
    The result is FAILED (never SUCCEEDED: an unconfirmed terminal state is not a success)."""
    if task.status != NEEDS_REVIEW:
        raise DispositionRefused("MISSION_NOT_IN_REVIEW", task.status)
    if robot.online_state != "ONLINE" or not robot.boot_id:
        raise DispositionRefused("VEHICLE_NOT_ONLINE", robot.online_state or "UNKNOWN")
    ok, code, window = platform_stillness(robot, now, None)
    if not ok:
        raise DispositionRefused("STATIONARY_EVIDENCE_REQUIRED", code)
    params = dict(task.parameters_json)
    phase = task.phase
    review = dict(params.get("review") or {})
    review.update(
        closed_by=operator_id,
        closed_at=now.isoformat(),
        note=note,
        stationary_samples=window,
    )
    params["review"] = review
    task.status, task.phase = "FAILED", "CLOSED_AFTER_REVIEW"
    task.failure_code = f"REVIEW_{phase}"
    task.failure_message = f"人工核实后关闭（{phase}）：{note}"[:500]
    task.completed_at = now
    task.parameters_json = params
    _event(db, task, {"disposed": phase, "by": operator_id})
    return {"status": task.status, "phase": task.phase, "failure_code": task.failure_code}


def utcnow() -> datetime:
    return datetime.now(UTC)


def process(topic: str, payload: bytes) -> bool:
    """mqtt-ingress entry: returns True when the topic belongs to this namespace."""
    from app.db.session import SessionLocal

    if not topic.startswith(TOPIC_PREFIX):
        return False
    parts = topic.split("/")
    if len(parts) != 4 or parts[3] not in KINDS or not sim_enabled():
        return True
    try:
        body = c.strict_loads(payload)
        with SessionLocal.begin() as db:
            robot = db.scalar(select(Robot).where(Robot.vehicle_id == parts[2]).with_for_update())
            if parts[3] == "scene_receipt":
                code = handle_scene_receipt(db, robot, body, utcnow())
            else:
                code = handle_mission_feedback(db, robot, body, utcnow())
        _count(f"{parts[3]}:{code}")
    except SimIngressRefused as exc:
        _count(exc.code)
    except c.ContractError as exc:
        _count(f"CONTRACT:{exc.code}")
    return True

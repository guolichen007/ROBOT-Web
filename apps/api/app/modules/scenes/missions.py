"""WEB-R3 unified scene mission entry: PATROL / NAVIGATE_TO_POINT / RETURN_HOME.

One server admission (mission_admission) feeds BOTH the console buttons (GET /scenes/console/...)
and mission creation (POST /scenes/{id}/sim-missions), so the console can never show a task as
available that creation would refuse. Creation additionally re-runs the contract authority
contracts_v21.mission_admissible on the platform's own VehicleSnapshot.

Admission (all must hold): isolated SIM deployment + synthetic vehicle (REAL control stays
NO-GO), scene PUBLISHED with scene-digest/2 (historical digest/1 scenes did not bind waypoint
arrivals -> republish required), loaded AND confirmed on the vehicle's current boot, nav-map
identity MATCH, pose LIVE, no active task, server OperationReadiness for the action. Targets
always come from the frozen published manifest (route snapshot / point / the single HOME); no
legacy plan names, parking slots or hard-coded waiting-area coordinates.

Nothing is published to any vehicle topic here: the SIM executor reads the frozen request from
GET /scenes/sim-missions/{id}. Stop / e-stop admission is independent of this module.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.audit import write_audit
from app.core.config import get_settings, is_synthetic_namespace
from app.core.dependencies import AuthContext, DbSession, request_meta, require_permission
from app.core.errors import PlatformError
from app.db.models import Map, MapVersion, Robot, Task

router = APIRouter(prefix="/api/v1/scenes", tags=["scenes"])
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
KIND_ACTION = {
    "PATROL": "patrol_start",
    "NAVIGATE_TO_POINT": "navigate_to_point",
    "RETURN_HOME": "return_home",
}
UUID = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


def _active_task(db, robot: Robot) -> Task | None:
    return db.scalar(
        select(Task)
        .where(Task.robot_id == robot.id, Task.status.not_in(TERMINAL))
        .order_by(Task.created_at.desc())
        .limit(1)
    )


def _manifest(db, version: MapVersion) -> dict[str, Any] | None:
    from app.modules.scenes.router import _manifest_or_none

    return _manifest_or_none(db, version)


def mission_admission(
    db,
    robot: Robot,
    version: MapVersion,
    scene: dict[str, Any] | None,
    *,
    now: datetime,
    permissions: set[str] | None = None,
) -> dict[str, Any]:
    from app.modules.commands.operation_readiness import operation_readiness
    from app.modules.commands.readiness import robot_readiness
    from app.modules.scenes import console, pose_quality
    from services import contracts_v21 as c

    settings = get_settings()
    common: list[str] = []
    if not is_synthetic_namespace(robot.vehicle_id):
        common.append("REAL_CONTROL_NOT_AUTHORIZED")
    elif settings.firebot_deployment_env != "SIM":
        common.append("SIM_ONLY")
    manifest = None
    if version.status == "DRAFT":
        common.append("SCENE_DRAFT")
    elif version.status != "PUBLISHED":
        common.append("SCENE_ARCHIVED")
    else:
        manifest = _manifest(db, version)
        if manifest is None:
            common.append("SCENE_ASSET_MISSING")
        elif manifest.get("digest_alg") != c.DIGEST_ALG_V2:
            common.append("SCENE_DIGEST_V1_REPUBLISH_REQUIRED")
    if not (
        robot.loaded_scene_version_id == version.id
        and robot.loaded_scene_boot_id is not None
        and robot.loaded_scene_boot_id == robot.boot_id
    ):
        common.append("SCENE_NOT_LOADED_ON_VEHICLE")
    latest = console.latest_of(robot)
    map_row = db.get(Map, version.map_id)
    identity = pose_quality.map_identity(
        latest,
        {
            "map_code": map_row.code if map_row else None,
            "map_checksum": version.nav_map_checksum,
            "scene_version": version.version,
        },
    )
    if identity["state"] != "MATCH":
        common.append(f"NAV_MAP_{identity['state']}")
    pose = pose_quality.pose_quality(
        robot, latest, identity["state"], now=now, stale_s=console.stale_seconds(db, robot)
    )
    if pose["state"] != "LIVE":
        common.append(f"POSE_{pose['state']}")
    active = _active_task(db, robot)
    if active is not None:
        common.append("TASK_CONFLICT")
    readiness = operation_readiness(
        robot,
        robot_readiness(db, robot),
        settings=settings,
        permissions=permissions if permissions is not None else set(),
        now=now,
    )
    source = manifest or scene or {}
    points = source.get("points", [])
    homes = [p for p in points if p["kind"] == "RETURN_HOME"]
    routes = source.get("routes", [])
    actions: dict[str, Any] = {}
    for kind, action in KIND_ACTION.items():
        reasons = list(common)
        entry = readiness["actions"].get(action) or {"allowed": False, "reasons": ["NOT_READY"]}
        if not entry["allowed"]:
            reasons += [f"READINESS:{r}" for r in entry["reasons"] if permissions is not None]
            if permissions is None:
                reasons.append("READINESS_NOT_EVALUATED")
        if kind == "PATROL" and not routes:
            reasons.append("ROUTE_MISSING")
        if kind == "RETURN_HOME":
            if not homes:
                reasons.append("HOME_NOT_CONFIGURED")
            elif len(homes) > 1:
                reasons.append("HOME_AMBIGUOUS")
        if kind == "NAVIGATE_TO_POINT" and not points:
            reasons.append("POINT_MISSING")
        reasons = list(dict.fromkeys(reasons))
        actions[action] = {"allowed": not reasons, "reasons": reasons}
    home = homes[0] if len(homes) == 1 else None
    return {
        "scene_id": version.id,
        "scene_version": version.revision,
        "scene_status": version.status,
        "evaluated_at": now.isoformat(),
        "valid_until": (now + timedelta(seconds=2)).isoformat(),
        "common_reasons": list(dict.fromkeys(common)),
        "actions": actions,
        "home_point_id": home["point_id"] if home else None,
        "active_task_id": active.id if active else None,
        "executor": "SIM_EXECUTOR" if is_synthetic_namespace(robot.vehicle_id) else None,
    }


class SimMissionIn(BaseModel):
    vehicle_id: str = Field(min_length=1, max_length=64)
    mission_kind: Literal["PATROL", "NAVIGATE_TO_POINT", "RETURN_HOME"] = "PATROL"
    route_id: str | None = Field(default=None, pattern=UUID)
    point_id: str | None = Field(default=None, pattern=UUID)
    # same key = same mission (double click / retry never creates a second task)
    client_request_id: str | None = Field(default=None, pattern=UUID)


def _mission_out(task: Task, replay: bool = False) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "mission_request": task.parameters_json["request"],
        "idempotent_replay": replay,
    }


@router.post("/{scene_id}/sim-missions", status_code=201)
def create_sim_mission(
    scene_id: str,
    payload: SimMissionIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("patrol.create")),
) -> dict:
    """Admit a MissionRequest (PATROL / NAVIGATE_TO_POINT / RETURN_HOME) on the isolated SIM
    stack only, frozen from the published manifest. See module docstring for the admission."""
    return _create(scene_id, payload, request, db, auth)


def _create(scene_id: str, payload: SimMissionIn, request: Request, db, auth) -> dict:
    from app.modules.commands.operation_readiness import operation_readiness
    from app.modules.commands.readiness import robot_readiness
    from app.modules.commands.service import task_code
    from app.modules.robots.router import find_robot
    from app.modules.scenes.router import _v2, route_arrivals
    from services import contracts_v21 as c
    from services.sim_v21 import SIM_MISSION_TYPE, vehicle_snapshot

    settings = get_settings()
    version = _v2(db, scene_id)
    robot = find_robot(db, payload.vehicle_id, auth)
    # serialise mission creation per vehicle: two operators cannot both pass TASK_CONFLICT
    db.execute(select(Robot.id).where(Robot.id == robot.id).with_for_update())
    if payload.client_request_id:
        prior = db.scalar(
            select(Task).where(
                Task.robot_id == robot.id,
                Task.type == SIM_MISSION_TYPE,
                Task.parameters_json["client_request_id"].as_string() == payload.client_request_id,
            )
        )
        if prior is not None:
            return _mission_out(prior, replay=True)
    now = datetime.now(UTC)
    action = KIND_ACTION[payload.mission_kind]
    adm = mission_admission(db, robot, version, None, now=now, permissions=set(auth.permissions))
    reasons = adm["actions"][action]["reasons"]
    if reasons:
        code = reasons[0].split(":")[0]
        raise PlatformError(
            code, f"任务未准入：{'、'.join(reasons)}", status_code=409, details={"reasons": reasons}
        )
    manifest = _manifest(db, version)
    assert manifest is not None
    snapshot = vehicle_snapshot(db, robot, now)
    readiness = operation_readiness(
        robot,
        robot_readiness(db, robot),
        settings=settings,
        permissions=set(auth.permissions),
        now=now,
    )
    readiness["based_on_snapshot_at"] = snapshot["generated_at"]
    ok, code = c.mission_admissible(manifest, snapshot, readiness, action, now=now)
    if not ok:
        raise PlatformError(code, f"任务未准入：{code}", status_code=409, details={"code": code})
    points = {p["point_id"]: p for p in manifest["points"]}
    mission_id, command_id = str(uuid4()), str(uuid4())
    body: dict[str, Any] = {}
    if payload.mission_kind == "PATROL":
        route = next((r for r in manifest["routes"] if r["route_id"] == payload.route_id), None)
        if route is None:
            raise PlatformError("ROUTE_NOT_IN_SCENE", "路线不属于该已发布场景版本", status_code=422)
        arrivals = (
            manifest.get("route_arrivals", {}).get(route["route_id"])
            or route_arrivals(db, scene_id)[route["route_id"]]
        )
        body["route_snapshot"] = {
            "route_id": route["route_id"],
            "start_index": 0,
            "waypoints": [
                {"index": i, "point_id": ref, "pose": points[ref]["pose"], "arrival": arrivals[i]}
                for i, ref in enumerate(route["point_refs"])
            ],
        }
        target_pose = body["route_snapshot"]["waypoints"][-1]["pose"]
        total = len(route["point_refs"])
    else:
        if payload.mission_kind == "RETURN_HOME":
            point_id = adm["home_point_id"]
            if payload.point_id and payload.point_id != point_id:
                raise PlatformError(
                    "HOME_POINT_MISMATCH", "返航目标不是该场景 HOME", status_code=422
                )
        else:
            point_id = payload.point_id
        point = points.get(point_id or "")
        if point is None:
            raise PlatformError(
                "POINT_NOT_IN_SCENE", "目标点位不属于该已发布场景版本", status_code=422
            )
        body["target"] = {"point_id": point["point_id"], "pose": point["pose"]}
        target_pose = point["pose"]
        total = 1
    req = {
        "contract_version": c.CONTRACT_VERSION,
        "kind": "MissionRequest",
        "mission_id": mission_id,
        "idempotency_key": f"sim-{payload.client_request_id or mission_id}",
        "vehicle_id": robot.vehicle_id,
        "environment": "SIM",
        "target_boot_id": robot.boot_id,
        "mission_kind": payload.mission_kind,
        "scene_id": manifest["scene_id"],
        "scene_version": manifest["scene_version"],
        "scene_digest": manifest["digest"],
        **body,
        "nav_map_checksum": manifest["nav_map"]["map_checksum"],
        "resume_of": None,
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=120)).isoformat(),
        "operator_id": auth.user.id,
        "command_id": command_id,
        "execution_gen": 1,
    }
    c.validate("MissionRequest", req)
    task = Task(
        task_code=task_code("S"),
        robot_id=robot.id,
        type=SIM_MISSION_TYPE,
        status="QUEUED",
        phase="DISPATCHED",
        progress=0,
        target_pose_snapshot_json=target_pose,
        map_id_snapshot=version.map_id,
        map_version_snapshot=version.version,
        semantic_revision_snapshot=manifest["scene_version"],
        parameters_json={
            "mission_id": mission_id,
            "mission_kind": payload.mission_kind,
            "client_request_id": payload.client_request_id,
            "executor": "SIM_EXECUTOR",
            "request": req,
            "v21": {
                "vehicle_id": robot.vehicle_id,
                "environment": "SIM",
                "mission_id": mission_id,
                "command_id": command_id,
                "execution_gen": 1,
                "boot_id": robot.boot_id,
                "state": "DISPATCHED",
                "last_seq": None,
                "waypoint_index": None,
                "waypoint_total": total,
                "goal_id": None,
                "goals_used": [],
            },
        },
        created_by=auth.user.id,
    )
    db.add(task)
    write_audit(
        db,
        action="SIM_MISSION_ADMIT",
        resource_type="TASK",
        user_id=auth.user.id,
        resource_id=mission_id,
        after={
            "mission_kind": payload.mission_kind,
            "scene_digest": manifest["digest"],
            "vehicle_id": robot.vehicle_id,
        },
        **request_meta(request),
    )
    db.commit()
    return _mission_out(task)


@router.post("/sim-missions/{mission_id}/cancel")
def cancel_sim_mission(
    mission_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.stop")),
) -> dict:
    """Record a cancel REQUEST for a SIM mission (the executor reads it). The task only becomes
    CANCELLED on the executor's CANCELLED feedback — never on this request alone."""
    from services.sim_v21 import SIM_MISSION_TYPE

    task = db.scalar(
        select(Task)
        .where(
            Task.type == SIM_MISSION_TYPE,
            Task.parameters_json["mission_id"].as_string() == mission_id,
        )
        .with_for_update()
    )
    if task is None:
        raise PlatformError("MISSION_NOT_FOUND", "任务不存在", status_code=404)
    if task.status in TERMINAL:
        raise PlatformError("MISSION_ALREADY_FINAL", f"任务已终态 {task.status}", status_code=409)
    params = dict(task.parameters_json)
    if not params.get("cancel_requested_at"):
        params["cancel_requested_at"] = datetime.now(UTC).isoformat()
        params["cancel_requested_by"] = auth.user.id
        task.parameters_json = params
        write_audit(
            db,
            action="SIM_MISSION_CANCEL_REQUEST",
            resource_type="TASK",
            user_id=auth.user.id,
            resource_id=mission_id,
            **request_meta(request),
        )
        db.commit()
    return {
        "mission_id": mission_id,
        "status": task.status,
        "cancel_requested_at": params["cancel_requested_at"],
    }

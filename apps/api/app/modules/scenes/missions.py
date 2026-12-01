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

WEB-R4 additions:
- P0-05 every mission endpoint (create / read / cancel / disposition) resolves the vehicle with the
  caller's site scope (find_robot(auth)); the scene must belong to the vehicle's site. A mission
  UUID is never an authorisation: out-of-scope reads/cancels answer 404 like a missing mission.
- P1-04 idempotency reuses the platform's Idempotency-Key records (actor + endpoint + key + body
  hash): same user + key + body -> the same mission; same key with another body -> 409.
- P1-03 the frozen request carries the scene semantics the executor must honour: nav_map_code,
  per-point tolerances, closed-route single loop (closing waypoint appended) and corridor refs.
  What the executor cannot honour is refused with a named reason, never silently dropped.
- P1-02 lifecycle closure (expiry, confirm timeout, cancel unconfirmed, reboot) lives in
  services/sim_v21.py; NEEDS_REVIEW missions are closed only via POST .../disposition.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.audit import write_audit
from app.core.config import get_settings, is_synthetic_namespace
from app.core.dependencies import AuthContext, DbSession, request_meta, require_permission
from app.core.errors import PlatformError
from app.db.models import Map, MapVersion, Robot, Task

router = APIRouter(prefix="/api/v1/scenes", tags=["scenes"])
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
IDEMPOTENCY_ENDPOINT = "/scenes/sim-missions"
# What the SIM executor (scripts/r3_sim_mission_flows.py; mock, NOT Gazebo) can honour. A frozen
# attribute the executor cannot honour makes the mission inadmissible (named reason).
EXECUTOR_CAPABILITIES: dict[str, dict[str, Any]] = {
    "SIM_EXECUTOR": {
        "closed_route": "SINGLE_LOOP",  # one loop back to the start point, then the mission ends
        "corridor_constraint": False,  # no lane-keeping in the SIM mock executor
        "point_tolerance": True,
    },
}
# grid classes a mission waypoint / target may stand on (navigation grid centre cell)
EXECUTABLE_CELLS = frozenset({"free"})
KIND_ACTION = {
    "PATROL": "patrol_start",
    "NAVIGATE_TO_POINT": "navigate_to_point",
    "RETURN_HOME": "return_home",
}
MISSION_TTL_S = 120
UUID = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
# W2 §4.1: the business policy is FIXED server-side per mission kind and can never be overridden
# by the client. This is a PLATFORM PROJECTION (display/admission semantics), not a frozen wire
# field and not a control command: the frontend must never send a policy value as an input.
MISSION_POLICY = {
    "PATROL": "FOLLOW_ROUTE_STOP",  # 固定路线刹停等待，不绕行
    "NAVIGATE_TO_POINT": "GOAL_NAV_AVOID",  # 合规规划器在允许区域重规划；不可达则等待/失败
    "RETURN_HOME": "RETURN_ROUTE_STOP",  # 预先验证返航线路，停障不绕行
}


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
    map_row = db.get(Map, version.map_id)
    if map_row is None or map_row.site_id != robot.site_id:
        common.append("SCENE_SITE_MISMATCH")  # WEB-R4 P0-05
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
    executor = "SIM_EXECUTOR" if is_synthetic_namespace(robot.vehicle_id) else None
    route_info = [
        {
            "route_id": r["route_id"],
            "code": r["code"],
            "closed": bool(r.get("closed")),
            "reasons": route_reasons(r, executor),
        }
        for r in (manifest or {}).get("routes", [])
    ]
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
        elif kind == "PATROL" and route_info and all(r["reasons"] for r in route_info):
            reasons.append("NO_EXECUTABLE_ROUTE")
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
        # WEB-R4 P1-05: what the answer is about, so the console can refuse a mismatching one
        "vehicle_id": robot.vehicle_id,
        "boot_id": robot.boot_id,
        "scene_id": version.id,
        "scene_version": version.revision,
        "scene_status": version.status,
        "evaluated_at": now.isoformat(),
        "valid_until": (now + timedelta(seconds=2)).isoformat(),
        "common_reasons": list(dict.fromkeys(common)),
        "actions": actions,
        "home_point_id": home["point_id"] if home else None,
        "active_task_id": active.id if active else None,
        "active_task_status": active.status if active else None,
        "executor": executor,
        "executor_capabilities": EXECUTOR_CAPABILITIES.get(executor or ""),
        "routes": route_info,
    }


def route_reasons(route: dict[str, Any], executor: str | None) -> list[str]:
    """Frozen route attributes the executor cannot honour (P1-03): refused, never ignored."""
    caps = EXECUTOR_CAPABILITIES.get(executor or "") or {}
    reasons = []
    if route.get("closed") and caps.get("closed_route") != "SINGLE_LOOP":
        reasons.append("EXECUTOR_CLOSED_ROUTE_UNSUPPORTED")
    if route.get("corridor_refs") and not caps.get("corridor_constraint"):
        reasons.append("EXECUTOR_CORRIDOR_UNSUPPORTED")
    return reasons


class SimMissionIn(BaseModel):
    vehicle_id: str = Field(min_length=1, max_length=64)
    mission_kind: Literal["PATROL", "NAVIGATE_TO_POINT", "RETURN_HOME"] = "PATROL"
    route_id: str | None = Field(default=None, pattern=UUID)
    point_id: str | None = Field(default=None, pattern=UUID)
    # same user + same key + same request = same mission (double click / retry after a lost
    # response). Prefer the Idempotency-Key header; the body field is kept for R3 clients.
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
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
) -> dict:
    """Admit a MissionRequest (PATROL / NAVIGATE_TO_POINT / RETURN_HOME) on the isolated SIM
    stack only, frozen from the published manifest. See module docstring for the admission."""
    return _create(scene_id, payload, request, db, auth, idempotency_key)


def _grid_issues(db, version: MapVersion, poses: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Navigation-grid cell under each waypoint / target centre must be free (P1-03)."""
    from app.modules.scenes.versions import _classes, cell_of

    grey, classes = _classes(db, version)
    issues = []
    for code, pose in poses:
        cell = cell_of(version, grey, classes, pose["x"], pose["y"])["cell"]
        if cell not in EXECUTABLE_CELLS:
            issues.append(f"TARGET_CELL_{cell.upper()}:{code}")
    return issues


def _tolerances(point: dict[str, Any]) -> dict[str, Any]:
    return {k: point[k] for k in ("xy_tolerance_m", "yaw_tolerance_rad") if k in point}


def _create(
    scene_id: str, payload: SimMissionIn, request: Request, db, auth, header_key: str | None
) -> dict:
    from app.core.idempotency import lookup, store
    from app.modules.commands.operation_readiness import operation_readiness
    from app.modules.commands.readiness import robot_readiness
    from app.modules.commands.service import task_code
    from app.modules.robots.router import find_robot
    from app.modules.scenes.router import _v2, route_arrivals
    from services import contracts_v21 as c
    from services.sim_v21 import SIM_MISSION_TYPE, sweep_missions, vehicle_snapshot

    settings = get_settings()
    if header_key and payload.client_request_id and header_key != payload.client_request_id:
        raise PlatformError(
            "IDEMPOTENCY_KEY_AMBIGUOUS",
            "Idempotency-Key 与 client_request_id 不一致",
            status_code=422,
        )
    key = header_key or payload.client_request_id
    version = _v2(db, scene_id)
    robot = find_robot(db, payload.vehicle_id, auth)
    # serialise mission creation per vehicle: two operators cannot both pass TASK_CONFLICT, and a
    # retry with the same key waits for the first request's commit before looking it up
    db.execute(select(Robot.id).where(Robot.id == robot.id).with_for_update())
    body_hash = {
        "scene_id": scene_id,
        "vehicle_id": robot.vehicle_id,
        "mission_kind": payload.mission_kind,
        "route_id": payload.route_id,
        "point_id": payload.point_id,
    }
    if key:
        cached = lookup(
            db, actor_id=auth.user.id, endpoint=IDEMPOTENCY_ENDPOINT, key=key, payload=body_hash
        )
        if cached is not None:
            prior = db.get(Task, cached.response_json["task_id"])
            if prior is not None:
                return _mission_out(prior, replay=True)
    now = datetime.now(UTC)
    sweep_missions(db, robot, now)  # expire / time out before deciding TASK_CONFLICT
    action = KIND_ACTION[payload.mission_kind]
    adm = mission_admission(db, robot, version, None, now=now, permissions=set(auth.permissions))
    reasons = adm["actions"][action]["reasons"]
    if reasons:
        code = reasons[0].split(":")[0]
        db.commit()  # keep lifecycle closure done by the sweep
        raise PlatformError(
            code, f"任务未准入：{'、'.join(reasons)}", status_code=409, details={"reasons": reasons}
        )
    manifest = _manifest(db, version)
    assert manifest is not None
    nav_map = {
        "map_code": manifest["nav_map"]["map_code"],
        "map_checksum": manifest["nav_map"]["map_checksum"],
    }
    snapshot = vehicle_snapshot(db, robot, now, nav_map=nav_map)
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
        unsupported = route_reasons(route, adm["executor"])
        if unsupported:
            raise PlatformError(
                unsupported[0],
                f"当前执行器不能执行该路线属性：{'、'.join(unsupported)}",
                status_code=409,
                details={"reasons": unsupported},
            )
        arrivals = (
            manifest.get("route_arrivals", {}).get(route["route_id"])
            or route_arrivals(db, scene_id)[route["route_id"]]
        )
        waypoints = [
            {
                "index": i,
                "point_id": ref,
                "pose": points[ref]["pose"],
                "arrival": arrivals[i],
                **_tolerances(points[ref]),
            }
            for i, ref in enumerate(route["point_refs"])
        ]
        if route.get("closed"):
            # P1-03: closed route = ONE loop: start point re-appended as the final STOP waypoint
            first = route["point_refs"][0]
            waypoints.append(
                {
                    "index": len(waypoints),
                    "point_id": first,
                    "pose": points[first]["pose"],
                    "arrival": "STOP",
                    "closing": True,
                    **_tolerances(points[first]),
                }
            )
        body["route_snapshot"] = {
            "route_id": route["route_id"],
            "start_index": 0,
            "waypoints": waypoints,
            "closed": bool(route.get("closed")),
            "loop_count": 1,
            "corridor_refs": list(route.get("corridor_refs") or []),
        }
        target_pose = waypoints[-1]["pose"]
        total = len(waypoints)
        poses = [(points[w["point_id"]]["code"], w["pose"]) for w in waypoints]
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
        body["target"] = {
            "point_id": point["point_id"],
            "pose": point["pose"],
            **_tolerances(point),
        }
        target_pose = point["pose"]
        total = 1
        poses = [(point["code"], point["pose"])]
    grid = _grid_issues(db, version, poses)
    if grid:
        raise PlatformError(
            "TARGET_NOT_ON_FREE_GRID",
            f"目标或航点不在已知空闲栅格上：{'、'.join(grid[:5])}",
            status_code=409,
            details={"reasons": grid},
        )
    req = {
        "contract_version": c.CONTRACT_VERSION,
        "kind": "MissionRequest",
        "mission_id": mission_id,
        "idempotency_key": f"sim-{key or mission_id}",
        "vehicle_id": robot.vehicle_id,
        "environment": "SIM",
        "target_boot_id": robot.boot_id,
        "mission_kind": payload.mission_kind,
        "scene_id": manifest["scene_id"],
        "scene_version": manifest["scene_version"],
        "scene_digest": manifest["digest"],
        **body,
        "nav_map_checksum": manifest["nav_map"]["map_checksum"],
        "nav_map_code": manifest["nav_map"]["map_code"],
        "resume_of": None,
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=MISSION_TTL_S)).isoformat(),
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
            "client_request_id": key,
            "executor": "SIM_EXECUTOR",
            "scene_id": manifest["scene_id"],
            "nav_map": nav_map,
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
                "expires_at": req["expires_at"],
            },
        },
        created_by=auth.user.id,
    )
    db.add(task)
    db.flush()
    if key:
        store(
            db,
            actor_id=auth.user.id,
            endpoint=IDEMPOTENCY_ENDPOINT,
            key=key,
            payload=body_hash,
            response={"task_id": task.id, "mission_id": mission_id},
        )
    write_audit(
        db,
        action="SIM_MISSION_ADMIT",
        resource_type="TASK",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=mission_id,
        after={
            "mission_kind": payload.mission_kind,
            "scene_digest": manifest["digest"],
            "vehicle_id": robot.vehicle_id,
            "nav_map": nav_map,
        },
        **request_meta(request),
    )
    db.commit()
    return _mission_out(task)


def scoped_mission(db, mission_id: str, auth, *, lock: bool = False) -> tuple[Task, Robot]:
    """P0-05: a mission is visible only through its vehicle's site scope (404 otherwise).

    WEB-R4-HF1-3 lock order (platform-wide): MapVersion -> Robot -> Task -> SceneLoadRequest.
    ``lock=True`` first resolves the mission WITHOUT locks, then locks the Robot, then the Task
    (re-read under lock) — the same order as mqtt-ingress (sim_v21.process) and task-worker, so
    a disposition / cancel can never deadlock against feedback or the lifecycle sweep."""
    from app.core.scope import robot_visible
    from services.sim_v21 import SIM_MISSION_TYPE

    query = select(Task).where(
        Task.type == SIM_MISSION_TYPE,
        Task.parameters_json["mission_id"].as_string() == mission_id,
    )
    task = db.scalar(query)
    robot = db.get(Robot, task.robot_id) if task is not None else None
    if task is None or robot is None or not robot_visible(db, auth.permissions, robot):
        raise PlatformError("MISSION_NOT_FOUND", "任务不存在", status_code=404)
    if lock:
        db.execute(select(Robot.id).where(Robot.id == robot.id).with_for_update())
        db.refresh(robot)
        db.execute(select(Task.id).where(Task.id == task.id).with_for_update())
        db.refresh(task)
    return task, robot


def mission_view(db, task: Task, robot: Robot) -> dict[str, Any]:
    p = task.parameters_json
    v21 = p.get("v21") or {}
    link = "ONLINE" if robot.online_state == "ONLINE" else "LOST"
    return {
        "task_id": task.id,
        "task_code": task.task_code,
        "vehicle_id": robot.vehicle_id,
        "status": task.status,
        "phase": task.phase,
        "progress": task.progress,
        "mission_request": p["request"],
        # W2 §4.1: server-fixed business policy (projection only; never a client-controlled input)
        "mission_policy": MISSION_POLICY.get(p["request"].get("mission_kind")),
        "state": v21,
        "confirm_code": p.get("confirm_code"),
        "rejected": p.get("rejected", {}),
        "mission_kind": p["request"].get("mission_kind"),
        "executor": p.get("executor", "SIM_EXECUTOR"),
        "cancel_requested_at": p.get("cancel_requested_at"),
        "cancel_confirmed_at": p.get("cancel_confirmed_at"),
        "review": p.get("review"),
        "terminal_evidence": p.get("terminal_evidence"),
        "failure_code": task.failure_code,
        "failure_message": task.failure_message,
        # derived only (never a state change): an open mission whose vehicle link is lost
        "executor_link": link if task.status not in TERMINAL else None,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
    }


@router.get("/sim-missions/{mission_id}")
def read_sim_mission(
    mission_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    task, robot = scoped_mission(db, mission_id, auth)
    return mission_view(db, task, robot)


@router.post("/sim-missions/{mission_id}/cancel")
def cancel_sim_mission(
    mission_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.stop")),
) -> dict:
    """Record a cancel REQUEST for a SIM mission (the executor reads it). The task only becomes
    CANCELLED on the executor's CANCELLED feedback — never on this request alone."""
    task, robot = scoped_mission(db, mission_id, auth, lock=True)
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
            robot_id=robot.id,
            resource_id=mission_id,
            **request_meta(request),
        )
        db.commit()
    return {
        "mission_id": mission_id,
        "status": task.status,
        "cancel_requested_at": params["cancel_requested_at"],
    }


class DispositionIn(BaseModel):
    note: str = Field(min_length=4, max_length=400)
    confirm_vehicle_inspected: Literal[True]


@router.post("/sim-missions/{mission_id}/disposition")
def dispose_sim_mission(
    mission_id: str,
    payload: DispositionIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.control.task")),
) -> dict:
    """WEB-R4 P1-02 controlled exception handling: close a NEEDS_REVIEW mission (reboot
    interruption, terminal confirmation timeout, unconfirmed cancel). Requires an operator note +
    explicit on-site confirmation AND the platform's own fresh stillness evidence (3 independent
    frames of the current boot). The mission ends FAILED (never SUCCEEDED)."""
    from services.sim_v21 import DispositionRefused, dispose_mission

    task, robot = scoped_mission(db, mission_id, auth, lock=True)  # Robot -> Task
    try:
        out = dispose_mission(
            db, robot, task, operator_id=auth.user.id, note=payload.note, now=datetime.now(UTC)
        )
    except DispositionRefused as exc:
        raise PlatformError(
            exc.code,
            {
                "MISSION_NOT_IN_REVIEW": "任务不处于待核实状态",
                "VEHICLE_NOT_ONLINE": "车辆不在线或启动会话未知，无法取得停车证据",
                "STATIONARY_EVIDENCE_REQUIRED": "缺少平台侧连续静止证据，任务保持待核实",
            }.get(exc.code, exc.code),
            status_code=409,
            details={"detail": exc.detail},
        ) from exc
    write_audit(
        db,
        action="SIM_MISSION_DISPOSITION",
        resource_type="TASK",
        user_id=auth.user.id,
        robot_id=robot.id,
        resource_id=mission_id,
        after={**out, "note": payload.note},
        **request_meta(request),
    )
    db.commit()
    return {"mission_id": mission_id, **out}

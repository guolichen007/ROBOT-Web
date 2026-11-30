# ruff: noqa: F811  (pytest fixtures re-used from the R3 suite are re-bound as parameters)
"""WEB-R4 behaviour: normal HOME success, lifecycle closure, controlled disposition, route
semantics, idempotency, site scope and the R002 legacy-path ban (real PostgreSQL + Redis).

The executor here is the test itself feeding MissionFeedback through the SAME ingress handler the
running platform uses (sim_v21.handle_mission_feedback); stillness samples are written in the same
shape mqtt-ingress produces (sim_v21.advance_motion_window). Not Gazebo.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.db.models import Robot, SceneLoadReceiptRow, SceneLoadRequest, Task
from app.db.session import SessionLocal
from sqlalchemy import delete, select
from test_web_r1c_scene_publish_load import (  # noqa: F401
    CHECKSUM,
    _baseline,
    _full_scene,
    _pt,
    _publish,
    _save,
    co_site,
)
from test_web_r3_scene_missions import (  # noqa: F401
    SIM_ID,
    _load,
    _mission,
    _pose,
    auth,
    client,
    ready,
    sim,
)
from test_web_r4_counterexamples import _fb, _feed, _target, _task

from services import sim_v21

MAP_CODE = "SIM_GZ_R002"


@pytest.fixture(autouse=True)
def _drop_loads(sim):
    yield
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        robot.latest_scene_load_id = None
        db.flush()
        db.execute(delete(SceneLoadReceiptRow).where(SceneLoadReceiptRow.robot_id == robot.id))
        db.execute(delete(SceneLoadRequest).where(SceneLoadRequest.robot_id == robot.id))


def _still(boot: str, pose: dict, n: int = 3, *, after: datetime | None = None, **over) -> None:
    """n independent, fresh, still location samples at ``pose`` (as mqtt-ingress keeps them)."""
    now = datetime.now(UTC)
    start = after or (now - timedelta(seconds=0.1 * n))
    window: list = []
    for i in range(n):
        at = start + timedelta(seconds=0.1 * (i + 1))
        msg = {
            "seq": 1000 + i,
            "boot_id": boot,
            "linear_speed": 0.0,
            "angular_speed": 0.0,
            "map_code": over.get("map_code", MAP_CODE),
            "map_checksum": over.get("map_checksum", CHECKSUM),
        }
        window = sim_v21.advance_motion_window(window, sim_v21.motion_sample(msg, at, at))
    _pose(SIM_ID, boot, x=pose["x"], y=pose["y"], theta=pose["yaw"], motion_samples=window, **over)


def _ready_scene(client, auth, sim, **kw) -> tuple[dict, dict]:
    draft, parts = _full_scene(client, auth, **kw)
    pub = _publish(client, auth, draft).json()
    _load(pub["scene_id"], sim, pub["scene_digest"])
    _pose(SIM_ID, sim)
    return pub, parts


def _run_to_claim(req: dict, boot: str) -> None:
    total = len(req["route_snapshot"]["waypoints"]) if req.get("route_snapshot") else 1
    seq = 0
    seq += 1
    assert _feed(_fb(req, "ACCEPTED", seq, boot)) == "OK"
    for i in range(total):
        seq += 1
        goal = f"00000000-0000-4000-8000-0000000001{i:02d}"
        assert _feed(_fb(req, "EXECUTING", seq, boot, waypoint_index=i, goal_id=goal)) == "OK"
    seq += 1
    assert _feed(_fb(req, "SUCCEEDED", seq, boot, goal_id=goal)) in ("OK",)


# ---------------------------------------------------------------- normal HOME success
def test_home_return_full_success_then_next_mission_allowed(client, auth, sim, ready):
    pub, parts = _ready_scene(client, auth, sim)
    r = _mission(client, auth, pub["scene_id"], "RETURN_HOME")
    assert r.status_code == 201, r.text
    out = r.json()
    req = out["mission_request"]
    assert req["nav_map_code"] == MAP_CODE and req["nav_map_checksum"] == CHECKSUM
    _run_to_claim(req, sim)
    assert _task(out["task_id"]).phase == sim_v21.UNCONFIRMED  # one claim, no evidence yet
    claim = datetime.now(UTC)
    _still(sim, _target(req), after=claim)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        assert (
            sim_v21.confirm_pending(db, robot, datetime.now(UTC) + timedelta(seconds=0.4)) == "OK"
        )
    task = _task(out["task_id"])
    assert (task.status, task.phase) == ("SUCCEEDED", "COMPLETED")
    ev = task.parameters_json["terminal_evidence"]
    assert len(ev["stationary_samples"]) == 3
    view = client.get(f"/api/v1/scenes/sim-missions/{req['mission_id']}", headers=auth).json()
    assert view["status"] == "SUCCEEDED" and view["terminal_evidence"]["pose"]["quality"] == "LIVE"
    # history: the task list knows the new mission type
    rows = client.get("/api/v1/tasks", params={"robot_id": SIM_ID}, headers=auth).json()
    items = rows["items"] if isinstance(rows, dict) else rows
    assert any(x["id"] == out["task_id"] for x in items)
    # the next mission is admissible again
    _pose(SIM_ID, sim)
    nxt = _mission(
        client, auth, pub["scene_id"], "NAVIGATE_TO_POINT", point_id=parts["points"][1]["point_id"]
    )
    assert nxt.status_code == 201, nxt.text


def test_home_claim_1_4m_off_never_success_then_review_and_disposition(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    req = out["mission_request"]
    _run_to_claim(req, sim)
    target = _target(req)
    off = {**target, "x": target["x"] + 1.4}
    _still(sim, off, after=datetime.now(UTC))
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        code = sim_v21.confirm_pending(db, robot, datetime.now(UTC) + timedelta(seconds=0.4))
    assert code == "POSITION_OUT_OF_TOLERANCE"
    # confirmation timeout -> NEEDS_REVIEW (still blocks new tasks), never SUCCEEDED
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        later = datetime.now(UTC) + timedelta(seconds=sim_v21.CONFIRM_TIMEOUT_S + 5)
        assert sim_v21.sweep_missions(db, robot, later)
    task = _task(out["task_id"])
    assert (task.status, task.phase) == ("NEEDS_REVIEW", "CONFIRM_TIMEOUT")
    assert task.parameters_json["review"]["last_confirm_code"] == "POSITION_OUT_OF_TOLERANCE"
    _pose(SIM_ID, sim)
    blocked = _mission(client, auth, pub["scene_id"], "RETURN_HOME")
    assert (
        blocked.status_code == 409
        and "TASK_CONFLICT" in blocked.json()["error"]["details"]["reasons"]
    )
    # controlled disposition: refused without fresh stillness evidence ...
    body = {"note": "现场确认车辆已停在 HOME 附近", "confirm_vehicle_inspected": True}
    url = f"/api/v1/scenes/sim-missions/{req['mission_id']}/disposition"
    _pose(SIM_ID, sim)  # no motion samples
    r = client.post(url, json=body, headers=auth)
    assert r.status_code == 409 and r.json()["error"]["code"] == "STATIONARY_EVIDENCE_REQUIRED"
    # ... accepted with 3 independent still frames of the current boot; result FAILED
    _still(sim, off)
    r = client.post(url, json=body, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "FAILED" and r.json()["failure_code"] == "REVIEW_CONFIRM_TIMEOUT"
    again = client.post(url, json=body, headers=auth)
    assert again.status_code == 409 and again.json()["error"]["code"] == "MISSION_NOT_IN_REVIEW"
    _pose(SIM_ID, sim)
    assert _mission(client, auth, pub["scene_id"], "RETURN_HOME").status_code == 201


def test_operator_role_cannot_dispose(client, auth, sim, ready):
    from test_web_r1_min import PREFIX, activate, admin_token, bearer, make_user

    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    name = f"r4op{uuid4().hex[:6]}"
    make_user(client, admin_token(client), name, ["operator"])
    op = bearer(activate(client, f"{PREFIX}{name}"))
    r = client.post(
        f"/api/v1/scenes/sim-missions/{out['mission_request']['mission_id']}/disposition",
        json={"note": "operator try", "confirm_vehicle_inspected": True},
        headers=op,
    )
    assert r.status_code == 403


# ---------------------------------------------------------------- reboot interruption
def test_reboot_interrupts_open_mission_into_review(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    req = out["mission_request"]
    assert _feed(_fb(req, "ACCEPTED", 1, sim)) == "OK"
    new_boot = str(uuid4())
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        assert sim_v21.interrupt_on_reboot(db, robot, new_boot, datetime.now(UTC)) == 1
        robot.boot_id = new_boot
        sim_v21.clear_loaded_scene(robot)
    task = _task(out["task_id"])
    assert (task.status, task.phase) == ("NEEDS_REVIEW", "INTERRUPTED_REBOOT")
    # neither the old session nor the new one can move it on
    assert _feed(_fb(req, "EXECUTING", 2, sim)) == "BOOT_NOT_CURRENT"
    assert _feed(_fb(req, "EXECUTING", 3, new_boot)) == "STALE_BOOT_ID"
    assert _task(out["task_id"]).status == "NEEDS_REVIEW"


# ---------------------------------------------------------------- expiry / cancel
def test_unclaimed_mission_expires_and_late_accept_is_refused(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    req = out["mission_request"]
    late = datetime.fromisoformat(req["expires_at"]) + timedelta(seconds=1)
    # HF1-2: expiry ends it only with platform stillness observed after the expiry
    _still(sim, _target(req), after=late - timedelta(seconds=0.5))
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        sim_v21.sweep_missions(db, robot, late)
    task = _task(out["task_id"])
    assert (task.status, task.phase, task.failure_code) == (
        "FAILED",
        "EXPIRED_UNCLAIMED",
        "MISSION_DISPATCH_EXPIRED",
    )
    assert _feed(_fb(req, "ACCEPTED", 1, sim)) == "TASK_ALREADY_TERMINAL"


def test_cancel_not_confirmed_goes_to_review(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    req = out["mission_request"]
    assert _feed(_fb(req, "ACCEPTED", 1, sim)) == "OK"
    client.post(f"/api/v1/scenes/sim-missions/{req['mission_id']}/cancel", headers=auth)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        later = datetime.now(UTC) + timedelta(seconds=sim_v21.CANCEL_CONFIRM_TIMEOUT_S + 5)
        sim_v21.sweep_missions(db, robot, later)
    assert _task(out["task_id"]).phase == "CANCEL_UNCONFIRMED"
    # a late CANCELLED confirmation still ends it — once the platform sees stillness after it
    assert _feed(_fb(req, "CANCELLED", 2, sim)) == "OK"
    assert _task(out["task_id"]).phase == "TERMINAL_STOP_UNVERIFIED"
    _still(sim, _target(req), after=datetime.now(UTC))
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        sim_v21.settle_pending_terminal(db, robot, datetime.now(UTC) + timedelta(seconds=0.4))
    assert _task(out["task_id"]).status == "CANCELLED"


# ---------------------------------------------------------------- route semantics
def test_closed_route_single_loop_tolerance_and_corridor(client, auth, sim, ready):
    draft, parts = _full_scene(client, auth, corridor_on_route=False)
    pts = draft["points"]
    p1 = next(p for p in pts if p["code"] == "P1")
    p1["xy_tolerance_m"], p1["yaw_tolerance_rad"] = 0.35, 0.3
    routes = draft["routes"]
    closed = {**routes[0], "route_id": str(uuid4()), "code": "LOOP", "closed": True}
    lane = {
        **routes[0],
        "route_id": str(uuid4()),
        "code": "LANE",
        "corridor_ids": [draft["corridors"][0]["corridor_id"]],
    }
    r = _save(
        client,
        auth,
        draft,
        pts,
        [*routes, closed, lane],
        draft["parking_slots"],
        draft["corridors"],
    )
    assert r.status_code == 200, r.text
    pub = _publish(client, auth, r.json()).json()
    _load(pub["scene_id"], sim, pub["scene_digest"])
    _pose(SIM_ID, sim)
    view = client.get(f"/api/v1/scenes/console/{SIM_ID}", headers=auth)
    # corridor route refused with a named reason (not silently ignored)
    bad = _mission(client, auth, pub["scene_id"], "PATROL", route_id=lane["route_id"])
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "EXECUTOR_CORRIDOR_UNSUPPORTED"
    ok = _mission(client, auth, pub["scene_id"], "PATROL", route_id=closed["route_id"])
    assert ok.status_code == 201, ok.text
    snap = ok.json()["mission_request"]["route_snapshot"]
    wps = snap["waypoints"]
    assert snap["closed"] is True and snap["loop_count"] == 1
    assert len(wps) == len(closed["points"]) + 1
    assert wps[-1]["point_id"] == wps[0]["point_id"] and wps[-1]["arrival"] == "STOP"
    assert wps[-1]["closing"] is True
    assert wps[0]["xy_tolerance_m"] == 0.35 and wps[0]["yaw_tolerance_rad"] == 0.3
    assert view.status_code == 200


def test_target_on_unknown_grid_is_refused(client, auth, sim, ready):
    draft, _ = _full_scene(client, auth)
    far = _pt("FAR", x=50.0, y=50.0)
    r = _save(
        client,
        auth,
        draft,
        [*draft["points"], far],
        draft["routes"],
        draft["parking_slots"],
        draft["corridors"],
    )
    pub = _publish(client, auth, r.json()).json()
    _load(pub["scene_id"], sim, pub["scene_digest"])
    _pose(SIM_ID, sim)
    bad = _mission(client, auth, pub["scene_id"], "NAVIGATE_TO_POINT", point_id=far["point_id"])
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "TARGET_NOT_ON_FREE_GRID"


# ---------------------------------------------------------------- idempotency
def test_idempotency_header_replay_and_conflict(client, auth, sim, ready):
    pub, parts = _ready_scene(client, auth, sim)
    key = str(uuid4())
    h = {**auth, "Idempotency-Key": key}
    url = f"/api/v1/scenes/{pub['scene_id']}/sim-missions"
    first = client.post(url, json={"vehicle_id": SIM_ID, "mission_kind": "RETURN_HOME"}, headers=h)
    assert first.status_code == 201, first.text
    again = client.post(url, json={"vehicle_id": SIM_ID, "mission_kind": "RETURN_HOME"}, headers=h)
    assert again.status_code == 201 and again.json()["idempotent_replay"] is True
    assert again.json()["task_id"] == first.json()["task_id"]
    other = client.post(
        url,
        json={
            "vehicle_id": SIM_ID,
            "mission_kind": "NAVIGATE_TO_POINT",
            "point_id": parts["points"][0]["point_id"],
        },
        headers=h,
    )
    assert other.status_code == 409 and other.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"
    amb = client.post(
        url,
        json={
            "vehicle_id": SIM_ID,
            "mission_kind": "RETURN_HOME",
            "client_request_id": str(uuid4()),
        },
        headers=h,
    )
    assert amb.status_code == 422


# ---------------------------------------------------------------- load / archive
def test_load_refused_with_open_mission_and_archive_refused_while_pending(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    with SessionLocal.begin() as db:
        db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID)).online_state = "ONLINE"
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME")
    assert out.status_code == 201
    r = client.post(
        f"/api/v1/scenes/{pub['scene_id']}/load", json={"vehicle_id": SIM_ID}, headers=auth
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "TASK_CONFLICT"
    with SessionLocal.begin() as db:
        db.get(Task, out.json()["task_id"]).status = "FAILED"
    r = client.post(
        f"/api/v1/scenes/{pub['scene_id']}/load", json={"vehicle_id": SIM_ID}, headers=auth
    )
    assert r.status_code == 202, r.text
    with SessionLocal() as db:  # the old confirmed load is no longer an executable basis
        assert (
            db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID)).loaded_scene_version_id
            is None
        )
    # pending load blocks archive of that version
    a = client.post(f"/api/v1/scenes/{pub['scene_id']}/archive", headers=auth)
    assert a.status_code == 409 and a.json()["error"]["code"] == "SCENE_LOAD_PENDING"
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        assert sim_v21.expire_scene_loads(db, robot, datetime.now(UTC) + timedelta(hours=1)) == 1
    view = client.get(f"/api/v1/scenes/sim-vehicles/{SIM_ID}/loaded-scene", headers=auth).json()
    assert view["load_state"] == "NONE"


# ---------------------------------------------------------------- site scope (create/load)
def test_other_site_operator_cannot_create_load_or_dispose(client, auth, sim, ready, monkeypatch):
    from app.db.models import Site
    from test_web_r1_min import PREFIX, activate, admin_token, bearer, make_user

    pub, _ = _ready_scene(client, auth, sim)
    monkeypatch.setattr(get_settings(), "operating_site_code", "DEMO_PARKING")
    name = f"r4op{uuid4().hex[:6]}"
    make_user(client, admin_token(client), name, ["dispatcher"])
    op = bearer(activate(client, f"{PREFIX}{name}"))
    with SessionLocal.begin() as db:  # the SIM vehicle + scene live on a non-operating site
        assert db.scalar(select(Site).where(Site.code == "DEMO_PARKING"))
    sid = pub["scene_id"]
    assert _mission(client, op, sid, "RETURN_HOME").status_code == 404
    load = client.post(f"/api/v1/scenes/{sid}/load", json={"vehicle_id": SIM_ID}, headers=op)
    assert load.status_code in (403, 404)
    out = _mission(client, auth, sid, "RETURN_HOME").json()  # admin: unrestricted
    url = f"/api/v1/scenes/sim-missions/{out['mission_request']['mission_id']}/disposition"
    r = client.post(url, json={"note": "x" * 5, "confirm_vehicle_inspected": True}, headers=op)
    assert r.status_code == 404


# ---------------------------------------------------------------- P0-01 R002 legacy ban
def test_r002_never_gets_legacy_map_or_legacy_tasks(client, auth, monkeypatch):
    view = client.get("/api/v1/scenes/console/R002", headers=auth).json()
    assert view["business_mode"] == "SCENE_V2"
    assert view["legacy_map_allowed"] is False
    assert view["scene_status"] in ("SCENE_V2_NOT_CONFIGURED", "SCENE_V2_MAP_MISMATCH", "SCENE")
    r001 = client.get("/api/v1/scenes/console/R001", headers=auth).json()
    assert r001["business_mode"] == "LEGACY_V1"
    key = {"Idempotency-Key": str(uuid4())}
    calls = [
        ("/api/v1/tasks/return-dock", {"robot_id": "R002"}),
        ("/api/v1/tasks/patrol-plan", {"robot_id": "R002", "patrol_plan_id": str(uuid4())}),
        ("/api/v1/tasks/patrol", {"robot_id": "R002", "target_parking_slot_id": str(uuid4())}),
        (
            "/api/v1/tasks/extinguish",
            {
                "robot_id": "R002",
                "target_parking_slot_id": str(uuid4()),
                "parameters": {"extinguish_mode": "SPRAY_AGENT"},
            },
        ),
        ("/api/v1/robots/R002/commands/return-dock", {"params": {}}),
        ("/api/v1/robots/R002/navigate-preset", {"navigation_preset_id": str(uuid4())}),
    ]
    for url, body in calls:
        r = client.post(url, json=body, headers={**auth, **key, "Idempotency-Key": str(uuid4())})
        assert r.status_code == 409, (url, r.text)
        assert r.json()["error"]["code"] == "VEHICLE_REQUIRES_SCENE_V2", url
    # explicit test-only configuration re-enables the legacy map for a dedicated legacy test
    monkeypatch.setattr(get_settings(), "legacy_map_test_vehicles", "R002")
    again = client.get("/api/v1/scenes/console/R002", headers=auth).json()
    assert again["business_mode"] == "LEGACY_TEST"


# ---------------------------------------------------------------- R4-4 task pages
def test_task_pages_know_scene_missions_and_refuse_legacy_cancel(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    tid = out["task_id"]
    rows = client.get(
        "/api/v1/tasks", params={"type": "SIM_V21_MISSION", "status": "QUEUED"}, headers=auth
    ).json()
    assert [r["id"] for r in rows] == [tid]
    detail = client.get(f"/api/v1/tasks/{tid}", headers=auth).json()
    trace = detail["scene_mission"]
    assert trace["mission_kind"] == "RETURN_HOME" and trace["nav_map"]["map_code"] == MAP_CODE
    assert trace["scene_digest"] == pub["scene_digest"] and trace["executor"] == "SIM_EXECUTOR"
    r = client.post(
        f"/api/v1/tasks/{tid}/cancel", headers={**auth, "Idempotency-Key": str(uuid4())}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "USE_SCENE_MISSION_CANCEL"
    audit = client.get(
        "/api/v1/history/audit", params={"action": "SIM_MISSION_ADMIT"}, headers=auth
    )
    assert audit.status_code == 200, audit.text
    assert any(x.get("resource_id") == out["mission_request"]["mission_id"] for x in audit.json())

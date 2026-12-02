# ruff: noqa: F811  (pytest fixtures re-used from the R3 suite are re-bound as parameters)
"""WEB-R4 independent counterexamples (real PostgreSQL + Redis; zero downlink).

Each test reproduces one counterexample of the WEB-R3 independent review through the SAME
service entry points the running platform uses (sim_v21.handle_* / HTTP API), and asserts the
corrected behaviour. Recorded RED on b114b4f before the fix (evidence: r4_red_b114b4f.txt).

  P0-02  feedback of the previous boot session is refused; a reboot interrupts the mission
  P0-03  one zero-speed sample is not stillness: 3 independent fresh frames are required
  P0-04  a different map_code with the same checksum is a different navigation map
  P1-01  a receipt received after the load request expired never confirms the load
  P1-02  a queued (DISPATCHED) mission can be confirmed CANCELLED by the executor
  P1-04  the same idempotency key with a different request body is a 409 conflict
  P0-05  another site's operator can neither read nor cancel a SIM mission (404)
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.db.models import Robot, SceneLoadRequest, Task
from app.db.session import SessionLocal
from sqlalchemy import delete, select, update
from test_web_r1c_scene_publish_load import (  # noqa: F401  (autouse cleanup fixture re-used)
    CHECKSUM,
    _baseline,
    _full_scene,
    _publish,
)
from test_web_r3_scene_missions import (  # noqa: F401  (fixtures re-used)
    SIM_ID,
    _load,
    _mission,
    _pose,
    auth,
    client,
    ready,
    sim,
)

from services import sim_v21

CV = "2.1.0-draft.3"


def _scene_mission(client, auth, sim, kind="RETURN_HOME", **body) -> tuple[dict, dict]:
    draft, parts = _full_scene(client, auth)
    pub = _publish(client, auth, draft).json()
    _load(pub["scene_id"], sim, pub["scene_digest"])
    _pose(SIM_ID, sim)
    if kind == "PATROL":
        body.setdefault("route_id", parts["route"]["route_id"])
    r = _mission(client, auth, pub["scene_id"], kind, **body)
    assert r.status_code == 201, r.text
    return r.json(), parts


def _fb(req: dict, state: str, seq: int, boot: str, **over) -> dict:
    total = len(req["route_snapshot"]["waypoints"]) if req.get("route_snapshot") else 1
    goal = over.pop("goal_id", None)
    if goal is None and state in ("EXECUTING", "WAITING_OBSTACLE", "SUCCEEDED"):
        goal = "00000000-0000-4000-8000-0000000000a1"
    return {
        "contract_version": CV,
        "kind": "MissionFeedback",
        "vehicle_id": SIM_ID,
        "environment": "SIM",
        "boot_id": boot,
        "seq": seq,
        "mission_id": req["mission_id"],
        "command_id": req["command_id"],
        "execution_gen": 1,
        "goal_id": goal,
        "state": state,
        "phase": state,
        "progress": 100 if state == "SUCCEEDED" else 10,
        "waypoint_index": over.pop("waypoint_index", total - 1 if state == "SUCCEEDED" else 0),
        "waypoint_total": total,
        "current_point_id": None,
        "observed_at": datetime.now(UTC).isoformat(),
        **({"final_pose": _target(req), "stationary": True} if state == "SUCCEEDED" else {}),
        **over,
    }


def _target(req: dict) -> dict:
    return (req.get("target") or {}).get("pose") or req["route_snapshot"]["waypoints"][-1]["pose"]


def _feed(fb: dict) -> str:
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID).with_for_update())
        return sim_v21.handle_mission_feedback(db, robot, fb, datetime.now(UTC))


def _task(task_id: str) -> Task:
    with SessionLocal() as db:
        return db.get(Task, task_id)


def _at_target(req: dict, sim: str, **over) -> None:
    pose = _target(req)
    _pose(SIM_ID, sim, x=pose["x"], y=pose["y"], theta=pose["yaw"], **over)


# ---------------------------------------------------------------- P0-02
def test_p0_02_feedback_of_previous_boot_is_refused(client, auth, sim, ready):
    out, _ = _scene_mission(client, auth, sim)
    req = out["mission_request"]
    assert _feed(_fb(req, "ACCEPTED", 1, sim)) == "OK"
    new_boot = str(uuid4())
    with SessionLocal.begin() as db:
        db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID)).boot_id = new_boot
    # task boot == feedback boot == the OLD session: R3 returned OK here
    code = _feed(_fb(req, "EXECUTING", 2, sim))
    assert code != "OK", "feedback of a previous boot session must never advance the mission"
    assert _task(out["task_id"]).status != "EXECUTING"


# ---------------------------------------------------------------- P0-03
def test_p0_03_single_zero_speed_frame_is_not_stillness(client, auth, sim, ready):
    out, _ = _scene_mission(client, auth, sim)
    req = out["mission_request"]
    for seq, state in enumerate(("ACCEPTED", "EXECUTING"), start=1):
        assert _feed(_fb(req, state, seq, sim)) == "OK"
    # exactly ONE fresh zero-speed location sample at the target, after the claim
    claim = _fb(req, "SUCCEEDED", 3, sim)
    _feed(claim)
    _at_target(req, sim)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        code = sim_v21.confirm_pending(db, robot, datetime.now(UTC))
    assert code != "OK", "one zero-speed sample must not confirm a terminal state"
    assert _task(out["task_id"]).status != "SUCCEEDED"


# ---------------------------------------------------------------- P0-04
def test_p0_04_other_map_code_same_checksum_never_confirms(client, auth, sim, ready):
    out, _ = _scene_mission(client, auth, sim)
    req = out["mission_request"]
    for seq, state in enumerate(("ACCEPTED", "EXECUTING", "SUCCEEDED"), start=1):
        _feed(_fb(req, state, seq, sim))
    _at_target(req, sim, map_code="SOME_OTHER_MAP")  # same CHECKSUM, different map
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        snap = sim_v21.vehicle_snapshot(db, robot, datetime.now(UTC))
        code = sim_v21.confirm_pending(db, robot, datetime.now(UTC))
    assert snap["pose"]["quality"] != "LIVE" or snap["pose"]["map_code"] != "SOME_OTHER_MAP"
    assert code != "OK"
    assert _task(out["task_id"]).status != "SUCCEEDED"


# ---------------------------------------------------------------- P1-01
def test_p1_01_receipt_received_after_load_expiry_never_confirms(client, auth, sim):
    draft, _ = _full_scene(client, auth)
    pub = _publish(client, auth, draft).json()
    r = client.post(
        f"/api/v1/scenes/{pub['scene_id']}/load", json={"vehicle_id": SIM_ID}, headers=auth
    )
    assert r.status_code == 202, r.text
    load = r.json()
    at = (datetime.fromisoformat(load["issued_at"]) + timedelta(seconds=1)).isoformat()
    receipt = {
        "contract_version": CV,
        "kind": "SceneLoadReceipt",
        "receipt_id": str(uuid4()),
        "load_id": load["load_id"],
        "vehicle_id": SIM_ID,
        "environment": "SIM",
        "boot_id": sim,
        "seq": 1,
        "scene_id": pub["scene_id"],
        "scene_version": load["scene_version"],
        "scene_digest": load["scene_digest"],
        "nav_map_checksum": load["nav_map_checksum"],
        "result": "LOADED",
        "reason_code": None,
        "loaded_at": at,
        "reported_at": at,
    }
    late = datetime.fromisoformat(load["expires_at"]) + timedelta(hours=1)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID).with_for_update())
        code = sim_v21.handle_scene_receipt(db, robot, receipt, late)
    assert code != "OK", "a receipt that arrives after the load window must not confirm"
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        assert robot.loaded_scene_version_id is None
        assert db.get(SceneLoadRequest, load["load_id"]).state != "LOADED_CONFIRMED"


@pytest.fixture(autouse=True)
def _drop_loads(sim):
    """Runs BEFORE the sim fixture teardown (it depends on it): loads reference the robot."""
    yield
    from app.db.models import SceneLoadReceiptRow
    from sqlalchemy import delete

    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        robot.latest_scene_load_id = None
        db.flush()
        db.execute(delete(SceneLoadReceiptRow).where(SceneLoadReceiptRow.robot_id == robot.id))
        db.execute(delete(SceneLoadRequest).where(SceneLoadRequest.robot_id == robot.id))


# ---------------------------------------------------------------- P1-02
def test_p1_02_queued_mission_can_be_cancelled_by_the_executor(client, auth, sim, ready):
    out, _ = _scene_mission(client, auth, sim)
    req = out["mission_request"]
    assert client.post(f"/api/v1/scenes/sim-missions/{req['mission_id']}/cancel", headers=auth)
    code = _feed(_fb(req, "CANCELLED", 1, sim))
    assert code == "OK", code  # R3: ILLEGAL_TRANSITION
    # HF1-2: the claim ends the mission once the platform sees stillness after it
    claim = datetime.now(UTC)
    window: list = []
    for i in range(3):
        at = claim + timedelta(seconds=0.1 * (i + 1))
        msg = {
            "seq": 900 + i,
            "boot_id": sim,
            "linear_speed": 0.0,
            "angular_speed": 0.0,
            "map_code": "SIM_GZ_R002",
            "map_checksum": CHECKSUM,
        }
        window = sim_v21.advance_motion_window(window, sim_v21.motion_sample(msg, at, at))
    _pose(SIM_ID, sim, motion_samples=window)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        sim_v21.settle_pending_terminal(db, robot, claim + timedelta(seconds=0.4))
    assert _task(out["task_id"]).status == "CANCELLED"


# ---------------------------------------------------------------- P1-04
def test_p1_04_same_key_different_request_is_a_conflict(client, auth, sim, ready):
    key = str(uuid4())
    out, parts = _scene_mission(client, auth, sim, "RETURN_HOME", client_request_id=key)
    sid = out["mission_request"]["scene_id"]
    other = _mission(
        client,
        auth,
        sid,
        "NAVIGATE_TO_POINT",
        point_id=parts["points"][0]["point_id"],
        client_request_id=key,
    )
    assert other.status_code == 409, other.text
    assert other.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"


# ---------------------------------------------------------------- P0-05
def test_p0_05_other_site_operator_cannot_read_or_cancel(client, auth, sim, ready, monkeypatch):
    from app.core.config import get_settings
    from test_web_r1_min import PREFIX, activate, admin_token, bearer, make_user

    out, _ = _scene_mission(client, auth, sim)
    mid = out["mission_request"]["mission_id"]
    monkeypatch.setattr(get_settings(), "operating_site_code", "DEMO_PARKING")
    from app.db.models import Site

    other_code = f"R4_OTHER_{uuid4().hex[:6]}"
    original_site_id = None
    with SessionLocal.begin() as db:
        other = Site(code=other_code, name="其他站点", active=True)
        db.add(other)
        db.flush()
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        original_site_id = robot.site_id
        robot.site_id = other.id
    try:
        name = f"r4op{uuid4().hex[:6]}"
        make_user(client, admin_token(client), name, ["operator"])
        op = bearer(activate(client, f"{PREFIX}{name}"))
        assert client.get(f"/api/v1/scenes/sim-missions/{mid}", headers=op).status_code == 404
        assert (
            client.post(f"/api/v1/scenes/sim-missions/{mid}/cancel", headers=op).status_code == 404
        )
        with SessionLocal() as db:
            task = db.get(Task, out["task_id"])
            assert not (task.parameters_json or {}).get("cancel_requested_at")
    finally:
        # P1-03 站点泄漏收口：恢复 SIM 车辆原站点并删除临时站点，
        # 避免残留的第二个启用站点使后续用例（如 test_web_r1_min 媒体授权）fail-closed 503。
        with SessionLocal.begin() as db:
            db.execute(
                update(Robot).where(Robot.vehicle_id == SIM_ID).values(site_id=original_site_id)
            )
            db.execute(delete(Site).where(Site.code == other_code))

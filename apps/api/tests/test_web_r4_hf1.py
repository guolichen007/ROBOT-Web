# ruff: noqa: F811  (pytest fixtures re-used from the R3/R4 suites are re-bound as parameters)
"""WEB-R4-HF1 counterexamples (real PostgreSQL + Redis). Recorded RED on 3a2f124 first.

HF1-2  a terminal report (FAILED / CANCELLED / REJECTED) or the platform's own expiry must not end a
       mission — and so release new motion — unless the platform itself saw the vehicle standing
       still after it; "no ACCEPTED received" is not proof that nothing moved.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.db.models import Robot
from app.db.session import SessionLocal
from sqlalchemy import select
from test_web_r1c_scene_publish_load import _baseline  # noqa: F401
from test_web_r3_scene_missions import (  # noqa: F401
    SIM_ID,
    _mission,
    _pose,
    auth,
    client,
    ready,
    sim,
)
from test_web_r4_counterexamples import _fb, _feed, _target, _task
from test_web_r4_lifecycle import _drop_loads, _ready_scene, _still  # noqa: F401

from services import sim_v21


def _blocked(client, auth, sid) -> bool:
    r = _mission(client, auth, sid, "RETURN_HOME")
    return r.status_code == 409 and "TASK_CONFLICT" in r.json()["error"]["details"]["reasons"]


def test_cancel_after_execution_without_stop_evidence_keeps_blocking(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    req = out["mission_request"]
    _feed(_fb(req, "ACCEPTED", 1, sim))
    _feed(_fb(req, "EXECUTING", 2, sim))
    _pose(SIM_ID, sim)  # no stillness frames
    assert (
        _feed(_fb(req, "CANCELLED", 3, sim, goal_id="00000000-0000-4000-8000-0000000000a1")) == "OK"
    )
    t = _task(out["task_id"])
    assert t.status not in ("CANCELLED", "FAILED", "SUCCEEDED"), t.status
    assert _blocked(client, auth, pub["scene_id"]), "a possibly moving vehicle got a new task"
    # the platform then sees >= 3 still frames AFTER the claim -> the mission ends as reported
    _still(sim, _target(req), after=datetime.now(UTC))
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        sim_v21.settle_pending_terminal(db, robot, datetime.now(UTC) + timedelta(seconds=0.4))
    assert _task(out["task_id"]).status == "CANCELLED"


def test_failed_after_execution_without_stop_evidence_keeps_blocking(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    req = out["mission_request"]
    _feed(_fb(req, "ACCEPTED", 1, sim))
    _feed(_fb(req, "EXECUTING", 2, sim))
    _pose(SIM_ID, sim)
    assert (
        _feed(
            _fb(
                req,
                "FAILED",
                3,
                sim,
                goal_id="00000000-0000-4000-8000-0000000000a1",
                failure_code="PLANNER_ABORTED",
            )
        )
        == "OK"
    )
    assert _task(out["task_id"]).status not in ("FAILED", "CANCELLED")
    assert _blocked(client, auth, pub["scene_id"])


def test_unclaimed_expiry_without_stillness_is_not_proof_of_no_motion(client, auth, sim, ready):
    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    req = out["mission_request"]
    _pose(SIM_ID, sim)  # no stillness frames at all
    late = datetime.fromisoformat(req["expires_at"]) + timedelta(seconds=1)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        sim_v21.sweep_missions(db, robot, late)
    t = _task(out["task_id"])
    assert t.status not in ("FAILED", "CANCELLED"), "missing ACCEPTED treated as proof of no motion"
    assert _blocked(client, auth, pub["scene_id"])


# ---------------------------------------------------------------- HF1-3 lock order (real PG)
def test_disposition_and_ingress_lock_in_the_same_order(client, auth, sim, ready):
    """Ingress / worker lock Robot then Task. A disposition that locked Task then Robot deadlocks
    against them (PostgreSQL aborts one transaction). Both now lock Robot -> Task."""
    import threading
    import time

    from app.db.models import Task

    pub, _ = _ready_scene(client, auth, sim)
    out = _mission(client, auth, pub["scene_id"], "RETURN_HOME").json()
    req = out["mission_request"]
    _feed(_fb(req, "ACCEPTED", 1, sim))
    new_boot = __import__("uuid").uuid4().hex
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        sim_v21.interrupt_on_reboot(db, robot, new_boot, datetime.now(UTC))
    _still(sim, _target(req))
    errors: list[str] = []
    holding = threading.Event()

    def ingress_like() -> None:  # Robot -> (pause) -> Task, like sim_v21.process
        try:
            with SessionLocal.begin() as db:
                db.execute(select(Robot.id).where(Robot.vehicle_id == SIM_ID).with_for_update())
                holding.set()
                time.sleep(0.8)  # the disposition request starts meanwhile
                db.execute(select(Task.id).where(Task.id == out["task_id"]).with_for_update())
        except Exception as exc:  # deadlock_detected surfaces here or in the request
            errors.append(f"ingress:{type(exc).__name__}:{str(exc)[:120]}")

    t = threading.Thread(target=ingress_like)
    t.start()
    holding.wait(5)
    r = client.post(
        f"/api/v1/scenes/sim-missions/{req['mission_id']}/disposition",
        json={"note": "并发处置测试", "confirm_vehicle_inspected": True},
        headers=auth,
    )
    t.join(10)
    if r.status_code >= 500:
        errors.append(f"dispose:{r.status_code}:{r.text[:120]}")
    assert not errors, errors
    assert r.status_code in (200, 409), r.text

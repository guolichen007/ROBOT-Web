"""WEB-R3 R3-2 unified scene mission entry (real PostgreSQL; zero downlink).

PATROL / NAVIGATE_TO_POINT / RETURN_HOME are admitted by ONE server rule shared with the console
buttons: SIM-only, PUBLISHED scene-digest/2, loaded+confirmed on the current boot, nav-map identity
MATCH, pose LIVE, no active task, server readiness. Targets come only from the frozen manifest.
OperationReadiness itself (vehicle readiness facts) is stubbed to "allowed" ONLY in the positive
tests so the scene/admission/creation rules are exercised in isolation; the real-stack SIM chain
(scripts/r3_sim_mission_flows.py) runs the same path with real readiness.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.db.models import Map, MapVersion, Robot, Task
from app.db.session import SessionLocal
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from test_web_r1c_scene_publish_load import (  # noqa: F401  (autouse cleanup fixture re-used)
    CHECKSUM,
    _baseline,
    _full_scene,
    _publish,
    co_site,
)

SIM_ID = "firebot-sim-r002-01"


@pytest.fixture
def client() -> TestClient:
    from app.main import app

    with TestClient(app) as value:
        yield value


@pytest.fixture
def auth(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": get_settings().effective_admin_password},
    )
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def sim(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "firebot_deployment_env", "SIM")
    monkeypatch.setattr(settings, "sim_downlink_enabled", True)
    boot = str(uuid4())
    with SessionLocal.begin() as db:
        r002 = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        created = robot is None
        if created:
            robot = Robot(vehicle_id=SIM_ID, site_id=r002.site_id, name="SIM R002")
            db.add(robot)
        robot.online_state, robot.boot_id = "ONLINE", boot
    yield boot
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        db.execute(delete(Task).where(Task.robot_id == robot.id))
        robot.loaded_scene_version_id = robot.loaded_scene_digest = None
        robot.loaded_scene_boot_id = robot.latest_scene_load_id = None
        if created:
            db.flush()
            db.delete(robot)


@pytest.fixture
def ready(monkeypatch):
    """Vehicle readiness facts stubbed to allowed (scene admission tested in isolation)."""
    from app.modules.commands import operation_readiness as mod

    real = mod.operation_readiness

    def allowed(*args, **kwargs):
        out = real(*args, **kwargs)
        out["control_frozen"], out["freeze_reasons"], out["freeze_scope"] = False, [], None
        for entry in out["actions"].values():
            entry.update(allowed=True, reasons=[])
        return out

    monkeypatch.setattr(mod, "operation_readiness", allowed)


def _pose(vehicle: str, boot: str, x: float = 0.0, y: float = 0.0, **over) -> None:
    now = datetime.now(UTC).isoformat()
    get_redis().set(
        f"robot:{vehicle}:latest",
        json.dumps(
            {
                "vehicle_id": vehicle,
                "x": x,
                "y": y,
                "theta": 0.0,
                "frame_id": "map",
                "map_code": "SIM_GZ_R002",
                "map_version": "nav-1",
                "map_checksum": CHECKSUM,
                "localization_status": "OK",
                "pose_observed_at": now,
                "pose_received_at": now,
                "pose_boot_id": boot,
                "source_timestamp": now,
                "server_received_at": now,
                "linear_speed": 0.0,
                "angular_speed": 0.0,
                **over,
            }
        ),
    )


def _load(scene_id: str, boot: str, digest: str) -> None:
    """Loaded + confirmed on the current boot (the receipt path is tested in R2/R1C suites)."""
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        robot.loaded_scene_version_id, robot.loaded_scene_boot_id = scene_id, boot
        robot.loaded_scene_digest = digest


def _mission(client, auth, scene_id, kind="PATROL", **body):
    return client.post(
        f"/api/v1/scenes/{scene_id}/sim-missions",
        json={"vehicle_id": SIM_ID, "mission_kind": kind, **body},
        headers=auth,
    )


def _reasons(client, auth, scene_id, kind="PATROL", **body) -> list[str]:
    r = _mission(client, auth, scene_id, kind, **body)
    assert r.status_code == 409, r.text
    return r.json()["error"]["details"]["reasons"]


def test_draft_unloaded_real_and_mismatch_are_refused_server_side(client, auth, sim):
    draft, parts = _full_scene(client, auth)
    co_site(SIM_ID, draft["scene_id"])  # WEB-R4: same site (else SCENE_SITE_MISMATCH first)
    _pose(SIM_ID, sim)
    rid = parts["route"]["route_id"]
    assert "SCENE_DRAFT" in _reasons(client, auth, draft["scene_id"], route_id=rid)
    pub = _publish(client, auth, draft).json()
    assert "SCENE_NOT_LOADED_ON_VEHICLE" in _reasons(client, auth, pub["scene_id"], route_id=rid)
    _load(pub["scene_id"], sim, pub["scene_digest"])
    # loaded on a PREVIOUS boot does not count
    with SessionLocal.begin() as db:
        db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID)).boot_id = str(uuid4())
    assert "SCENE_NOT_LOADED_ON_VEHICLE" in _reasons(client, auth, pub["scene_id"], route_id=rid)
    with SessionLocal.begin() as db:
        db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID)).boot_id = sim
    _pose(SIM_ID, sim, map_checksum="other-checksum")
    assert "NAV_MAP_MISMATCH" in _reasons(client, auth, pub["scene_id"], route_id=rid)
    _pose(SIM_ID, sim, map_checksum=None)
    assert "NAV_MAP_UNVERIFIED" in _reasons(client, auth, pub["scene_id"], route_id=rid)
    _pose(SIM_ID, sim, pose_observed_at="2026-01-01T00:00:00+00:00")
    assert "POSE_STALE" in _reasons(client, auth, pub["scene_id"], route_id=rid)
    # a REAL vehicle is never admitted, whatever its scene state
    r = client.post(
        f"/api/v1/scenes/{pub['scene_id']}/sim-missions",
        json={"vehicle_id": "R002", "mission_kind": "RETURN_HOME"},
        headers=auth,
    )
    assert r.status_code == 409
    assert "REAL_CONTROL_NOT_AUTHORIZED" in r.json()["error"]["details"]["reasons"]
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        assert db.scalar(select(Task).where(Task.robot_id == robot.id)) is None


def test_console_admission_matches_creation_and_names_every_reason(client, auth, sim):
    draft, _ = _full_scene(client, auth)
    _pose(SIM_ID, sim)
    with SessionLocal.begin() as db:
        r002 = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        # 测试隔离：前序模块可能在同一站点留下 SIM_GZ_R002 地图行（uq_map_site_code 冲突）。
        # 先删除其版本（老库可能残留），再删除地图行，最后移动本测试的地图。
        for stale in db.scalars(
            select(Map).where(Map.site_id == r002.site_id, Map.code == "SIM_GZ_R002")
        ).all():
            for version in db.scalars(
                select(MapVersion).where(MapVersion.map_id == stale.id)
            ).all():
                db.delete(version)
            db.flush()  # ORM 无 Map→MapVersion 关系依赖排序：先落版本删除再删地图，避免 FK 冲突
            db.delete(stale)
        db.flush()
        db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID)).site_id = r002.site_id
    # bind the draft to the SIM vehicle console (same site as its map is not required for SIM)
    from app.db.models import MapVersion as _MapVersion

    with SessionLocal.begin() as db:
        version = db.get(_MapVersion, draft["scene_id"])
        db.get(Map, version.map_id).site_id = r002.site_id
    assert (
        client.put(
            f"/api/v1/scenes/{draft['scene_id']}/console-binding",
            json={"vehicle_id": SIM_ID},
            headers=auth,
        ).status_code
        == 200
    )
    view = client.get(f"/api/v1/scenes/console/{SIM_ID}", headers=auth).json()
    adm = view["mission_admission"]
    assert adm["scene_status"] == "DRAFT" and view["authority"]["admits_tasks"] is False
    for action in ("patrol_start", "navigate_to_point", "return_home"):
        assert adm["actions"][action]["allowed"] is False
        assert "SCENE_DRAFT" in adm["actions"][action]["reasons"]
    assert adm["home_point_id"] and adm["executor"] == "SIM_EXECUTOR"


def test_patrol_navigate_home_freeze_targets_from_the_manifest(client, auth, sim, ready):
    draft, parts = _full_scene(client, auth, corridor_on_route=False)
    pub = _publish(client, auth, draft).json()
    _load(pub["scene_id"], sim, pub["scene_digest"])
    _pose(SIM_ID, sim)
    sid, rid = pub["scene_id"], parts["route"]["route_id"]
    key = str(uuid4())
    r = _mission(client, auth, sid, "PATROL", route_id=rid, client_request_id=key)
    assert r.status_code == 201, r.text
    req = r.json()["mission_request"]
    assert req["mission_kind"] == "PATROL" and req["scene_digest"] == pub["scene_digest"]
    wps = req["route_snapshot"]["waypoints"]
    assert [w["arrival"] for w in wps] == ["PASS_THROUGH", "STOP", "PASS_THROUGH", "STOP"]
    assert [w["point_id"] for w in wps] == [p["point_id"] for p in parts["points"]]
    # double click / retry with the same key -> the same mission, no second task
    again = _mission(client, auth, sid, "PATROL", route_id=rid, client_request_id=key)
    assert again.status_code == 201 and again.json()["idempotent_replay"] is True
    assert again.json()["mission_request"]["mission_id"] == req["mission_id"]
    # a second, different mission while the first is active -> TASK_CONFLICT
    home_conflict = _reasons(client, auth, sid, "RETURN_HOME")
    assert "TASK_CONFLICT" in home_conflict
    # cancel is a REQUEST: the task is not CANCELLED until the executor says so
    c = client.post(f"/api/v1/scenes/sim-missions/{req['mission_id']}/cancel", headers=auth)
    assert c.status_code == 200 and c.json()["status"] == "QUEUED"
    m = client.get(f"/api/v1/scenes/sim-missions/{req['mission_id']}", headers=auth).json()
    assert m["cancel_requested_at"] and m["status"] == "QUEUED" and m["executor"] == "SIM_EXECUTOR"
    # W2 §4.1: policy is a fixed server projection per kind (never a client-controlled input)
    assert m["mission_policy"] == "FOLLOW_ROUTE_STOP"
    with SessionLocal.begin() as db:
        db.scalar(select(Task).where(Task.id == r.json()["task_id"])).status = "CANCELLED"
    assert (
        client.post(
            f"/api/v1/scenes/sim-missions/{req['mission_id']}/cancel", headers=auth
        ).status_code
        == 409
    )
    # RETURN_HOME targets exactly the scene's HOME (pose included)
    r = _mission(client, auth, sid, "RETURN_HOME")
    assert r.status_code == 201, r.text
    mh = client.get(
        f"/api/v1/scenes/sim-missions/{r.json()['mission_request']['mission_id']}", headers=auth
    ).json()
    assert mh["mission_policy"] == "RETURN_ROUTE_STOP"
    target = r.json()["mission_request"]["target"]
    manifest = client.get(f"/api/v1/scenes/{sid}/manifest", headers=auth).json()["manifest"]
    home = next(p for p in manifest["points"] if p["kind"] == "RETURN_HOME")
    assert target == {"point_id": home["point_id"], "pose": home["pose"]}
    with SessionLocal.begin() as db:
        db.scalar(select(Task).where(Task.id == r.json()["task_id"])).status = "FAILED"
    wrong = _mission(client, auth, sid, "RETURN_HOME", point_id=parts["points"][0]["point_id"])
    assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "HOME_POINT_MISMATCH"
    # NAVIGATE_TO_POINT: only a point of THIS published version
    p2 = parts["points"][1]
    r = _mission(client, auth, sid, "NAVIGATE_TO_POINT", point_id=p2["point_id"])
    assert r.status_code == 201, r.text
    assert r.json()["mission_request"]["target"]["point_id"] == p2["point_id"]
    mn = client.get(
        f"/api/v1/scenes/sim-missions/{r.json()['mission_request']['mission_id']}", headers=auth
    ).json()
    assert mn["mission_policy"] == "GOAL_NAV_AVOID"
    with SessionLocal.begin() as db:
        db.scalar(select(Task).where(Task.id == r.json()["task_id"])).status = "FAILED"
    stranger = _mission(client, auth, sid, "NAVIGATE_TO_POINT", point_id=str(uuid4()))
    assert stranger.status_code == 422 and stranger.json()["error"]["code"] == "POINT_NOT_IN_SCENE"
    other_route = _mission(client, auth, sid, "PATROL", route_id=str(uuid4()))
    assert other_route.status_code == 422


def test_historical_digest_v1_scene_requires_republish(client, auth, sim, ready, monkeypatch):
    draft, parts = _full_scene(client, auth)
    pub = _publish(client, auth, draft).json()
    _load(pub["scene_id"], sim, pub["scene_digest"])
    _pose(SIM_ID, sim)
    from app.modules.scenes import router as scenes_router

    real = scenes_router._manifest_or_none

    def as_v1(db, version):
        doc = real(db, version)
        if doc:
            doc = dict(doc)
            doc.pop("digest_alg", None)
            doc.pop("route_arrivals", None)
        return doc

    monkeypatch.setattr(scenes_router, "_manifest_or_none", as_v1)
    reasons = _reasons(client, auth, pub["scene_id"], route_id=parts["route"]["route_id"])
    assert "SCENE_DIGEST_V1_REPUBLISH_REQUIRED" in reasons
    r = client.post(
        f"/api/v1/scenes/{pub['scene_id']}/load", json={"vehicle_id": SIM_ID}, headers=auth
    )
    assert (
        r.status_code == 409 and r.json()["error"]["code"] == "SCENE_DIGEST_V1_REPUBLISH_REQUIRED"
    )


def test_stop_readiness_is_independent_of_scene_state(client, auth):
    before = client.get("/api/v1/robots/R002/operation-readiness", headers=auth).json()
    draft, _ = _full_scene(client, auth)
    after = client.get("/api/v1/robots/R002/operation-readiness", headers=auth).json()
    for action in ("stop_motion", "emergency_stop"):
        assert before["actions"][action]["reasons"] == after["actions"][action]["reasons"]

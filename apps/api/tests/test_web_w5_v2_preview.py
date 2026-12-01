"""W5/U19 V2 路线计划预演反例（真实 PostgreSQL；零副作用）。

预演只读：未来触发时间 + 冻结身份快照 + 计划期可判定的原因；不持久化（U19 迁移未获批准 ->
persistable=false），不创建 PatrolPlan/Occurrence/Task/Command/Outbox，无执行端点可调用。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import (
    AuditLog,
    Command,
    Map,
    MapVersion,
    OutboxEvent,
    PatrolPlan,
    PatrolScheduleOccurrence,
    Robot,
    Site,
    Task,
    User,
)
from app.db.session import SessionLocal
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

YAML = (
    "image: sim_r002_gz.pgm\nresolution: 0.05\norigin: [-10.0, -5.0, 0.0]\n"
    "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n"
)
PGM = b"P5\n# firebot SIM synthetic\n40 30\n255\n" + bytes([254]) * (40 * 30)
CHECKSUM = "sim-gz-r002-v1"
CREATED: list[str] = []


@pytest.fixture(autouse=True)
def cleanup():
    yield
    _restore_sites()  # 先把车辆还原到原站点，再删除测试站点（否则 FK 阻止删除）
    if CREATED:
        with SessionLocal.begin() as db:
            map_ids = db.scalars(select(Map.id).where(Map.site_id.in_(CREATED))).all()
            if map_ids:
                db.execute(delete(MapVersion).where(MapVersion.map_id.in_(map_ids)))
                db.execute(delete(Map).where(Map.id.in_(map_ids)))
            db.execute(delete(AuditLog).where(AuditLog.resource_id.in_(CREATED)))
            db.execute(delete(Site).where(Site.id.in_(CREATED)))
        CREATED.clear()


@pytest.fixture(autouse=True)
def baseline() -> None:
    get_redis().flushdb()
    with SessionLocal.begin() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin
        admin.password_hash = hash_password(get_settings().effective_admin_password)
        admin.must_change_password = False
        admin.status = "ACTIVE"


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as value:
        yield value


@pytest.fixture
def auth(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": get_settings().effective_admin_password},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _site(client, auth) -> str:
    r = client.post(
        "/api/v1/sites", json={"code": f"sv_{uuid4().hex[:8]}", "name": "W5预演"}, headers=auth
    )
    assert r.status_code == 201, r.text
    CREATED.append(r.json()["id"])
    return r.json()["id"]


def _scene(client, auth) -> dict:
    r = client.post(
        "/api/v1/scenes/import",
        data={"site_id": _site(client, auth), "map_code": "SIM_GZ_R002", "version": "sim-1"},
        files={
            "yaml_file": ("sim_r002_gz.yaml", YAML.encode(), "text/yaml"),
            "image_file": ("sim_r002_gz.pgm", PGM, "application/octet-stream"),
        },
        headers=auth,
    )
    assert r.status_code == 201, r.text
    return r.json()


def _pt(code, kind="INSPECTION", x=0.0, y=0.0, yaw=0.0):
    return {"point_id": str(uuid4()), "code": code, "kind": kind, "x": x, "y": y, "yaw": yaw}


def _full_scene(client, auth, *, corridor: bool = False, home_count: int = 1):
    s = _scene(client, auth)
    s = client.put(
        f"/api/v1/scenes/{s['scene_id']}/nav-map-checksum",
        json={"expected_revision": s["revision"], "map_checksum": CHECKSUM},
        headers=auth,
    ).json()
    homes = [_pt(f"HOME{i or ''}", "RETURN_HOME", x=float(i)) for i in range(home_count)]
    p = [_pt(f"P{i}", x=float(i)) for i in range(1, 3)]
    corridor_obj = {
        "corridor_id": str(uuid4()),
        "code": "LANE-1",
        "kind": "RIGHT_LANE",
        "centerline": [{"x": 0, "y": 0}, {"x": 5, "y": 0}],
        "width_m": 1.2,
    }
    route = {
        "route_id": str(uuid4()),
        "code": "R1",
        "closed": False,
        "points": [
            {"point_id": p[0]["point_id"], "arrival": "PASS_THROUGH"},
            {"point_id": p[1]["point_id"], "arrival": "STOP"},
        ],
        "corridor_ids": [corridor_obj["corridor_id"]] if corridor else [],
    }
    r = client.put(
        f"/api/v1/scenes/{s['scene_id']}",
        json={
            "expected_revision": s["revision"],
            "points": homes + p,
            "routes": [route],
            "parking_slots": [],
            "corridors": [corridor_obj] if corridor else [],
        },
        headers=auth,
    )
    assert r.status_code == 200, r.text
    return r.json(), route, p


def _publish(client, auth, scene) -> dict:
    r = client.post(
        f"/api/v1/scenes/{scene['scene_id']}/publish",
        json={"expected_revision": scene["revision"]},
        headers=auth,
    )
    assert r.status_code == 200, r.text
    return r.json()


ORIGINAL_SITES: dict[str, str] = {}


def _co_site(scene_id: str, vehicle_id: str = "R001") -> None:
    """测试场景属于独立站点：把车辆移到场景站点（同 r3 测试的 co_site 语义）；记录原站点供还原。"""
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == vehicle_id))
        version = db.get(MapVersion, scene_id)
        assert robot is not None and version is not None
        ORIGINAL_SITES.setdefault(vehicle_id, robot.site_id)
        robot.site_id = db.get(Map, version.map_id).site_id


def _restore_sites() -> None:
    if ORIGINAL_SITES:
        with SessionLocal.begin() as db:
            for vehicle_id, site_id in ORIGINAL_SITES.items():
                robot = db.scalar(select(Robot).where(Robot.vehicle_id == vehicle_id))
                if robot is not None:
                    robot.site_id = site_id
        ORIGINAL_SITES.clear()


def _preview(client, auth, vehicle_id, scene_id, route_id):
    return client.post(
        "/api/v1/plans/v2-preview",
        json={
            "vehicle_id": vehicle_id,
            "scene_id": scene_id,
            "route_id": route_id,
            "schedule": {"frequency": "DAILY", "time": "08:30", "timezone": "Asia/Shanghai"},
            "count": 5,
        },
        headers=auth,
    )


def _counts() -> dict[str, int]:
    with SessionLocal() as db:
        return {
            "plans": db.scalar(select(func.count()).select_from(PatrolPlan)) or 0,
            "occurrences": db.scalar(select(func.count()).select_from(PatrolScheduleOccurrence))
            or 0,
            "tasks": db.scalar(select(func.count()).select_from(Task)) or 0,
            "commands": db.scalar(select(func.count()).select_from(Command)) or 0,
            "outbox": db.scalar(select(func.count()).select_from(OutboxEvent)) or 0,
        }


class TestV2Preview:
    def test_published_scene_previews_occurrences_and_frozen_snapshot(self, client, auth):
        saved, route, points = _full_scene(client, auth)
        pub = _publish(client, auth, saved)
        _co_site(pub["scene_id"])
        r = _preview(client, auth, "R001", pub["scene_id"], route["route_id"])
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["occurrences"]) == 5 and body["timezone"] == "Asia/Shanghai"
        assert body["real_execution"] is False and body["persistable"] is False
        snap = body["snapshot"]
        assert snap["scene_id"] == pub["scene_id"] and snap["scene_digest"] == pub["scene_digest"]
        assert snap["route_code"] == "R1" and snap["nav_map_checksum"] == CHECKSUM
        assert snap["vehicle_id"] == "R001"
        assert body["planning_reasons"] == []
        assert "SCENE_LOADED_ON_VEHICLE" in body["runtime_gates"]

    def test_draft_scene_is_refused_with_a_reason(self, client, auth):
        saved, route, _ = _full_scene(client, auth)
        _co_site(saved["scene_id"])
        r = _preview(client, auth, "R001", saved["scene_id"], route["route_id"])
        assert r.status_code == 200, r.text
        assert "SCENE_DRAFT" in r.json()["planning_reasons"]

    def test_unknown_route_is_named(self, client, auth):
        saved, _, _ = _full_scene(client, auth)
        pub = _publish(client, auth, saved)
        _co_site(pub["scene_id"])
        r = _preview(client, auth, "R001", pub["scene_id"], str(uuid4()))
        assert r.status_code == 200, r.text
        assert "ROUTE_NOT_IN_SCENE" in r.json()["planning_reasons"]
        assert r.json()["snapshot"]["route_code"] is None

    def test_corridor_on_route_names_the_executor_refusal(self, client, auth):
        saved, route, _ = _full_scene(client, auth, corridor=True)
        pub = _publish(client, auth, saved)
        _co_site(pub["scene_id"])
        r = _preview(client, auth, "R001", pub["scene_id"], route["route_id"])
        assert r.status_code == 200, r.text
        assert "EXECUTOR_CORRIDOR_UNSUPPORTED" in r.json()["planning_reasons"]

    def test_cross_site_vehicle_is_named(self, client, auth):
        saved, route, _ = _full_scene(client, auth)
        pub = _publish(client, auth, saved)
        r = _preview(client, auth, "R001", pub["scene_id"], route["route_id"])
        assert r.status_code == 200, r.text
        assert "SCENE_SITE_MISMATCH" in r.json()["planning_reasons"]

    def test_preview_is_side_effect_free(self, client, auth):
        saved, route, _ = _full_scene(client, auth)
        pub = _publish(client, auth, saved)
        _co_site(pub["scene_id"])
        before = _counts()
        for _ in range(2):
            assert (
                _preview(client, auth, "R001", pub["scene_id"], route["route_id"]).status_code
                == 200
            )
        assert _counts() == before

    def test_no_execution_endpoint_exists(self, client, auth):
        """启用/执行入口不存在：任何计划执行路径都无从调用（P03 强制禁止执行）。"""
        saved, route, _ = _full_scene(client, auth)
        pub = _publish(client, auth, saved)
        for path in (
            "/api/v1/plans/execution/enable",
            f"/api/v1/plans/{pub['scene_id']}/enable",
            "/api/v1/plans/run-now",
        ):
            r = client.post(path, json={}, headers=auth)
            assert r.status_code in (404, 405), (path, r.status_code)

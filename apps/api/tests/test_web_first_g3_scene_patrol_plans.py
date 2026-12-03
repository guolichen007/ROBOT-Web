"""WEB-FIRST G3：V2.1 场景巡检计划持久化（真实 PostgreSQL；执行零副作用）。

覆盖：创建 / 读取 / 修改 / 复制 / 暂停 / 恢复 / 归档 / 时间预演 / 并发修改 / revision 冲突 /
scene_digest 不匹配 / route 不属于场景 / 车辆与场景站点不一致 / 未发布场景 / 地图 checksum 缺失 /
无效周期 / 无效时区 / 重复请求（幂等）/ 消防动作禁止 / 能力未知标注 / enable 恒 409 且零执行副作用 /
冻结快照不随新发布版本改变 / 旧版 /plans 不受影响 / 站点隔离。
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import (
    AuditLog,
    Command,
    IdempotencyRecord,
    Map,
    MapVersion,
    OutboxEvent,
    PatrolPlan,
    PatrolScheduleOccurrence,
    Robot,
    SceneLoadRequest,
    ScenePatrolPlan,
    Site,
    Task,
    User,
)
from app.db.session import SessionLocal
from app.main import app
from app.modules.scene_plans.router import ScheduleIn, schedule_occurrences
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

YAML = (
    "image: spp_map.pgm\nresolution: 0.05\norigin: [-10.0, -5.0, 0.0]\n"
    "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n"
)
PGM = b"P5\n# spp synthetic\n40 30\n255\n" + bytes([254]) * (40 * 30)
CHECKSUM = "spp-map-checksum-v1"
CREATED_SITES: list[str] = []
ORIGINAL_SITES: dict[str, str] = {}
BASE = "/api/v1/scene-patrol-plans"
SCHEDULE = {"frequency": "DAILY", "times": ["08:30"], "timezone": "Asia/Shanghai"}


@pytest.fixture(autouse=True)
def baseline():
    get_redis().flushdb()
    with SessionLocal.begin() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin
        admin.password_hash = hash_password(get_settings().effective_admin_password)
        admin.must_change_password = False
        admin.status = "ACTIVE"
    yield
    _restore_sites()
    with SessionLocal.begin() as db:
        if CREATED_SITES:
            plan_ids = db.scalars(
                select(ScenePatrolPlan.id).where(ScenePatrolPlan.site_id.in_(CREATED_SITES))
            ).all()
            db.execute(delete(ScenePatrolPlan).where(ScenePatrolPlan.site_id.in_(CREATED_SITES)))
            if plan_ids:
                db.execute(delete(AuditLog).where(AuditLog.resource_id.in_(plan_ids)))
            map_ids = db.scalars(select(Map.id).where(Map.site_id.in_(CREATED_SITES))).all()
            if map_ids:
                db.execute(delete(MapVersion).where(MapVersion.map_id.in_(map_ids)))
                db.execute(delete(Map).where(Map.id.in_(map_ids)))
            db.execute(delete(AuditLog).where(AuditLog.resource_id.in_(CREATED_SITES)))
            db.execute(delete(Site).where(Site.id.in_(CREATED_SITES)))
        db.execute(
            delete(IdempotencyRecord).where(IdempotencyRecord.endpoint.like("/scene-patrol-plans%"))
        )
    CREATED_SITES.clear()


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
        "/api/v1/sites", json={"code": f"spp_{uuid4().hex[:8]}", "name": "G3计划"}, headers=auth
    )
    assert r.status_code == 201, r.text
    CREATED_SITES.append(r.json()["id"])
    return r.json()["id"]


def _pt(code, kind="INSPECTION", x=0.0, y=0.0):
    return {"point_id": str(uuid4()), "code": code, "kind": kind, "x": x, "y": y, "yaw": 0.0}


def _scene(client, auth, *, site_id=None, checksum=True, version="spp-1", publish=True):
    site_id = site_id or _site(client, auth)
    r = client.post(
        "/api/v1/scenes/import",
        data={"site_id": site_id, "map_code": "SPP_MAP", "version": version},
        files={
            "yaml_file": ("spp_map.yaml", YAML.encode(), "text/yaml"),
            "image_file": ("spp_map.pgm", PGM, "application/octet-stream"),
        },
        headers=auth,
    )
    assert r.status_code == 201, r.text
    s = r.json()
    if checksum:
        s = client.put(
            f"/api/v1/scenes/{s['scene_id']}/nav-map-checksum",
            json={"expected_revision": s["revision"], "map_checksum": CHECKSUM},
            headers=auth,
        ).json()
    home = _pt("HOME", "RETURN_HOME", x=0.2)
    p = [_pt(f"P{i}", x=float(i)) for i in range(1, 4)]
    route = {
        "route_id": str(uuid4()),
        "code": "R1",
        "closed": False,
        "points": [
            {"point_id": p[0]["point_id"], "arrival": "PASS_THROUGH"},
            {"point_id": p[1]["point_id"], "arrival": "STOP"},
            {"point_id": p[2]["point_id"], "arrival": "STOP"},
        ],
        "corridor_ids": [],
    }
    r = client.put(
        f"/api/v1/scenes/{s['scene_id']}",
        json={
            "expected_revision": s["revision"],
            "points": [home, *p],
            "routes": [route],
            "parking_slots": [],
            "corridors": [],
        },
        headers=auth,
    )
    assert r.status_code == 200, r.text
    s = r.json()
    if publish:
        r = client.post(
            f"/api/v1/scenes/{s['scene_id']}/publish",
            json={"expected_revision": s["revision"]},
            headers=auth,
        )
        assert r.status_code == 200, r.text
        s = r.json()
    return s, route, p, site_id


def _co_site(site_id: str, vehicle_id: str = "R001") -> None:
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == vehicle_id))
        assert robot is not None
        ORIGINAL_SITES.setdefault(vehicle_id, robot.site_id)
        robot.site_id = site_id


def _restore_sites() -> None:
    if ORIGINAL_SITES:
        with SessionLocal.begin() as db:
            for vehicle_id, site_id in ORIGINAL_SITES.items():
                robot = db.scalar(select(Robot).where(Robot.vehicle_id == vehicle_id))
                if robot is not None:
                    robot.site_id = site_id
        ORIGINAL_SITES.clear()


def _body(scene, route, points, **over):
    body = {
        "name": f"G3 计划 {uuid4().hex[:6]}",
        "description": "测试",
        "vehicle_id": "R001",
        "scene_id": scene["scene_id"],
        "route_id": route["route_id"],
        "expected_scene_digest": scene["scene_digest"],
        "schedule": SCHEDULE,
        "waypoint_actions": [
            {
                "action_id": "a1",
                "action_type": "CAPTURE_RGB",
                "point_id": points[1]["point_id"],
                "order": 0,
                "timeout_s": 30,
                "required": True,
                "failure_policy": "REQUIRE_OPERATOR",
            },
            {
                "action_id": "a2",
                "action_type": "WAIT",
                "point_id": points[1]["point_id"],
                "order": 1,
                "timeout_s": 30,
                "required": False,
                "failure_policy": "CONTINUE",
                "params": {"seconds": 5},
            },
        ],
    }
    body.update(over)
    return body


def _create(client, auth, body, key=None):
    return client.post(BASE, json=body, headers={**auth, "Idempotency-Key": key or str(uuid4())})


def _side_effects() -> dict[str, int]:
    with SessionLocal() as db:
        return {
            "tasks": db.scalar(select(func.count()).select_from(Task)) or 0,
            "commands": db.scalar(select(func.count()).select_from(Command)) or 0,
            "outbox": db.scalar(select(func.count()).select_from(OutboxEvent)) or 0,
            "scene_loads": db.scalar(select(func.count()).select_from(SceneLoadRequest)) or 0,
            "legacy_plans": db.scalar(select(func.count()).select_from(PatrolPlan)) or 0,
            "occurrences": db.scalar(select(func.count()).select_from(PatrolScheduleOccurrence))
            or 0,
        }


@pytest.fixture
def ready(client, auth):
    scene, route, points, site_id = _scene(client, auth)
    _co_site(site_id)
    return scene, route, points


class TestCreateAndRead:
    def test_create_freezes_scene_identity_and_route_snapshot(self, client, auth, ready):
        scene, route, points = ready
        before = _side_effects()
        r = _create(client, auth, _body(scene, route, points))
        assert r.status_code == 201, r.text
        plan = r.json()
        assert plan["status"] == "DRAFT" and plan["execution_mode"] == "PREVIEW_ONLY"
        assert plan["real_execution"] is False and plan["revision"] == 1
        assert plan["plan_code"].startswith("SPP-")
        assert plan["scene_digest"] == scene["scene_digest"]
        assert plan["nav_map_checksum"] == CHECKSUM and plan["nav_map_code"] == "SPP_MAP"
        snap = plan["route_snapshot"]
        assert [w["point_id"] for w in snap["waypoints"]] == [
            x["point_id"] for x in route["points"]
        ]
        assert [w["arrival"] for w in snap["waypoints"]] == ["PASS_THROUGH", "STOP", "STOP"]
        assert snap["home_point_id"] and snap["closed"] is False
        assert plan["scene_identity_state"] == "FROZEN_MATCH"
        acts = {a["action_id"]: a for a in plan["waypoint_actions"]}
        assert acts["a1"]["capability_requirement"] == "roof_rgb"
        assert acts["a2"]["capability_state"] == "NOT_REQUIRED"
        # 执行隔离：没有任何 Task/Command/Outbox/SceneLoad/旧计划/occurrence
        assert _side_effects() == before
        got = client.get(f"{BASE}/{plan['id']}", headers=auth)
        assert got.status_code == 200 and got.json()["route_code_snapshot"] == "R1"
        listed = client.get(BASE, params={"vehicle_id": "R001"}, headers=auth).json()
        assert any(x["id"] == plan["id"] for x in listed)
        with SessionLocal() as db:
            assert db.scalar(
                select(AuditLog).where(
                    AuditLog.resource_id == plan["id"],
                    AuditLog.action == "SCENE_PATROL_PLAN_CREATE",
                )
            )

    def test_capability_unknown_is_labelled_not_assumed(self, client, auth, ready):
        scene, route, points = ready
        body = _body(scene, route, points)
        body["waypoint_actions"][0]["action_type"] = "CAPTURE_THERMAL"
        plan = _create(client, auth, body).json()
        a1 = next(a for a in plan["waypoint_actions"] if a["action_id"] == "a1")
        assert a1["capability_level"] in ("UNKNOWN", "DECLARED")
        assert a1["capability_level"] not in ("CONTRACT_VERIFIED", "FIELD_VERIFIED")
        if a1["capability_level"] == "UNKNOWN":
            assert a1["capability_state"] == "CAPABILITY_UNKNOWN"

    def test_idempotent_replay_and_key_conflict(self, client, auth, ready):
        scene, route, points = ready
        body = _body(scene, route, points)
        key = str(uuid4())
        first = _create(client, auth, body, key)
        again = _create(client, auth, body, key)
        assert first.status_code == 201 and again.status_code in (200, 201)
        assert again.json()["id"] == first.json()["id"]
        other = _create(client, auth, {**body, "name": "另一个名字"}, key)
        assert other.status_code == 409
        assert other.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"
        with SessionLocal() as db:
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(ScenePatrolPlan)
                    .where(ScenePatrolPlan.name == body["name"])
                )
                == 1
            )

    def test_duplicate_name_same_vehicle_refused(self, client, auth, ready):
        scene, route, points = ready
        body = _body(scene, route, points)
        assert _create(client, auth, body).status_code == 201
        r = _create(client, auth, body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "PLAN_NAME_EXISTS"


class TestCounterexamples:
    def test_unpublished_scene_refused(self, client, auth):
        scene, route, points, site_id = _scene(client, auth, publish=False)
        _co_site(site_id)
        body = _body(scene, route, points, expected_scene_digest="0" * 64)
        r = _create(client, auth, body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "SCENE_NOT_PUBLISHED"

    def test_scene_digest_mismatch_refused(self, client, auth, ready):
        scene, route, points = ready
        r = _create(client, auth, _body(scene, route, points, expected_scene_digest="f" * 64))
        assert r.status_code == 409 and r.json()["error"]["code"] == "SCENE_DIGEST_MISMATCH"

    def test_route_not_in_scene_refused(self, client, auth, ready):
        scene, route, points = ready
        r = _create(client, auth, _body(scene, route, points, route_id=str(uuid4())))
        assert r.status_code == 422 and r.json()["error"]["code"] == "ROUTE_NOT_IN_SCENE"

    def test_vehicle_scene_site_mismatch_refused(self, client, auth):
        scene, route, points, _ = _scene(client, auth)  # 车辆不移到场景站点
        r = _create(client, auth, _body(scene, route, points))
        assert r.status_code == 422 and r.json()["error"]["code"] == "PLAN_SCENE_SITE_MISMATCH"

    def test_missing_nav_map_checksum_refused(self, client, auth):
        # 没有校验和的场景无法发布（发布门禁），因此计划侧不可能拿到「已发布但无校验和」
        site_id = _site(client, auth)
        r = client.post(
            "/api/v1/scenes/import",
            data={"site_id": site_id, "map_code": "SPP_NOCK", "version": "nock-1"},
            files={
                "yaml_file": ("spp_map.yaml", YAML.encode(), "text/yaml"),
                "image_file": ("spp_map.pgm", PGM, "application/octet-stream"),
            },
            headers=auth,
        )
        s = r.json()
        pub = client.post(
            f"/api/v1/scenes/{s['scene_id']}/publish",
            json={"expected_revision": s["revision"]},
            headers=auth,
        )
        assert pub.status_code in (409, 422)
        _co_site(site_id)
        body = _body(
            {"scene_id": s["scene_id"], "scene_digest": "0" * 64},
            {"route_id": str(uuid4())},
            [_pt("X"), _pt("Y")],
        )
        r = _create(client, auth, body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "SCENE_NOT_PUBLISHED"

    @pytest.mark.parametrize(
        "schedule,code",
        [
            ({"frequency": "WEEKLY", "times": ["08:00"], "timezone": "Asia/Shanghai"}, 422),
            ({"frequency": "DAILY", "times": ["25:00"], "timezone": "Asia/Shanghai"}, 422),
            ({"frequency": "ONCE", "times": ["08:00"], "timezone": "Asia/Shanghai"}, 422),
            (
                {
                    "frequency": "DAILY",
                    "times": ["08:00"],
                    "timezone": "Asia/Shanghai",
                    "valid_from": "2027-02-01",
                    "valid_until": "2027-01-01",
                },
                422,
            ),
            ({"frequency": "DAILY", "times": ["08:00", "08:00"], "timezone": "UTC"}, 422),
        ],
    )
    def test_invalid_schedule_refused(self, client, auth, ready, schedule, code):
        scene, route, points = ready
        r = _create(client, auth, _body(scene, route, points, schedule=schedule))
        assert r.status_code == code, r.text

    def test_invalid_timezone_refused(self, client, auth, ready):
        scene, route, points = ready
        sched = {"frequency": "DAILY", "times": ["08:00"], "timezone": "Mars/Olympus"}
        r = _create(client, auth, _body(scene, route, points, schedule=sched))
        assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_TIMEZONE"

    @pytest.mark.parametrize(
        "bad", ["FIRE_SHIELD_OPEN", "EXTINGUISH", "WATER_VALVE_OPEN", "NAVIGATE"]
    )
    def test_fire_device_and_unknown_actions_refused(self, client, auth, ready, bad):
        scene, route, points = ready
        body = _body(scene, route, points)
        body["waypoint_actions"][0]["action_type"] = bad
        r = _create(client, auth, body)
        assert r.status_code == 422
        expected = "ACTION_TYPE_UNKNOWN" if bad == "NAVIGATE" else "ACTION_FIRE_DEVICE_FORBIDDEN"
        assert r.json()["error"]["code"] == expected

    def test_action_on_point_outside_route_refused(self, client, auth, ready):
        scene, route, points = ready
        body = _body(scene, route, points)
        body["waypoint_actions"][0]["point_id"] = str(uuid4())
        r = _create(client, auth, body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "ACTION_POINT_NOT_IN_ROUTE"

    def test_execution_flags_refused(self, client, auth, ready):
        scene, route, points = ready
        for over in ({"enabled": True}, {"execution_mode": "EXECUTE"}):
            r = _create(client, auth, _body(scene, route, points, **over))
            assert r.status_code == 409 and r.json()["error"]["code"] == "PLAN_EXECUTION_FORBIDDEN"


class TestLifecycle:
    def test_update_copy_pause_resume_archive_with_revision_guard(self, client, auth, ready):
        scene, route, points = ready
        before = _side_effects()
        plan = _create(client, auth, _body(scene, route, points)).json()
        body = _body(scene, route, points, name=plan["name"] + "-改", expected_revision=1)
        body["schedule"] = {
            "frequency": "WEEKLY",
            "times": ["09:00", "21:00"],
            "weekdays": ["MON", "FRI"],
            "timezone": "Europe/Berlin",
        }
        upd = client.put(f"{BASE}/{plan['id']}", json=body, headers=auth)
        assert upd.status_code == 200, upd.text
        assert upd.json()["revision"] == 2 and upd.json()["schedule"]["timezone"] == "Europe/Berlin"
        stale = client.put(f"{BASE}/{plan['id']}", json=body, headers=auth)
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "PLAN_REVISION_CONFLICT"
        copy = client.post(
            f"{BASE}/{plan['id']}/copy",
            json={"name": "复制计划 " + uuid4().hex[:4]},
            headers={**auth, "Idempotency-Key": str(uuid4())},
        )
        assert copy.status_code == 201, copy.text
        assert copy.json()["id"] != plan["id"] and copy.json()["revision"] == 1
        assert copy.json()["route_snapshot"] == upd.json()["route_snapshot"]
        pause = client.post(
            f"{BASE}/{plan['id']}/pause", json={"expected_revision": 2}, headers=auth
        )
        assert pause.status_code == 200 and pause.json()["status"] == "PAUSED"
        bad = client.post(f"{BASE}/{plan['id']}/pause", json={"expected_revision": 3}, headers=auth)
        assert bad.status_code == 409 and bad.json()["error"]["code"] == "PLAN_STATUS_INVALID"
        resume = client.post(
            f"{BASE}/{plan['id']}/resume", json={"expected_revision": 3}, headers=auth
        )
        assert resume.status_code == 200 and resume.json()["status"] == "DRAFT"
        arch = client.post(
            f"{BASE}/{plan['id']}/archive", json={"expected_revision": 4}, headers=auth
        )
        assert arch.status_code == 200 and arch.json()["status"] == "ARCHIVED"
        edit_archived = client.put(
            f"{BASE}/{plan['id']}", json={**body, "expected_revision": 5}, headers=auth
        )
        assert edit_archived.status_code == 409
        assert edit_archived.json()["error"]["code"] == "PLAN_ARCHIVED"
        assert _side_effects() == before
        with SessionLocal() as db:
            actions = set(
                db.scalars(select(AuditLog.action).where(AuditLog.resource_id == plan["id"])).all()
            )
        assert {
            "SCENE_PATROL_PLAN_CREATE",
            "SCENE_PATROL_PLAN_UPDATE",
            "SCENE_PATROL_PLAN_PAUSE",
            "SCENE_PATROL_PLAN_RESUME_DRAFT",
            "SCENE_PATROL_PLAN_ARCHIVE",
        } <= actions

    def test_concurrent_updates_exactly_one_wins(self, client, auth, ready):
        scene, route, points = ready
        plan = _create(client, auth, _body(scene, route, points)).json()
        results: list[int] = []

        def worker(i: int) -> None:
            with TestClient(app) as c:
                body = _body(scene, route, points, name=f"并发-{i}", expected_revision=1)
                results.append(c.put(f"{BASE}/{plan['id']}", json=body, headers=auth).status_code)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results).count(200) == 1, results
        assert all(code in (200, 409) for code in results), results
        assert client.get(f"{BASE}/{plan['id']}", headers=auth).json()["revision"] == 2

    def test_frozen_snapshot_survives_a_newer_published_version(self, client, auth, ready):
        scene, route, points = ready
        plan = _create(client, auth, _body(scene, route, points)).json()
        draft = client.post(
            f"/api/v1/scenes/{scene['scene_id']}/drafts", json={"version": "spp-2"}, headers=auth
        ).json()
        moved = [
            {
                "point_id": p["point_id"],
                "code": p["code"],
                "kind": p["kind"],
                "x": p["x"] + 0.5,
                "y": p["y"],
                "yaw": p["yaw"],
            }
            for p in draft["points"]
        ]
        saved = client.put(
            f"/api/v1/scenes/{draft['scene_id']}",
            json={
                "expected_revision": draft["revision"],
                "points": moved,
                "routes": [
                    {
                        "route_id": r["route_id"],
                        "code": r["code"],
                        "closed": r["closed"],
                        "points": r["points"],
                        "corridor_ids": r.get("corridor_ids", []),
                    }
                    for r in draft["routes"]
                ],
                "parking_slots": [],
                "corridors": [],
            },
            headers=auth,
        ).json()
        client.post(
            f"/api/v1/scenes/{draft['scene_id']}/publish",
            json={"expected_revision": saved["revision"]},
            headers=auth,
        )
        again = client.get(f"{BASE}/{plan['id']}", headers=auth).json()
        assert again["scene_id"] == scene["scene_id"]
        assert again["scene_digest"] == plan["scene_digest"]
        assert again["route_snapshot"] == plan["route_snapshot"]


class TestPreviewAndEnable:
    def test_preview_counts_and_zero_side_effects(self, client, auth, ready):
        scene, route, points = ready
        plan = _create(client, auth, _body(scene, route, points)).json()
        before = _side_effects()
        r = client.post(f"{BASE}/{plan['id']}/preview", json={"count": 5}, headers=auth)
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["occurrences"]) == 5
        assert body["real_execution"] is False and body["persisted"] is False
        assert all(o["local"].endswith("+08:00") for o in body["occurrences"])
        assert body["snapshot"]["scene_digest"] == scene["scene_digest"]
        assert "SCENE_LOADED_ON_VEHICLE" in body["runtime_gates"]
        assert _side_effects() == before

    def test_conflicting_schedule_is_reported(self, client, auth, ready):
        scene, route, points = ready
        first = _create(client, auth, _body(scene, route, points)).json()
        r = client.post(
            f"{BASE}/schedule-preview",
            json={"schedule": SCHEDULE, "count": 3, "vehicle_id": "R001"},
            headers=auth,
        )
        assert r.status_code == 200
        assert any(c["plan_id"] == first["id"] for c in r.json()["conflicts"])
        excluded = client.post(
            f"{BASE}/schedule-preview",
            json={
                "schedule": SCHEDULE,
                "count": 3,
                "vehicle_id": "R001",
                "exclude_plan_id": first["id"],
            },
            headers=auth,
        ).json()
        assert not any(c["plan_id"] == first["id"] for c in excluded["conflicts"])

    def test_enable_is_always_409_with_audit_and_no_execution(self, client, auth, ready):
        scene, route, points = ready
        plan = _create(client, auth, _body(scene, route, points)).json()
        before = _side_effects()
        r = client.post(f"{BASE}/{plan['id']}/enable", headers=auth)
        assert r.status_code == 409 and r.json()["error"]["code"] == "PLAN_EXECUTION_FORBIDDEN"
        assert _side_effects() == before
        assert client.get(f"{BASE}/{plan['id']}", headers=auth).json()["status"] == "DRAFT"
        with SessionLocal() as db:
            row = db.scalar(
                select(AuditLog).where(
                    AuditLog.resource_id == plan["id"],
                    AuditLog.action == "SCENE_PATROL_PLAN_ENABLE_REJECTED",
                )
            )
            assert row is not None and row.result == "REJECTED"

    def test_legacy_plans_endpoint_unaffected(self, client, auth, ready):
        r = client.get("/api/v1/plans", headers=auth)
        assert r.status_code == 200


class TestScheduleMath:
    NOW = datetime(2026, 3, 27, 12, 0, tzinfo=UTC)

    def test_weekly_multiple_times_in_order(self):
        spec = ScheduleIn(
            frequency="WEEKLY", times=["21:00", "09:00"], weekdays=["MON", "FRI"], timezone="UTC"
        )
        occ, _ = schedule_occurrences(spec, 4, now=self.NOW)  # 2026-03-27 is a Friday
        assert [o["local"][:16] for o in occ] == [
            "2026-03-27T21:00",
            "2026-03-30T09:00",
            "2026-03-30T21:00",
            "2026-04-03T09:00",
        ]

    def test_dst_gap_is_skipped_and_reported(self):
        # Europe/Berlin springs forward 2026-03-29 02:00 → 03:00: 02:30 does not exist that day
        spec = ScheduleIn(frequency="DAILY", times=["02:30"], timezone="Europe/Berlin")
        occ, notes = schedule_occurrences(spec, 3, now=self.NOW)
        days = [o["local"][:10] for o in occ]
        assert "2026-03-29" not in days and days[:2] == ["2026-03-28", "2026-03-30"]
        assert any(n.startswith("DST_GAP_SKIPPED:2026-03-29T02:30") for n in notes)

    def test_dst_ambiguous_takes_first(self):
        # Europe/Berlin falls back 2026-10-25 03:00 → 02:00: 02:30 happens twice
        spec = ScheduleIn(
            frequency="ONCE", times=["02:30"], date="2026-10-25", timezone="Europe/Berlin"
        )
        occ, notes = schedule_occurrences(spec, 2, now=self.NOW)
        assert len(occ) == 1 and occ[0]["local"] == "2026-10-25T02:30:00+02:00"
        assert any(n.startswith("DST_AMBIGUOUS_FIRST") for n in notes)

    def test_validity_window_bounds_occurrences(self):
        spec = ScheduleIn(
            frequency="DAILY",
            times=["08:00"],
            timezone="Asia/Shanghai",
            valid_from="2026-04-10",
            valid_until="2026-04-12",
        )
        occ, _ = schedule_occurrences(spec, 10, now=self.NOW)
        assert [o["local"][:10] for o in occ] == ["2026-04-10", "2026-04-11", "2026-04-12"]

    def test_past_once_has_no_future_occurrence(self):
        spec = ScheduleIn(frequency="ONCE", times=["08:00"], date="2026-01-01", timezone="UTC")
        occ, notes = schedule_occurrences(spec, 5, now=self.NOW)
        assert occ == [] and "NO_FUTURE_OCCURRENCE" in notes

    def test_server_timezone_not_browser_timezone(self):
        spec = ScheduleIn(frequency="DAILY", times=["08:00"], timezone="America/New_York")
        occ, _ = schedule_occurrences(spec, 1, now=self.NOW)
        assert occ[0]["local"].endswith("-04:00")  # EDT after 2026-03-08
        utc = datetime.fromisoformat(occ[0]["utc"].replace("Z", "+00:00"))
        assert utc.hour == 12 and utc - self.NOW < timedelta(days=2)

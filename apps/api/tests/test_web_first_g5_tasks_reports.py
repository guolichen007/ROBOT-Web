"""WEB-FIRST G5：任务进度/异常投影 + 报告分类与追溯（真实 PostgreSQL）。

- 进度只来自车端反馈：无反馈不显示百分比；航点进度 = waypoint_index / waypoint_total。
- CANCEL_REQUESTED ≠ CANCELLED；TIMEOUT ≠ FAILED；NEEDS_REVIEW ≠ SUCCEEDED。
- 报告分类：SIM 任务 / MOCK 数据源一律 SIMULATED_REPORT（不冒充真实报告）；无数据显示未采集。
- 报告含场景版本 / scene_digest / 路线快照 / 航点结果 / 时间线（服务端接收时间 + 源时间）。
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import Map, PatrolReport, Robot, Task, TaskEvent, User
from app.db.session import SessionLocal
from app.main import app
from app.modules.reports.router import _report_class
from app.modules.tasks.progress import classify, effective_status, exception_view, progress_view
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

CREATED: list[str] = []
DIGEST = "c" * 64


@pytest.fixture(autouse=True)
def cleanup():
    yield
    with SessionLocal.begin() as db:
        if CREATED:
            db.execute(delete(PatrolReport).where(PatrolReport.task_id.in_(CREATED)))
            db.execute(delete(TaskEvent).where(TaskEvent.task_id.in_(CREATED)))
            db.execute(delete(Task).where(Task.id.in_(CREATED)))
        CREATED.clear()


@pytest.fixture
def client():
    get_redis().flushdb()
    with SessionLocal.begin() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        admin.password_hash = hash_password(get_settings().effective_admin_password)
        admin.must_change_password = False
        admin.status = "ACTIVE"
    with TestClient(app) as c:
        token = c.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": get_settings().effective_admin_password},
        ).json()["access_token"]
        c.headers["Authorization"] = f"Bearer {token}"
        yield c


def _sim_task(status="EXECUTING", waypoint_index=None, **params_over) -> str:
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R001"))
        map_row = db.scalar(select(Map).where(Map.site_id == robot.site_id).limit(1))
        wps = [
            {"index": i, "point_id": f"p{i}", "pose": {}, "arrival": a}
            for i, a in enumerate(["PASS_THROUGH", "STOP", "STOP"])
        ]
        params = {
            "mission_id": str(uuid4()),
            "mission_kind": "PATROL",
            "scene_id": "scene-x",
            "executor": "SIM_EXECUTOR",
            "request": {
                "scene_id": "scene-x",
                "scene_version": 4,
                "scene_digest": DIGEST,
                "nav_map_code": "SIM_MAP",
                "nav_map_checksum": "ck-1",
                "route_snapshot": {"route_id": "r1", "closed": False, "waypoints": wps},
            },
            "v21": {
                "environment": "SIM",
                "waypoint_index": waypoint_index,
                "waypoint_total": 3,
            },
            **params_over,
        }
        task = Task(
            task_code=f"G5{uuid4().hex[:8]}",
            robot_id=robot.id,
            type="SIM_V21_MISSION",
            status=status,
            phase=status,
            progress=0,
            map_id_snapshot=map_row.id if map_row else None,
            map_version_snapshot="sim-4",
            semantic_revision_snapshot=1,
            parameters_json=params,
            created_by=db.scalar(select(User.id).where(User.username == "admin")),
        )
        db.add(task)
        db.flush()
        db.add(
            TaskEvent(
                task_id=task.id,
                status=status,
                phase=status,
                progress=0,
                payload_json={"source_timestamp": "2026-12-03T08:00:00+00:00"},
            )
        )
        CREATED.append(task.id)
        return task.id


def fake(status="EXECUTING", progress=0, failure_code=None, **params):
    return SimpleNamespace(
        status=status, progress=progress, failure_code=failure_code, parameters_json=params
    )


class TestProgressProjection:
    def test_no_feedback_no_fake_percent(self):
        v = progress_view(fake(), [])
        assert v["progress_source"] == "NO_FEEDBACK" and v["percent"] is None

    def test_waypoint_progress_only_from_feedback(self):
        v = progress_view(fake(v21={"waypoint_index": None, "waypoint_total": 4}), [])
        assert v["progress_source"] == "NO_FEEDBACK" and v["percent"] is None
        v = progress_view(fake(v21={"waypoint_index": 2, "waypoint_total": 4}), [])
        assert v["progress_source"] == "VEHICLE_FEEDBACK"
        assert v["completed_waypoints"] == 2 and v["percent"] == 50.0

    def test_status_semantics_are_not_collapsed(self):
        cancel = fake(status="EXECUTING", cancel_requested_at="t")
        assert effective_status(cancel) == "CANCEL_REQUESTED"
        done = fake(status="CANCELLED", cancel_requested_at="t", cancel_confirmed_at="t2")
        assert effective_status(done) == "CANCELLED"
        for st in ("TIMEOUT", "NEEDS_REVIEW"):
            ev = exception_view(fake(status=st), [])
            assert ev["effective_status"] == st
            assert ev["requires_operator"] is True
            assert "OUTCOME_UNKNOWN" in ev["exception_kinds"]
        assert "≠ 失败" in exception_view(fake(status="TIMEOUT"), [])["status_semantics"]
        assert "≠ 成功" in exception_view(fake(status="NEEDS_REVIEW"), [])["status_semantics"]

    @pytest.mark.parametrize(
        "code,kind",
        [
            ("ROBOT_OFFLINE", "VEHICLE_OFFLINE"),
            ("POSE_NOT_LIVE", "LOCALIZATION_LOST"),
            ("NAV_MAP_IDENTITY_MISMATCH", "MAP_MISMATCH"),
            ("SENSOR_THERMAL_LOST", "SENSOR_FAILURE"),
            ("GOAL_TIMEOUT", "NAVIGATION_TIMEOUT"),
            ("ACK_REJECTED", "TASK_REJECTED"),
            ("PUBLISHED_UNCONFIRMED", "OUTCOME_UNKNOWN"),
            ("FINAL_POSE_UNVERIFIED", "NEEDS_VERIFICATION"),
            ("SOMETHING_NEW", "OTHER"),
        ],
    )
    def test_exception_classification(self, code, kind):
        assert classify(code) == kind

    def test_unknown_codes_keep_raw_code(self):
        ev = exception_view(fake(status="FAILED", failure_code="WEIRD_X"), [])
        assert ev["exception_kinds"] == ["OTHER"] and ev["raw_codes"] == ["WEIRD_X"]


class TestReportClassification:
    def test_mock_or_sim_is_simulated(self):
        sim = fake(status="SUCCEEDED", executor="SIM_EXECUTOR")
        sim.type = "SIM_V21_MISSION"
        assert _report_class(sim, None, []) == "SIMULATED_REPORT"

    def test_real_classes_when_not_simulated(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "mock_enabled", False)
        real_robot = SimpleNamespace(vehicle_id="R002")
        t = fake(status="SUCCEEDED")
        t.type = "PATROL"
        assert _report_class(t, real_robot, []) == "NO_DATA"
        obs_ok = SimpleNamespace(source_timestamp="x")
        obs_missing = SimpleNamespace(source_timestamp=None)
        assert _report_class(t, real_robot, [obs_ok]) == "REAL_REPORT"
        assert _report_class(t, real_robot, [obs_ok, obs_missing]) == "PARTIAL_REPORT"
        t.status = "FAILED"
        assert _report_class(t, real_robot, [obs_ok]) == "PARTIAL_REPORT"


class TestApi:
    def test_task_detail_projection(self, client):
        tid = _sim_task(status="EXECUTING", waypoint_index=1, cancel_requested_at="2026-12-03")
        body = client.get(f"/api/v1/tasks/{tid}").json()
        assert body["progress_view"]["progress_source"] == "VEHICLE_FEEDBACK"
        assert body["progress_view"]["completed_waypoints"] == 1
        assert body["exception_view"]["effective_status"] == "CANCEL_REQUESTED"
        assert len(body["route_snapshot"]["waypoints"]) == 3

    def test_report_traceability_and_simulated_label(self, client):
        tid = _sim_task(status="SUCCEEDED", waypoint_index=2)
        r = client.post(f"/api/v1/patrol-reports/tasks/{tid}")
        assert r.status_code == 201, r.text
        summary = r.json()["summary_json"]
        assert summary["report_class"] == "SIMULATED_REPORT"
        t = summary["traceability"]
        assert t["scene_digest"] == DIGEST and t["scene_version"] == 4
        assert [w["result"] for w in t["waypoints"]] == ["REACHED", "REACHED", "NOT_COLLECTED"]
        assert t["thermal_observations"] == [{"type": "top_ir", "result": "NOT_COLLECTED"}]
        assert t["smoke_observations"] == [{"type": "smoke", "result": "NOT_COLLECTED"}]
        assert t["timeline"][0]["source_timestamp"] == "2026-12-03T08:00:00+00:00"
        html_doc = client.get(f"/api/v1/patrol-reports/{r.json()['id']}/download/html").text
        assert "报告分类：SIMULATED_REPORT" in html_doc and "模拟报告，非真实巡检" in html_doc
        assert "航点结果" in html_doc and DIGEST in html_doc
        for fmt in ("pdf", "xlsx"):
            d = client.get(f"/api/v1/patrol-reports/{r.json()['id']}/download/{fmt}")
            assert d.status_code == 200

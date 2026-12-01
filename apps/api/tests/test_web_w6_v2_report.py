"""W6/U20 V2 SIM 任务报表反例（真实 PostgreSQL）。

- SIM_V21_MISSION 任务可生成 HTML/PDF/XLSX 报表，数据源明确标注 SIM（闭环 ≠ 真实巡检报告）。
- 没有采样不填 0、不生成全正常结果（observation_total=0 + 暂无观测记录）。
- 未终态任务报表标注"不视为任务成功"；FAILED 如实记录。
- 其它任务类型仍拒绝（legacy PATROL 路径不变）。
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import Map, PatrolReport, Robot, Task, User
from app.db.session import SessionLocal
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

SIM_MISSION_TYPE = "SIM_V21_MISSION"
CREATED: list[str] = []


@pytest.fixture(autouse=True)
def cleanup():
    yield
    with SessionLocal.begin() as db:
        if CREATED:
            task_ids = [t for t in CREATED]
            db.execute(delete(PatrolReport).where(PatrolReport.task_id.in_(task_ids)))
            db.execute(delete(Task).where(Task.id.in_(task_ids)))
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


def _sim_task(status: str = "SUCCEEDED") -> Task:
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R001"))
        assert robot is not None
        map_row = db.scalar(select(Map).where(Map.site_id == robot.site_id).limit(1))
        task = Task(
            task_code=f"S{uuid4().hex[:8]}",
            robot_id=robot.id,
            type=SIM_MISSION_TYPE,
            status=status,
            phase="SUCCEEDED" if status == "SUCCEEDED" else "FAILED",
            progress=100 if status == "SUCCEEDED" else 0,
            map_id_snapshot=map_row.id if map_row else None,
            map_version_snapshot="sim-1",
            semantic_revision_snapshot=1,
            parameters_json={
                "mission_id": str(uuid4()),
                "mission_kind": "PATROL",
                "scene_id": str(uuid4()),
                "executor": "SIM_EXECUTOR",
                "v21": {"environment": "SIM", "mission_id": str(uuid4())},
            },
            created_by=db.scalar(select(User.id).where(User.username == "admin")),
        )
        db.add(task)
        db.flush()
        CREATED.append(task.id)
        return task


def test_sim_mission_report_generates_with_sim_source_label(client, auth):
    task = _sim_task("SUCCEEDED")
    r = client.post(f"/api/v1/patrol-reports/tasks/{task.id}", headers=auth)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "READY"
    summary = body["summary_json"]
    assert summary["mission_kind"] == "PATROL" and summary["data_source"] == "SIM"
    assert summary["observation_total"] == 0 and summary["abnormal_total"] == 0
    html = client.get(f"/api/v1/patrol-reports/{body['id']}/download/html", headers=auth)
    assert html.status_code == 200
    text = html.text
    assert "数据源：SIM（SIM 报表闭环，非真实巡检报告）" in text
    assert "任务类型：PATROL" in text
    assert "本次任务暂无传感器观测记录" in text
    pdf = client.get(f"/api/v1/patrol-reports/{body['id']}/download/pdf", headers=auth)
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    xlsx = client.get(f"/api/v1/patrol-reports/{body['id']}/download/xlsx", headers=auth)
    assert xlsx.status_code == 200
    assert "spreadsheetml" in xlsx.headers["content-type"]


def test_failed_sim_mission_is_reported_as_failed(client, auth):
    task = _sim_task("FAILED")
    r = client.post(f"/api/v1/patrol-reports/tasks/{task.id}", headers=auth)
    assert r.status_code == 201, r.text
    assert r.json()["summary_json"]["status"] == "FAILED"
    html = client.get(f"/api/v1/patrol-reports/{r.json()['id']}/download/html", headers=auth).text
    assert "任务状态：FAILED" in html


def test_non_terminal_sim_mission_marks_not_success(client, auth):
    task = _sim_task("EXECUTING")
    r = client.post(f"/api/v1/patrol-reports/tasks/{task.id}", headers=auth)
    assert r.status_code == 201, r.text
    html = client.get(f"/api/v1/patrol-reports/{r.json()['id']}/download/html", headers=auth).text
    assert "任务未终态（EXECUTING）" in html and "不视为任务成功" in html


def test_report_is_idempotent_per_task(client, auth):
    task = _sim_task("SUCCEEDED")
    first = client.post(f"/api/v1/patrol-reports/tasks/{task.id}", headers=auth).json()
    again = client.post(f"/api/v1/patrol-reports/tasks/{task.id}", headers=auth).json()
    assert first["id"] == again["id"] and first["status"] == "READY"


def test_other_task_types_are_still_refused(client, auth):
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R001"))
        map_row = db.scalar(select(Map).where(Map.site_id == robot.site_id).limit(1))
        task = Task(
            task_code=f"V{uuid4().hex[:8]}",
            robot_id=robot.id,
            type="VEHICLE_AGENT_MISSION",
            status="SUCCEEDED",
            phase="SUCCEEDED",
            progress=100,
            map_id_snapshot=map_row.id if map_row else None,
            map_version_snapshot="sim-1",
            semantic_revision_snapshot=1,
            parameters_json={},
            created_by=db.scalar(select(User.id).where(User.username == "admin")),
        )
        db.add(task)
        db.flush()
        task_id = task.id
    r = client.post(f"/api/v1/patrol-reports/tasks/{task_id}", headers=auth)
    assert r.status_code == 404
    with SessionLocal.begin() as db:
        db.execute(delete(Task).where(Task.id == task_id))

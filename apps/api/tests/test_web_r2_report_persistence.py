"""REPAIR-SIMULATION-R1 Phase 7｜R1-REPORT-01 报告资产持久性（PDF 404 归因与修复）。

- 生成报告 → 下载 PDF 200（%PDF- magic、Content-Type、size/hash）
- READY fast path 必须核验文件：文件缺失时重新 POST 生成必须幂等重建文件
- 模拟容器重启/资产目录丢失（删文件、保留 READY 行）→ 下载给出明确可恢复错误
  （REPORT_FILES_MISSING），重新生成后再次下载 200。
"""

from __future__ import annotations

import hashlib
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import Map, PatrolReport, Robot, Task, TaskEvent, User
from app.db.session import SessionLocal
from app.main import app
from app.modules.reports.router import report_root
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

CREATED: list[str] = []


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


def _sim_task() -> str:
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        map_row = db.scalar(select(Map).where(Map.site_id == robot.site_id).limit(1))
        params = {
            "mission_id": str(uuid4()),
            "mission_kind": "PATROL",
            "scene_id": "scene-x",
            "executor": "SIM_EXECUTOR",
            "v21": {"environment": "SIM"},
        }
        task = Task(
            task_code=f"R1PDF{uuid4().hex[:8]}",
            robot_id=robot.id,
            type="SIM_V21_MISSION",
            status="SUCCEEDED",
            phase="SUCCEEDED",
            progress=100,
            map_id_snapshot=map_row.id if map_row else None,
            map_version_snapshot="sim-4",
            semantic_revision_snapshot=1,
            parameters_json=params,
            created_by=db.scalar(select(User.id).where(User.username == "admin")),
        )
        db.add(task)
        db.flush()
        db.add(TaskEvent(task_id=task.id, status="SUCCEEDED", phase="SUCCEEDED", progress=100))
        CREATED.append(task.id)
        return task.id


def _pdf(client: TestClient, report_id: str) -> tuple[int, bytes, str]:
    resp = client.get(f"/api/v1/patrol-reports/{report_id}/download/pdf")
    return resp.status_code, resp.content, resp.headers.get("content-type", "")


def test_generate_download_and_ready_fastpath_verifies_files(client: TestClient) -> None:
    tid = _sim_task()
    r = client.post(f"/api/v1/patrol-reports/tasks/{tid}")
    assert r.status_code == 201, r.text
    report_id = r.json()["id"]
    status, body, ctype = _pdf(client, report_id)
    assert status == 200, body[:200]
    assert body.startswith(b"%PDF-"), "必须返回真实 PDF（magic %PDF-）"
    assert ctype == "application/pdf", ctype
    sha = hashlib.sha256(body).hexdigest()
    assert len(body) > 500
    # 文件存在 → READY fast path 正常返回同一行（不重建）
    again = client.post(f"/api/v1/patrol-reports/tasks/{tid}")
    assert again.status_code == 201 or again.status_code == 200
    assert again.json()["id"] == report_id
    status2, body2, _ = _pdf(client, report_id)
    assert status2 == 200 and hashlib.sha256(body2).hexdigest() == sha


def test_ready_row_with_missing_files_regenerates_on_post(client: TestClient) -> None:
    tid = _sim_task()
    report_id = client.post(f"/api/v1/patrol-reports/tasks/{tid}").json()["id"]
    assert _pdf(client, report_id)[0] == 200
    # 模拟容器重启/资产目录丢失：删除全部报告文件，保留 READY DB 行
    with SessionLocal() as db:
        row = db.get(PatrolReport, report_id)
        names = [row.pdf_object_name, row.html_object_name, row.xlsx_object_name]
    root = report_root()
    removed = 0
    for name in names:
        if name:
            path = root / name
            if path.exists():
                path.unlink()
                removed += 1
    assert removed >= 1, "fixture 必须实际删除报告文件"
    # 下载：READY 但文件缺失 → 明确可恢复错误（不再伪装成普通 404）
    status, body, _ = _pdf(client, report_id)
    assert status == 404
    assert "REPORT_FILES_MISSING" in body.decode("utf-8", errors="replace")
    # 重新 POST 生成：fast path 检测到文件缺失 → 幂等重建同一行
    again = client.post(f"/api/v1/patrol-reports/tasks/{tid}")
    assert again.json()["id"] == report_id
    status, body, ctype = _pdf(client, report_id)
    assert status == 200, body[:200]
    assert body.startswith(b"%PDF-")
    assert ctype == "application/pdf"

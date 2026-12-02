"""R002 DAY06-A6 §A1 — 服务端 1 m 作业姿态权威预检（advisory，只读）。

G02/G06/G07/G09 后端侧：无边界拒绝、实测字段恒 null、发布摘要/版本不变、
零 Command/Outbox 下行（autouse _baseline 断言）。全部输入为 SIM fixture PGM。
"""

from __future__ import annotations

import math
from uuid import uuid4

import pytest
from app.db.models import AuditLog, Robot
from app.db.session import SessionLocal
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_web_r1c_scene_publish_load import (
    SITES,
    _baseline,  # noqa: F401  (autouse：断言场景工作零下行)
    _full_scene,
    _pt,
    _publish,
    _save,
    _scene,
)

PI = math.pi


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as value:
        yield value


@pytest.fixture
def auth(client: TestClient) -> dict[str, str]:
    from app.core.config import get_settings

    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": get_settings().effective_admin_password},
    )
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _rect_slot(code: str = "S-01"):
    """SIM fixture：CCW 矩形车位（世界 x∈[-1,1], y∈[-1,1]）。"""
    return {
        "slot_id": str(uuid4()),
        "code": code,
        "polygon": [
            {"x": -1.0, "y": -1.0},
            {"x": 1.0, "y": -1.0},
            {"x": 1.0, "y": 1.0},
            {"x": -1.0, "y": 1.0},
        ],
        "center_x": 0.0,
        "center_y": 0.0,
        "center_yaw": 0.0,
        "enabled": True,
    }


def _precheck(client, auth, scene, x, y, yaw, slot_id=None):
    return client.post(
        f"/api/v1/scenes/{scene['scene_id']}/operation-precheck",
        json={"x": x, "y": y, "yaw": yaw, **({"slot_id": slot_id} if slot_id else {})},
        headers=auth,
    )


def _scene_with_pgm(client, auth, pgm: bytes, version: str, resolution=0.05):
    r = client.post(
        "/api/v1/sites", json={"code": f"a1_{uuid4().hex[:8]}", "name": "A1预检"}, headers=auth
    )
    SITES.append(r.json()["id"])
    yaml = (
        f"image: sim_r002_gz.pgm\nresolution: {resolution}\norigin: [0.0, 0.0, 0.0]\n"
        "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n"
    )
    r = client.post(
        "/api/v1/scenes/import",
        data={"site_id": SITES[-1], "map_code": "SIM_GZ_R002", "version": version},
        files={
            "yaml_file": ("sim_r002_gz.yaml", yaml.encode(), "text/yaml"),
            "image_file": ("sim_r002_gz.pgm", pgm, "application/octet-stream"),
        },
        headers=auth,
    )
    assert r.status_code == 201, r.text
    return r.json()


def _pgm(width: int, height: int, fn) -> bytes:
    data = bytearray()
    for row in range(height):
        for col in range(width):
            data.append(fn(col, row))
    return b"P5\n%d %d\n255\n" % (width, height) + bytes(data)


# ---------------------------------------------------------------- happy path / G06
def test_precheck_happy_path_gaps_envelope_and_measured_null(client, auth):
    """建议姿态（右外缘距边界 1.0 m）：planned=1.0，measured/minimum 恒 null，零写入。"""
    s = _scene(client, auth)
    slot = _rect_slot()
    s = _save(
        client,
        auth,
        s,
        [_pt("FIRE", "FIRE_OPERATION", x=0, y=-2.75, yaw=PI, slot_id=slot["slot_id"])],
        [],
        [slot],
    ).json()
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        state_before = (robot.online_state, robot.boot_id)
        audit_before = db.scalar(select(func.count()).select_from(AuditLog)) or 0
    r = _precheck(client, auth, s, 0.0, -2.75, PI, slot["slot_id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["advisory"] is True
    assert body["scene_status"] == "DRAFT"
    assert body["map_identity"]["map_code"] == "SIM_GZ_R002"
    g = body["gaps"]
    assert g["nominal_gap_m"] == pytest.approx(1.0)
    assert g["planned_gap_to_slot_boundary_m"] == pytest.approx(1.0, abs=1e-6)
    assert g["measured_gap_m"] is None and g["minimum_verified_gap_m"] is None  # G06
    assert g["lateral_envelope_extra_m"] == pytest.approx(
        1.5 * math.sin(0.2) + 0.75 * math.cos(0.2) - 0.75, abs=1e-9
    )
    assert g["remaining_nominal_m"] == pytest.approx(0.017, abs=1e-3)
    assert body["verification"]["safe_to_deploy"] is False
    assert body["envelope"]["door_band_candidate"] is True
    assert (
        len(body["envelope"]["body_corners"]) == 4
        and len(body["envelope"]["door_band_corners"]) == 4
    )
    codes = [c["code"] for c in body["checks"]]
    assert "OPERATION_FIELD_VERIFICATION_PENDING" in codes
    assert not any(
        c["code"] in {"OPERATION_ENVELOPE_OCCUPIED_CELLS", "OPERATION_ENVELOPE_UNKNOWN_CELLS"}
        for c in body["checks"]
    )
    # G09：advisory 只读——revision / audit / 车辆状态均不变
    after = client.get(f"/api/v1/scenes/{s['scene_id']}", headers=auth).json()
    assert after["revision"] == s["revision"]
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        assert (robot.online_state, robot.boot_id) == state_before
        assert (db.scalar(select(func.count()).select_from(AuditLog)) or 0) == audit_before


def test_precheck_slot_not_in_version_is_refused(client, auth):
    s = _scene(client, auth)
    r = _precheck(client, auth, s, 0.0, 0.0, 0.0, str(uuid4()))
    assert r.status_code == 422 and r.json()["error"]["code"] == "OPERATION_SLOT_NOT_FOUND"


# ---------------------------------------------------------------- G02 / G04 栅格拒绝
def test_precheck_grid_unknown_and_occupied_never_fake_pass(client, auth):
    """分区 PGM：free(0-39) / unknown(40-79) / free(80-99) / occupied(100-119) 列。"""
    pgm = _pgm(
        120,
        120,
        lambda col, row: 127 if 40 <= col < 80 else (0 if col >= 100 else 254),
    )
    s = _scene_with_pgm(client, auth, pgm, "a1-grid")  # 6 m × 6 m
    # 纯未知区（车体 x∈[1.25,4.25]→列25-85，跨 unknown）
    r = _precheck(client, auth, s, 2.75, 1.5, 0.0)
    assert r.status_code == 200, r.text
    codes = {c["code"]: c["level"] for c in r.json()["checks"]}
    assert codes.get("OPERATION_ENVELOPE_UNKNOWN_CELLS") == "error"
    assert "OPERATION_ENVELOPE_OCCUPIED_CELLS" not in codes
    assert codes.get("OPERATION_NO_BOUNDARY") == "warning"  # 未关联车位（G02）
    # 跨占用区（车体 x∈[2.9,5.9]→列58-118，含 occupied 列100+，且不越界）
    r = _precheck(client, auth, s, 4.4, 1.5, 0.0)
    assert {c["code"]: c["level"] for c in r.json()["checks"]}.get(
        "OPERATION_ENVELOPE_OCCUPIED_CELLS"
    ) == "error"
    # 地图外（车体 x∈[-0.75,2.25] 超出左界）
    r = _precheck(client, auth, s, 0.75, 1.5, 0.0)
    assert {c["code"]: c["level"] for c in r.json()["checks"]}.get(
        "OPERATION_ENVELOPE_OUTSIDE_NAV_MAP"
    ) == "error"


def test_precheck_boundary_ambiguous_when_slot_on_left(client, auth):
    pgm = _pgm(120, 120, lambda col, row: 254)
    s = _scene_with_pgm(client, auth, pgm, "a1-left")
    slot = {
        "slot_id": str(uuid4()),
        "code": "S-01",
        "polygon": [
            {"x": 0.5, "y": 2.0},
            {"x": 2.5, "y": 2.0},
            {"x": 2.5, "y": 4.0},
            {"x": 0.5, "y": 4.0},
        ],
        "center_x": 1.5,
        "center_y": 3.0,
        "center_yaw": 0.0,
        "enabled": True,
    }
    s = _save(client, auth, s, [], [], [slot]).json()
    # 车位在车辆上方（yaw=0 时右侧= −y）：边界在左侧 → 计划距离不可计算（G02）
    r = _precheck(client, auth, s, 1.5, 1.5, 0.0, slot["slot_id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["gaps"]["planned_gap_to_slot_boundary_m"] is None
    assert any(c["code"] == "OPERATION_BOUNDARY_EDGE_AMBIGUOUS" for c in body["checks"])


def test_precheck_envelope_blocks_corridor(client, auth):
    s = _scene(client, auth)
    slot = _rect_slot()
    corridor = {
        "corridor_id": str(uuid4()),
        "code": "LANE-1",
        "kind": "RIGHT_LANE",
        "centerline": [{"x": -1.5, "y": -2.0}, {"x": 4.0, "y": -2.0}],
        "width_m": 1.2,
    }
    s = _save(
        client,
        auth,
        s,
        [_pt("FIRE", "FIRE_OPERATION", x=0, y=-2.75, yaw=PI, slot_id=slot["slot_id"])],
        [],
        [slot],
        [corridor],
    ).json()
    r = _precheck(client, auth, s, 0.0, -2.75, PI, slot["slot_id"])
    assert r.status_code == 200, r.text
    codes = {c["code"]: c["level"] for c in r.json()["checks"]}
    assert codes.get("OPERATION_ENVELOPE_BLOCKS_CORRIDOR") == "error"


# ---------------------------------------------------------------- G07：发布摘要/历史不变
def test_precheck_on_published_scene_changes_nothing(client, auth):
    saved, _ = _full_scene(client, auth)
    pub = _publish(client, auth, saved).json()
    digest = pub["scene_digest"]
    # 运行页对已发布场景读取同一权威预检
    r = _precheck(client, auth, pub, 0.0, 0.0, 0.0)
    assert r.status_code == 200, r.text
    assert r.json()["scene_status"] == "PUBLISHED"
    again = client.get(f"/api/v1/scenes/{pub['scene_id']}", headers=auth).json()
    assert again["revision"] == pub["revision"]
    assert again["scene_digest"] == digest
    assert again["status"] == "PUBLISHED"

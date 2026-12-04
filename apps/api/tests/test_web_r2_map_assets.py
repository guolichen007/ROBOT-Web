"""WEB-HARDWARE-READY-02 Phase 4｜G2-A 地图资产库（MAP-01..11 增量验收）。

复用 test_web_r1c_scene_publish_load 的完整场景 fixture。
新增验收：服务端分页、搜索/状态筛选、checksum 分列与资产摘要、版本比较（含跨地图拒绝）。
已有且被既有测试覆盖的项（复制 DRAFT、expected_revision/409、归档规则、无物理删除、
RBAC map.*、审计）不重复测试。
"""

from __future__ import annotations

import pytest
from app.core.config import get_settings
from fastapi.testclient import TestClient
from test_web_r1c_scene_publish_load import (  # noqa: F401  (autouse cleanup fixture re-used)
    _full_scene,
    _publish,
)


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


def test_list_pagination_search_and_status_filter(client, auth):
    d1, _ = _full_scene(client, auth)
    d2, _ = _full_scene(client, auth)
    pub = _publish(client, auth, d1).json()

    listed = client.get(
        "/api/v1/scenes", headers=auth, params={"page": 1, "page_size": 1}
    ).json()
    assert listed["total"] >= 2
    assert listed["page_size"] == 1 and len(listed["items"]) == 1
    page2 = client.get(
        "/api/v1/scenes", headers=auth, params={"page": 2, "page_size": 1}
    ).json()
    assert page2["items"][0]["scene_id"] != listed["items"][0]["scene_id"]

    # 搜索：map_code 模糊匹配命中；不存在的关键词为空
    found = client.get(
        "/api/v1/scenes", headers=auth, params={"q": "SIM_GZ"}
    ).json()
    assert found["total"] >= 2
    assert all("SIM_GZ" in x["map_code"] for x in found["items"])
    none = client.get(
        "/api/v1/scenes", headers=auth, params={"q": "no-such-scene-zzz"}
    ).json()
    assert none["total"] == 0 and none["items"] == []

    # 状态筛选：PUBLISHED 命中发布版、不命中未发布版
    published = client.get(
        "/api/v1/scenes", headers=auth, params={"status": "PUBLISHED"}
    ).json()
    assert any(x["scene_id"] == pub["scene_id"] for x in published["items"])
    assert all(x["status"] == "PUBLISHED" for x in published["items"])
    assert all(x["scene_id"] != d2["scene_id"] for x in published["items"])


def test_list_checksum_columns_and_asset_summary(client, auth):
    draft, _ = _full_scene(client, auth)
    listed = client.get("/api/v1/scenes", headers=auth).json()
    row = next(x for x in listed["items"] if x["scene_id"] == draft["scene_id"])
    # hash 分列：三个校验和各自独立、真实
    assert row["nav_map_checksum"] == draft["nav_map"]["map_checksum"]
    assert row["nav_image_sha256"] == draft["nav_map"]["image_sha256"]
    assert row["nav_yaml_sha256"] == draft["nav_map"]["yaml_sha256"]
    # asset summary：栅格/YAML 资产存在性
    assert row["has_nav_image"] is True
    assert row["has_nav_yaml"] is True
    assert row["display_layers"] == 0


def test_compare_versions_reports_diff(client, auth):
    draft, _ = _full_scene(client, auth)
    pub = _publish(client, auth, draft).json()
    # 从发布版复制一个新草稿（复制保留全部 UID），比较 发布版 vs 新草稿
    copy = client.post(
        f"/api/v1/scenes/{pub['scene_id']}/drafts", json={"version": "sim-cmp-1"}, headers=auth
    )
    assert copy.status_code == 201, copy.text
    new_draft = copy.json()
    result = client.get(
        f"/api/v1/scenes/{pub['scene_id']}/compare",
        headers=auth,
        params={"other": new_draft["scene_id"]},
    )
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["base"]["scene_id"] == pub["scene_id"]
    assert body["other"]["scene_id"] == new_draft["scene_id"]
    assert body["diff"]["identity"]["status"] == {
        "base": "PUBLISHED",
        "other": "DRAFT",
        "changed": True,
    }
    assert body["diff"]["identity"]["version"] == {
        "base": pub["version"],
        "other": "sim-cmp-1",
        "changed": True,
    }
    # 同一地图：几何/校验和一致
    geometry = body["diff"]["geometry"]
    assert geometry["nav_map_checksum"]["changed"] is False
    assert geometry["width_px"]["changed"] is False
    # 子实体计数一致（复制保留全部 UID）
    for name in ("scene_points", "scene_routes", "scene_parking_slots", "scene_corridors"):
        child = body["diff"]["children"][name]
        assert child["added"] == [] and child["removed"] == []


def test_compare_missing_target_and_cross_map_rejected(client, auth):
    draft, _ = _full_scene(client, auth)
    missing = client.get(f"/api/v1/scenes/{draft['scene_id']}/compare", headers=auth)
    assert missing.status_code == 422
    other_draft, _ = _full_scene(client, auth)  # 另一个地图（不同 map）
    cross = client.get(
        f"/api/v1/scenes/{draft['scene_id']}/compare",
        headers=auth,
        params={"other": other_draft["scene_id"]},
    )
    assert cross.status_code == 409
    assert cross.json()["error"]["code"] == "SCENE_SITE_MISMATCH"

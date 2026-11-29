"""WEB-R3 R3-1 scene version lifecycle and grid checks (real PostgreSQL; zero downlink)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from app.core.config import get_settings
from fastapi.testclient import TestClient
from test_web_r1c_scene_publish_load import (  # noqa: F401  (autouse cleanup fixture re-used)
    _baseline,
    _full_scene,
    _publish,
    _save,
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


def test_published_scene_is_changed_only_through_a_new_draft(client, auth):
    draft, parts = _full_scene(client, auth)
    pub = _publish(client, auth, draft).json()
    sid = pub["scene_id"]
    # in-place edit of the published version is refused
    r = _save(
        client, auth, pub, pub["points"], pub["routes"], pub["parking_slots"], pub["corridors"]
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "SCENE_NOT_DRAFT"
    copy = client.post(f"/api/v1/scenes/{sid}/drafts", json={"version": "sim-2"}, headers=auth)
    assert copy.status_code == 201, copy.text
    new = copy.json()
    assert new["status"] == "DRAFT" and new["revision"] == 1 and new["scene_id"] != sid
    # same uids, same arrivals, same nav identity, no digest yet
    assert {p["point_id"] for p in new["points"]} == {p["point_id"] for p in pub["points"]}
    assert new["routes"][0]["points"] == pub["routes"][0]["points"]
    assert new["nav_map"]["map_checksum"] == pub["nav_map"]["map_checksum"]
    assert new["scene_digest"] is None
    assert [s["code"] for s in new["parking_slots"]] == [s["code"] for s in pub["parking_slots"]], (
        new["parking_slots"]
    )
    # editing the copy leaves the published version untouched
    pts = [{**p, "x": p["x"] + 1.0} if p["code"] == "P1" else p for p in new["points"]]
    edited = _save(client, auth, new, pts, new["routes"], new["parking_slots"], new["corridors"])
    assert edited.status_code == 200, edited.text
    again = client.get(f"/api/v1/scenes/{sid}", headers=auth).json()
    assert (
        next(p for p in again["points"] if p["code"] == "P1")["x"]
        == next(p for p in pub["points"] if p["code"] == "P1")["x"]
    )
    dup = client.post(f"/api/v1/scenes/{sid}/drafts", json={"version": "sim-2"}, headers=auth)
    assert dup.status_code == 409


def test_archive_rules(client, auth):
    draft, _ = _full_scene(client, auth)
    r = client.post(f"/api/v1/scenes/{draft['scene_id']}/archive", headers=auth)
    assert r.status_code == 409 and r.json()["error"]["code"] == "SCENE_NOT_PUBLISHED"
    pub = _publish(client, auth, draft).json()
    r = client.post(f"/api/v1/scenes/{pub['scene_id']}/archive", headers=auth)
    assert r.status_code == 200 and r.json()["status"] == "ARCHIVED"
    # an archived version can still seed a new draft
    r = client.post(
        f"/api/v1/scenes/{pub['scene_id']}/drafts", json={"version": "from-archive"}, headers=auth
    )
    assert r.status_code == 201


def test_point_grid_checks_classify_free_occupied_unknown_outside(client, auth):
    # the R1C test grid is 300x120 all-free (254) with origin (-10,-5), 0.05 m/px
    draft, _ = _full_scene(client, auth)
    pts = [
        {
            "point_id": str(uuid4()),
            "code": "IN",
            "kind": "INSPECTION",
            "x": -9.5,
            "y": -4.5,
            "yaw": 0,
        },
        {
            "point_id": str(uuid4()),
            "code": "OUT",
            "kind": "WAITING",
            "x": 50.0,
            "y": 50.0,
            "yaw": 0,
        },
    ]
    r = _save(
        client,
        auth,
        draft,
        [*draft["points"], *pts],
        draft["routes"],
        draft["parking_slots"],
        draft["corridors"],
    )
    assert r.status_code == 200, r.text
    checks = client.get(f"/api/v1/scenes/{draft['scene_id']}/point-checks", headers=auth).json()
    cells = {p["code"]: p["cell"] for p in checks["points"]}
    assert cells["IN"] == "free" and cells["OUT"] == "outside"
    assert checks["rule"] == "GRID_CELL_UNDER_POINT_CENTER" and "不代表整车" in checks["note"]

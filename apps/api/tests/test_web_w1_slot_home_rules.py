"""W1 §5.2 counterexamples (real PostgreSQL; zero downlink).

Slot polygon validity at save time (shared geometry rule with the publish digest path),
slot rename with a stable slot_id and intact point references (K02), and publish-time
HOME uniqueness (0 -> MISSING, >1 -> AMBIGUOUS; drafts may hold 0/many for repair).
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import AuditLog, Command, Map, MapVersion, OutboxEvent, Site, User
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


def downlink_counts() -> tuple[int, int]:
    with SessionLocal() as db:
        return (
            db.scalar(select(func.count()).select_from(Command)) or 0,
            db.scalar(select(func.count()).select_from(OutboxEvent)) or 0,
        )


@pytest.fixture(autouse=True)
def zero_downlink_and_cleanup():
    before = downlink_counts()
    yield
    assert downlink_counts() == before, "scene editing must never create Command/Outbox rows"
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
        "/api/v1/sites", json={"code": f"sv_{uuid4().hex[:8]}", "name": "W1车位规则"}, headers=auth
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


def _pt(code, kind="INSPECTION", x=0.0, y=0.0, yaw=0.0, **extra):
    return {
        "point_id": str(uuid4()),
        "code": code,
        "kind": kind,
        "x": x,
        "y": y,
        "yaw": yaw,
        **extra,
    }


def _rect_slot(code, cx=2.0, cy=2.0, side=1.0):
    return {
        "slot_id": str(uuid4()),
        "code": code,
        "polygon": [
            {"x": cx - side, "y": cy - side},
            {"x": cx + side, "y": cy - side},
            {"x": cx + side, "y": cy + side},
            {"x": cx - side, "y": cy + side},
        ],
        "center_x": cx,
        "center_y": cy,
        "center_yaw": 0.0,
        "enabled": True,
    }


def _save(client, auth, scene, points, routes, slots=(), rev=None):
    return client.put(
        f"/api/v1/scenes/{scene['scene_id']}",
        json={
            "expected_revision": rev or scene["revision"],
            "points": points,
            "routes": routes,
            "parking_slots": list(slots),
            "corridors": [],
        },
        headers=auth,
    )


def _checksum(client, auth, scene) -> dict:
    r = client.put(
        f"/api/v1/scenes/{scene['scene_id']}/nav-map-checksum",
        json={"expected_revision": scene["revision"], "map_checksum": CHECKSUM},
        headers=auth,
    )
    assert r.status_code == 200, r.text
    return r.json()


def _publish(client, auth, scene):
    return client.post(
        f"/api/v1/scenes/{scene['scene_id']}/publish",
        json={"expected_revision": scene["revision"]},
        headers=auth,
    )


# ---------------------------------------------------------------- slot polygon validity (save)


@pytest.mark.parametrize(
    ("polygon", "code"),
    [
        (  # bowtie
            [{"x": 0, "y": 0}, {"x": 4, "y": 4}, {"x": 0, "y": 4}, {"x": 4, "y": 0}],
            "POLYGON_SELF_INTERSECTION",
        ),
        (  # duplicate vertex (last == first vertex repeated)
            [{"x": 0, "y": 0}, {"x": 2, "y": 0}, {"x": 2, "y": 2}, {"x": 2, "y": 0}],
            "POLYGON_DUPLICATE_VERTEX",
        ),
        (  # collinear ring -> zero area
            [{"x": 0, "y": 0}, {"x": 2, "y": 0}, {"x": 4, "y": 0}],
            "POLYGON_ZERO_AREA",
        ),
        (  # too few vertices (Pydantic request-layer bound, before the shared geometry rule)
            [{"x": 0, "y": 0}, {"x": 2, "y": 0}],
            "INVALID_REQUEST",
        ),
    ],
)
def test_save_rejects_invalid_slot_polygons(client, auth, polygon, code) -> None:
    scene = _scene(client, auth)
    home = _pt("HOME", "RETURN_HOME")
    slot = _rect_slot("S-01")
    slot["polygon"] = polygon
    r = _save(client, auth, scene, [home], [], [slot])
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == code
    reloaded = client.get(f"/api/v1/scenes/{scene['scene_id']}", headers=auth).json()
    assert len(reloaded.get("parking_slots") or []) == 0, reloaded


# ---------------------------------------------------------------- slot rename (K02)


def test_slot_rename_keeps_slot_id_and_point_references(client, auth) -> None:
    scene = _scene(client, auth)
    home = _pt("HOME", "RETURN_HOME")
    slot = _rect_slot("S-01")
    p2 = _pt("P2", x=2.0, y=2.0, slot_id=slot["slot_id"])
    r = _save(client, auth, scene, [home, p2], [], [slot])
    assert r.status_code == 200, r.text
    renamed = {**slot, "code": "S-02"}
    r = _save(client, auth, r.json(), [home, p2], [], [renamed])
    assert r.status_code == 200, r.text
    reloaded = client.get(f"/api/v1/scenes/{scene['scene_id']}", headers=auth).json()
    assert [x["code"] for x in reloaded["parking_slots"]] == ["S-02"]
    assert reloaded["parking_slots"][0]["slot_id"] == slot["slot_id"]
    got = {p["code"]: p["slot_id"] for p in reloaded["points"] if p["code"] == "P2"}
    assert got["P2"] == slot["slot_id"], "rename must not orphan the point reference"


# ---------------------------------------------------------------- HOME uniqueness (publish)


def test_draft_may_hold_multiple_home_points_for_repair(client, auth) -> None:
    scene = _scene(client, auth)
    h1 = _pt("HOME", "RETURN_HOME")
    h2 = _pt("HOME-2", "RETURN_HOME", x=1.0)
    r = _save(client, auth, scene, [h1, h2], [])
    assert r.status_code == 200, r.text
    assert len(r.json()["points"]) == 2


def test_publish_rejects_two_home_points_ambiguous(client, auth) -> None:
    scene = _scene(client, auth)
    scene = _checksum(client, auth, scene)
    h1 = _pt("HOME", "RETURN_HOME")
    h2 = _pt("HOME-2", "RETURN_HOME", x=1.0)
    saved = _save(client, auth, scene, [h1, h2], []).json()
    r = _publish(client, auth, saved)
    assert r.status_code == 422, r.text
    assert "RETURN_HOME_POINT_AMBIGUOUS" in r.json()["error"]["message"]
    status = client.get(f"/api/v1/scenes/{scene['scene_id']}", headers=auth).json()["status"]
    assert status == "DRAFT"


def test_publish_rejects_zero_home_points_missing(client, auth) -> None:
    scene = _scene(client, auth)
    scene = _checksum(client, auth, scene)
    saved = _save(client, auth, scene, [_pt("ONLY")], []).json()
    r = _publish(client, auth, saved)
    assert r.status_code == 422 and "RETURN_HOME_POINT_MISSING" in r.json()["error"]["message"]


def test_publish_accepts_exactly_one_home(client, auth) -> None:
    scene = _scene(client, auth)
    scene = _checksum(client, auth, scene)
    saved = _save(client, auth, scene, [_pt("HOME", "RETURN_HOME")], []).json()
    r = _publish(client, auth, saved)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "PUBLISHED"

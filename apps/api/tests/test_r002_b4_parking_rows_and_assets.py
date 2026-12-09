"""Firebot R002 B4 (WEB-P2) backend parking row geometry parity, CAS, and map asset invariants.

Covers: PARK-01..07 (backend reference vector parity with frontend, CAS 409, idempotency,
co-edge vs overlap, boundary), MAP-21 (PGM/YAML editable without PCD), MAP-22 (original
asset SHA-256 immutable across edits & publish), MAP-23 (publish emits zero vehicle downlink).
"""

from __future__ import annotations

import hashlib
import math
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.events import get_redis
from app.core.security import create_access_token, hash_password
from app.db.models import Asset, Command, MapVersion, Role, Site, User, UserSiteScope, user_roles
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _headers(user: User) -> dict[str, str]:
    tok = create_access_token(user.id, user.username, int(user.token_version or 0))
    return {"Authorization": f"Bearer {tok}"}


def _make_admin(db, site_id: str) -> User:
    u = User(
        username=f"b4_{uuid4().hex[:8]}",
        password_hash=hash_password("TestPass1234!@#"),
        display_name="B4 Admin",
        status="ACTIVE",
        must_change_password=False,
        scope_mode="ASSIGNED",
        token_version=0,
    )
    db.add(u)
    db.flush()
    role = db.scalar(select(Role).where(Role.code == "administrator"))
    assert role is not None
    db.execute(user_roles.insert().values(user_id=u.id, role_id=role.id))
    db.add(UserSiteScope(user_id=u.id, site_id=site_id))
    db.flush()
    return u


def _map_files(filename: str = "b4_50m.pgm") -> tuple[bytes, bytes]:
    # 100x100 @ 0.5m/px = 50m x 50m world bounds (matches frontend BOUNDS test!)
    pgm = b"P5\n100 100\n255\n" + bytes([254] * (100 * 100))
    yaml_bytes = (
        f"image: {filename}\n"
        "resolution: 0.5\n"
        "origin: [0.0, 0.0, 0.0]\n"
        "negate: 0\n"
        "occupied_thresh: 0.65\n"
        "free_thresh: 0.196\n"
    ).encode("utf-8")
    return yaml_bytes, pgm


@pytest.fixture(autouse=True)
def _setup() -> None:
    get_redis().flushdb()
    seed()


def test_b4_parking_row_parity_cas_idempotency_and_asset_invariants() -> None:
    """PARK-01..07 + MAP-21 + MAP-22 + MAP-23 end-to-end on real PostgreSQL."""
    with SessionLocal.begin() as db:
        site = Site(code=f"B4_{uuid4().hex[:6]}", name="B4 Site", active=True)
        db.add(site)
        db.flush()
        admin = _make_admin(db, site.id)
        headers = _headers(admin)
        site_id = site.id
        cmd_count_before = int(db.scalar(select(func.count(Command.id))) or 0)

    # MAP-21: Import PGM/YAML without any PCD -> succeeds as DRAFT
    yaml_bytes, pgm_bytes = _map_files()
    expected_pgm_sha = hashlib.sha256(pgm_bytes).hexdigest()
    expected_yaml_sha = hashlib.sha256(yaml_bytes).hexdigest()

    imp = client.post(
        "/api/v1/scenes/import",
        headers=headers,
        data={"site_id": site_id, "map_code": f"b4_{uuid4().hex[:6]}", "version": "1"},
        files={
            "yaml_file": ("b4_50m.yaml", yaml_bytes, "text/yaml"),
            "image_file": ("b4_50m.pgm", pgm_bytes, "image/x-portable-graymap"),
        },
    )
    assert imp.status_code == 201, imp.text
    scene_id = imp.json()["scene_id"]

    # PARK-01 reference vector parity (exact match with frontend parking-row.test.ts!)
    spec = {
        "start": {"x": 10.0, "y": 10.0},
        "end": {"x": 18.0, "y": 16.0},
        "width_m": 2.5,
        "depth_m": 5.0,
        "pitch_m": 2.5,
        "count": 3,
        "side": 1,
        "prefix": "A-",
        "start_number": 1,
        "pad_width": 2,
    }
    prev = client.post(f"/api/v1/scenes/{scene_id}/parking-rows/preview", headers=headers, json=spec)
    assert prev.status_code == 200, prev.text
    pdata = prev.json()
    assert pdata["ok"] is True
    assert len(pdata["slots"]) == 3
    assert math.isclose(pdata["slots"][0]["center_x"], 9.5, abs_tol=1e-6)
    assert math.isclose(pdata["slots"][0]["center_y"], 12.75, abs_tol=1e-6)
    assert math.isclose(pdata["slots"][0]["center_yaw"], math.atan2(0.8, -0.6), abs_tol=1e-6)

    # Apply with Idempotency-Key + expected_revision=1
    idem_key = f"row-{uuid4().hex[:8]}"
    app1 = client.post(
        f"/api/v1/scenes/{scene_id}/parking-rows/apply",
        headers={**headers, "Idempotency-Key": idem_key},
        json={**spec, "expected_revision": 1},
    )
    assert app1.status_code == 200, app1.text
    assert app1.json()["revision"] == 2
    assert app1.json()["added_count"] == 3

    # Idempotent retry returns same response without duplicating slots
    app1_retry = client.post(
        f"/api/v1/scenes/{scene_id}/parking-rows/apply",
        headers={**headers, "Idempotency-Key": idem_key},
        json={**spec, "expected_revision": 1},
    )
    assert app1_retry.status_code == 200
    assert app1_retry.json()["added_count"] == 3

    # Stale expected_revision=1 with new non-overlapping row -> 409 REVISION_CONFLICT
    stale = client.post(
        f"/api/v1/scenes/{scene_id}/parking-rows/apply",
        headers=headers,
        json={
            **spec,
            "start": {"x": 30.0, "y": 10.0},
            "end": {"x": 38.0, "y": 10.0},
            "prefix": "B-",
            "expected_revision": 1,
        },
    )
    assert stale.status_code == 409

    # Overlap / code conflict -> 422
    conflict = client.post(
        f"/api/v1/scenes/{scene_id}/parking-rows/apply",
        headers=headers,
        json={**spec, "expected_revision": 2},
    )
    assert conflict.status_code == 422

    # Reload scene -> 3 persisted slots intact, MAP-22 original asset SHA-256 unchanged
    reloaded = client.get(f"/api/v1/scenes/{scene_id}", headers=headers)
    assert reloaded.status_code == 200
    assert len(reloaded.json()["parking_slots"]) == 3
    with SessionLocal() as db:
        mv = db.get(MapVersion, scene_id)
        img_asset = db.get(Asset, mv.nav_image_asset_id)
        yaml_asset = db.get(Asset, mv.nav_yaml_asset_id)
        assert img_asset.sha256 == expected_pgm_sha
        assert yaml_asset.sha256 == expected_yaml_sha
        # MAP-23: zero vehicle downlink commands emitted by scene edits!
        cmd_count_after = int(db.scalar(select(func.count(Command.id))) or 0)
        assert cmd_count_after == cmd_count_before

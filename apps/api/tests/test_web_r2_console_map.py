"""WEB-R2 console map (real PostgreSQL; zero downlink).

Verified display layers (OPERATIONAL trinary palette / RAW grey) bound to one scene version, the
per-vehicle console binding, and the pose / map-identity view the console draws from. Synthetic
40x30 grids only — the real corp map is never committed (it is imported at deployment time with
scripts/r2_import_corp_scene.py); an optional real-asset check runs when FIREBOT_R2_RESOURCE_DIR
points at the unpacked Firebot_MAP_SIM_R2_implementation resource.
"""

from __future__ import annotations

import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import (
    Asset,
    Command,
    Map,
    MapVersion,
    OutboxEvent,
    Robot,
    RobotConsoleScene,
    SceneDisplayLayer,
    User,
)
from app.db.session import SessionLocal
from app.main import app
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError

W, H = 40, 30
YAML = (
    "image: r2_grid.pgm\nresolution: 0.05\norigin: [-6.3019, -9.95464, 0.0]\n"
    "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n"
)
CHECKSUM = "r2-grid-checksum-1"
FREE_C, OCC_C, UNK_C = (248, 250, 252), (45, 61, 78), (207, 216, 226)


def _grid() -> bytes:
    """rows 0-9 free (254), rows 10-19 unknown (205), rows 20-29 occupied (0); one odd pixel."""
    values = bytearray()
    for row in range(H):
        values += bytes([254 if row < 10 else 205 if row < 20 else 0]) * W
    values[5] = 0  # a single occupied cell inside the free band
    return bytes(values)


GRID = _grid()
PGM = f"P5\n{W} {H}\n255\n".encode() + GRID


def _cls(v: int) -> tuple[int, int, int]:
    p = (255 - v) / 255
    return OCC_C if p > 0.65 else FREE_C if p < 0.196 else UNK_C


def _png(mode: str, pixels: list) -> bytes:
    im = Image.new(mode, (W, H))
    im.putdata(pixels)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


OPERATIONAL = _png("RGB", [_cls(v) for v in GRID])
RAW = _png("L", list(GRID))
MAPS: list[str] = []


def _downlink() -> tuple[int, int]:
    with SessionLocal() as db:
        return (
            db.scalar(select(func.count()).select_from(Command)) or 0,
            db.scalar(select(func.count()).select_from(OutboxEvent)) or 0,
        )


@pytest.fixture(autouse=True)
def _baseline():
    get_redis().flushdb()
    with SessionLocal.begin() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        admin.password_hash = hash_password(get_settings().effective_admin_password)
        admin.must_change_password = False
        admin.status = "ACTIVE"
        robots = {r.vehicle_id: (r.online_state, r.boot_id) for r in db.scalars(select(Robot))}
    before = _downlink()
    yield
    assert _downlink() == before, "console map work must never create Command/Outbox rows"
    with SessionLocal.begin() as db:
        db.execute(delete(RobotConsoleScene))
        for robot in db.scalars(select(Robot)):
            robot.online_state, robot.boot_id = robots.get(robot.vehicle_id, ("OFFLINE", None))
        if MAPS:
            db.execute(delete(MapVersion).where(MapVersion.map_id.in_(MAPS)))
            db.execute(delete(Map).where(Map.id.in_(MAPS)))
    MAPS.clear()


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
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _site_of(vehicle: str) -> str:
    with SessionLocal() as db:
        return db.scalar(select(Robot.site_id).where(Robot.vehicle_id == vehicle))


def _scene(client, auth, *, checksum: str | None = CHECKSUM, pgm: bytes = PGM) -> dict:
    code = f"R2T_{uuid4().hex[:8]}"
    r = client.post(
        "/api/v1/scenes/import",
        data={"site_id": _site_of("R002"), "map_code": code, "version": "r2-1"},
        files={
            "yaml_file": ("r2_grid.yaml", YAML.encode(), "text/yaml"),
            "image_file": ("r2_grid.pgm", pgm, "application/octet-stream"),
        },
        headers=auth,
    )
    assert r.status_code == 201, r.text
    MAPS.append(r.json()["map_id"])
    s = r.json()
    if checksum:
        s = client.put(
            f"/api/v1/scenes/{s['scene_id']}/nav-map-checksum",
            json={"expected_revision": s["revision"], "map_checksum": checksum},
            headers=auth,
        ).json()
    return s


def _layer(client, auth, scene_id: str, kind: str, data: bytes):
    return client.put(
        f"/api/v1/scenes/{scene_id}/display-layers/{kind}",
        files={"image_file": (f"{kind.lower()}.png", data, "image/png")},
        data={"source_note": "test grid"},
        headers=auth,
    )


# ------------------------------------------------------------------ display layers
def test_operational_and_raw_layers_are_verified_pixel_for_pixel(client, auth):
    s = _scene(client, auth)
    r = _layer(client, auth, s["scene_id"], "OPERATIONAL", OPERATIONAL)
    assert r.status_code == 201, r.text
    layer = r.json()
    assert layer["palette"] == {
        "free": list(FREE_C),
        "occupied": list(OCC_C),
        "unknown": list(UNK_C),
    }
    # unknown, occupied and free stay three distinct, counted classes (unknown is never free)
    assert layer["class_counts"] == {"free": 399, "occupied": 401, "unknown": 400}
    assert layer["nav_image_sha256"] == s["nav_map"]["image_sha256"]
    assert _layer(client, auth, s["scene_id"], "RAW", RAW).status_code == 201
    scene = client.get(f"/api/v1/scenes/{s['scene_id']}", headers=auth).json()
    assert [x["kind"] for x in scene["display_layers"]] == ["OPERATIONAL", "RAW"]
    # content-addressed fetch: exact bytes, ETag = sha256, cacheable only with the sha pinned
    got = client.get(layer["url"], headers=auth)
    assert got.status_code == 200 and got.content == OPERATIONAL
    assert got.headers["etag"] == f'"{layer["sha256"]}"'
    assert "immutable" in got.headers["cache-control"]
    other = layer["url"].split("?")[0] + "?sha256=" + "0" * 64
    assert client.get(other, headers=auth).json()["error"]["code"] == "DISPLAY_LAYER_CHANGED"
    assert (
        "no-store" in client.get(layer["url"].split("?")[0], headers=auth).headers["cache-control"]
    )


def _mutated(pixels: list, index: int, value) -> list:
    out = list(pixels)
    out[index] = value
    return out


OPS_PIXELS = [_cls(v) for v in GRID]


@pytest.mark.parametrize(
    ("kind", "data", "code"),
    [
        ("OPERATIONAL", _mutated(OPS_PIXELS, 650, FREE_C), "DISPLAY_LAYER_PIXELS_MISMATCH"),
        (
            "OPERATIONAL",
            _mutated(OPS_PIXELS, 400, (200, 216, 226)),
            "DISPLAY_LAYER_PIXELS_MISMATCH",
        ),
        (
            "OPERATIONAL",
            [UNK_C if c == FREE_C else c for c in OPS_PIXELS],
            "DISPLAY_LAYER_CLASSES_NOT_DISTINCT",
        ),
        ("RAW", _mutated(list(GRID), 7, 253), "DISPLAY_LAYER_PIXELS_MISMATCH"),
        ("RAW", OPS_PIXELS, "DISPLAY_LAYER_MODE_UNSUPPORTED"),
    ],
)
def test_layers_that_are_not_the_navigation_grid_are_refused(client, auth, kind, data, code):
    s = _scene(client, auth)
    png = _png("RGB" if isinstance(data[0], tuple) else "L", data)
    r = _layer(client, auth, s["scene_id"], kind, png)
    assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text
    assert (
        client.get(f"/api/v1/scenes/{s['scene_id']}", headers=auth).json()["display_layers"] == []
    )


def test_wrong_size_truncated_and_non_png_layers_are_refused(client, auth):
    s = _scene(client, auth)
    small = io.BytesIO()
    Image.new("RGB", (W, H - 1), FREE_C).save(small, format="PNG")
    cases = {
        "DISPLAY_LAYER_SIZE_MISMATCH": small.getvalue(),
        "DISPLAY_LAYER_DECODE_FAILED": OPERATIONAL[: len(OPERATIONAL) // 2],
        "DISPLAY_LAYER_NOT_PNG": PGM,
    }
    for code, data in cases.items():
        r = _layer(client, auth, s["scene_id"], "OPERATIONAL", data)
        assert r.status_code == 422 and r.json()["error"]["code"] == code, (code, r.text)


def test_tampered_layer_file_is_never_served(client, auth):
    s = _scene(client, auth)
    layer = _layer(client, auth, s["scene_id"], "OPERATIONAL", OPERATIONAL).json()
    with SessionLocal() as db:
        row = db.scalar(
            select(SceneDisplayLayer).where(SceneDisplayLayer.map_version_id == s["scene_id"])
        )
        asset = db.get(Asset, row.asset_id)
    path = Path(get_settings().asset_root) / asset.object_name
    path.write_bytes(RAW)
    r = client.get(layer["url"], headers=auth)
    assert r.status_code == 409 and r.json()["error"]["code"] == "ASSET_TAMPERED"


def test_published_scene_layers_are_append_only(client, auth):
    s = _scene(client, auth)
    assert _layer(client, auth, s["scene_id"], "OPERATIONAL", OPERATIONAL).status_code == 201
    s = _publish_min(client, auth, s)
    # replace refused, a missing layer may still be added
    r = _layer(client, auth, s["scene_id"], "OPERATIONAL", OPERATIONAL)
    assert r.status_code == 409 and r.json()["error"]["code"] == "SCENE_PUBLISHED_IMMUTABLE"
    assert _layer(client, auth, s["scene_id"], "RAW", RAW).status_code == 201
    # the database refuses it too (outside the application)
    for sql in (
        "UPDATE scene_display_layers SET source_note='x' WHERE map_version_id=:v",
        "DELETE FROM scene_display_layers WHERE map_version_id=:v",
    ):
        with SessionLocal() as db, pytest.raises(DBAPIError, match="SCENE_PUBLISHED_IMMUTABLE"):
            db.execute(text(sql), {"v": s["scene_id"]})
            db.commit()
    # the display layer never enters the manifest
    manifest = client.get(f"/api/v1/scenes/{s['scene_id']}/manifest", headers=auth).json()
    assert "display_layers" not in json.dumps(manifest)


# ------------------------------------------------------------------ console binding
def _latest(vehicle: str, **over) -> None:
    now = datetime.now(UTC)
    with SessionLocal() as db:
        boot = db.scalar(select(Robot.boot_id).where(Robot.vehicle_id == vehicle))
    base = {
        "vehicle_id": vehicle,
        "x": 28.854,
        "y": -0.197483,
        "theta": -0.0451,
        "localization_status": "OK",
        "pose_observed_at": now.isoformat(),
        "pose_received_at": now.isoformat(),
        "pose_boot_id": boot,
        "pose_source": "MOCK:location",
        "frame_id": "map",
        "server_received_at": now.isoformat(),
    }
    get_redis().set(f"robot:{vehicle}:latest", json.dumps({**base, **over}))


def _robot(vehicle: str, online: str = "ONLINE") -> str:
    boot = str(uuid4())
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == vehicle))
        robot.online_state, robot.boot_id = online, boot
    return boot


def _bind(client, auth, scene_id: str, vehicle: str = "R002"):
    return client.put(
        f"/api/v1/scenes/{scene_id}/console-binding", json={"vehicle_id": vehicle}, headers=auth
    )


def test_unbound_vehicle_on_another_map_never_falls_back_to_the_demo_map(client, auth):
    _robot("R002")
    with SessionLocal.begin() as db:
        r002 = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        previous, r002.current_map_id = r002.current_map_id, None
    try:
        _latest("R002", map_code="corp", map_version="r2-1", map_checksum=CHECKSUM)
        view = client.get("/api/v1/scenes/console/R002", headers=auth).json()
        assert view["mode"] == "NONE" and view["scene"] is None
        assert view["legacy_map_allowed"] is False
    finally:
        with SessionLocal.begin() as db:
            db.scalar(select(Robot).where(Robot.vehicle_id == "R002")).current_map_id = previous
    # R001 still on the legacy operating map keeps the original map (compatibility)
    r001 = client.get("/api/v1/scenes/console/R001", headers=auth).json()
    assert r001["mode"] == "NONE" and r001["legacy_map_allowed"] is True


def test_bound_draft_is_a_marked_preview_and_grants_nothing(client, auth):
    s = _scene(client, auth)
    _layer(client, auth, s["scene_id"], "OPERATIONAL", OPERATIONAL)
    r = _bind(client, auth, s["scene_id"])
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["mode"] == "BOUND_DRAFT_PREVIEW" and view["draft_preview"] is True
    assert view["scene"]["scene_id"] == s["scene_id"]
    assert view["scene"]["display_layers"][0]["kind"] == "OPERATIONAL"
    assert view["authority"] == {
        "is_load": False,
        "admits_tasks": False,
        "authorises_motion": False,
    }
    assert view["legacy_map_allowed"] is False
    # other vehicles are unaffected
    assert client.get("/api/v1/scenes/console/R001", headers=auth).json()["mode"] == "NONE"
    # unbinding removes it
    r = client.delete("/api/v1/scenes/console/R002/binding", headers=auth)
    assert r.json()["mode"] == "NONE"


def _publish_min(client, auth, s: dict) -> dict:
    home = {"point_id": str(uuid4()), "code": "HOME", "kind": "RETURN_HOME", "x": 0, "y": 0}
    s = client.put(
        f"/api/v1/scenes/{s['scene_id']}",
        json={"expected_revision": s["revision"], "points": [{**home, "yaw": 0}], "routes": []},
        headers=auth,
    ).json()
    r = client.post(
        f"/api/v1/scenes/{s['scene_id']}/publish",
        json={"expected_revision": s["revision"]},
        headers=auth,
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_binding_rules(client, auth):
    s = _scene(client, auth)
    r = _bind(client, auth, s["scene_id"], "NO_SUCH_VEHICLE")
    assert r.status_code == 404
    s = _publish_min(client, auth, s)
    assert _bind(client, auth, s["scene_id"]).json()["mode"] == "BOUND_PUBLISHED"
    with SessionLocal.begin() as db:
        db.get(MapVersion, s["scene_id"]).status = "ARCHIVED"
    r = _bind(client, auth, s["scene_id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "SCENE_ARCHIVED"
    # an existing binding to a since-archived scene is shown as archived, never as current
    assert client.get("/api/v1/scenes/console/R002", headers=auth).json()["mode"] == (
        "BOUND_ARCHIVED"
    )


# ------------------------------------------------------------------ pose / map identity
@pytest.mark.parametrize(
    ("over", "online", "identity", "state", "coords"),
    [
        ({}, "ONLINE", "MATCH", "LIVE", True),
        # WEB-R3 D: the vehicle's nav-map version is not the business scene version — same
        # map_code + checksum with another version string is the SAME navigation map
        ({"map_version": "nav-v1"}, "ONLINE", "MATCH", "LIVE", True),
        # WEB-R3 E: an unverified identity is a marked preview, never LIVE
        ({"map_checksum": None}, "ONLINE", "UNVERIFIED", "UNVERIFIED", True),
        ({"map_checksum": "other-checksum"}, "ONLINE", "MISMATCH", "HIDDEN", False),
        ({"map_code": "other-map"}, "ONLINE", "MISMATCH", "HIDDEN", False),
        # WEB-R3 E: freshly received but observed 24 h ago -> STALE
        ({"_observed_age": 86400}, "ONLINE", "MATCH", "STALE", True),
        # WEB-R3 E: heading missing -> UNKNOWN (no coordinates)
        ({"theta": None}, "ONLINE", "MATCH", "UNKNOWN", False),
        # WEB-R3 E: a pose in frame odom is never drawn as a map position
        ({"frame_id": "odom"}, "ONLINE", "MATCH", "HIDDEN", False),
        ({"map_code": None}, "ONLINE", "UNKNOWN", "HIDDEN", False),
        ({"x": None, "y": None}, "ONLINE", "MATCH", "UNKNOWN", False),
        ({"pose_received_at": None}, "ONLINE", "MATCH", "UNKNOWN", False),
        ({}, "OFFLINE", "MATCH", "OFFLINE", True),
        ({"_age": 8}, "ONLINE", "MATCH", "STALE", True),
        ({"_future": 30}, "ONLINE", "MATCH", "STALE", True),
        ({"pose_boot_id": "old-boot"}, "ONLINE", "MATCH", "STALE", True),
        ({"localization_status": "LOST"}, "ONLINE", "MATCH", "STALE", True),
        ({"pose_observed_at": None}, "ONLINE", "MATCH", "STALE", True),
    ],
)
def test_pose_is_live_only_when_fresh_same_boot_and_same_map(
    client, auth, over, online, identity, state, coords
):
    s = _scene(client, auth)
    _bind(client, auth, s["scene_id"])
    _robot("R002", online)
    now = datetime.now(UTC)
    over = dict(over)
    if "_age" in over:
        old = (now - timedelta(seconds=over.pop("_age"))).isoformat()
        over.update(pose_received_at=old, pose_observed_at=old)
    if "_observed_age" in over:
        over["pose_observed_at"] = (now - timedelta(seconds=over.pop("_observed_age"))).isoformat()
    if "_future" in over:
        over["pose_observed_at"] = (now + timedelta(seconds=over.pop("_future"))).isoformat()
    _latest(
        "R002",
        **{"map_code": s["map_code"], "map_version": "r2-1", "map_checksum": CHECKSUM, **over},
    )
    view = client.get("/api/v1/scenes/console/R002", headers=auth).json()
    assert view["map_identity"]["state"] == identity, view["map_identity"]
    assert view["pose"]["state"] == state, view["pose"]
    if coords:
        assert (view["pose"]["x"], view["pose"]["y"]) == (28.854, -0.197483)
        assert view["pose"]["source"] == "MOCK:location"
    else:
        # an unknown / foreign pose is never drawn — and never replaced by HOME
        assert view["pose"]["x"] is None and view["pose"]["y"] is None


def test_scene_without_registered_checksum_is_never_verified(client, auth):
    s = _scene(client, auth, checksum=None)
    _bind(client, auth, s["scene_id"])
    _robot("R002")
    _latest("R002", map_code=s["map_code"], map_version="r2-1", map_checksum=CHECKSUM)
    view = client.get("/api/v1/scenes/console/R002", headers=auth).json()
    assert view["map_identity"] == {
        **view["map_identity"],
        "state": "UNVERIFIED",
        "reason": "SCENE_CHECKSUM_NOT_REGISTERED",
    }
    assert "MAP_UNVERIFIED" in view["pose"]["reasons"]


# ------------------------------------------------------------------ real corp resource (optional)
RESOURCE = os.environ.get("FIREBOT_R2_RESOURCE_DIR")


@pytest.mark.skipif(not RESOURCE, reason="FIREBOT_R2_RESOURCE_DIR not set (real corp map)")
def test_real_corp_operational_and_raw_layers_verify_against_corp_pgm(client, auth):
    base = Path(RESOURCE or ".") / "base"
    yaml = (base / "source" / "corp.yaml").read_bytes()
    pgm = (base / "source" / "corp.pgm").read_bytes()
    r = client.post(
        "/api/v1/scenes/import",
        data={"site_id": _site_of("R002"), "map_code": f"corp_{uuid4().hex[:6]}", "version": "t"},
        files={
            "yaml_file": ("corp.yaml", yaml, "text/yaml"),
            "image_file": ("corp.pgm", pgm, "application/octet-stream"),
        },
        headers=auth,
    )
    assert r.status_code == 201, r.text
    MAPS.append(r.json()["map_id"])
    s = r.json()
    assert (s["nav_map"]["width_px"], s["nav_map"]["height_px"]) == (2122, 1909)
    ops = _layer(
        client, auth, s["scene_id"], "OPERATIONAL", (base / "corp_operational.png").read_bytes()
    )
    assert ops.status_code == 201, ops.text
    assert ops.json()["class_counts"] == {"free": 1135174, "occupied": 17500, "unknown": 2898224}
    raw = _layer(client, auth, s["scene_id"], "RAW", (base / "corp_raw.png").read_bytes())
    assert raw.status_code == 201, raw.text
    soft = Path(RESOURCE or ".") / "generated" / "corp_soft_detail_preview.png"
    s2 = _layer(client, auth, s["scene_id"], "OPERATIONAL", soft.read_bytes())
    # the softened art preview recolours known-free cells: it is not the classification
    assert s2.status_code == 422


# ------------------------------------------------------------------ R2-4 SIM / REAL isolation
def test_sim_and_real_vehicle_views_never_mix_identity_or_pose(client, auth):
    sim = "firebot-sim-r002-01"
    with SessionLocal.begin() as db:
        r002 = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == sim))
        created = robot is None
        if created:
            robot = Robot(vehicle_id=sim, site_id=r002.site_id, name="SIM R002")
            db.add(robot)
    try:
        s = _scene(client, auth)
        for vid in ("R002", sim):
            assert _bind(client, auth, s["scene_id"], vid).status_code == 200
        _robot(sim)
        _robot("R002")
        # only the SIM vehicle reports a pose on this map
        _latest(sim, map_code=s["map_code"], map_version="r2-1", map_checksum=CHECKSUM)
        get_redis().delete("robot:R002:latest")
        sim_view = client.get(f"/api/v1/scenes/console/{sim}", headers=auth).json()
        real_view = client.get("/api/v1/scenes/console/R002", headers=auth).json()
        assert (sim_view["environment"], real_view["environment"]) == ("SIM", "REAL")
        assert sim_view["pose"]["state"] == "LIVE" and sim_view["map_identity"]["state"] == "MATCH"
        # the REAL vehicle never borrows the SIM vehicle's pose or identity
        assert real_view["pose"]["x"] is None and real_view["pose"]["state"] == "UNKNOWN"
        assert real_view["map_identity"]["state"] == "UNKNOWN"
        assert real_view["map_identity"]["vehicle"]["map_checksum"] is None
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(RobotConsoleScene))
            if created:
                db.execute(delete(Robot).where(Robot.vehicle_id == sim))

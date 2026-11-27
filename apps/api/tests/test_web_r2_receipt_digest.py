"""WEB-R2 R2-3 #1/#2 targeted defect fixes (OWNER repro), real PostgreSQL; zero downlink.

1. A REJECTED receipt from an old boot stamped 2020 was applied (RECEIPT_REJECTED). Every
   result now passes identity / boot / load / time checks first.
2. Changing a route waypoint from STOP to PASS_THROUGH did not change scene_digest. Published
   manifests now use the versioned scene-digest/2 that binds route_arrivals; historical
   scene-digest/1 assets keep verifying unchanged.
3. Teach trusted server_received_at (refreshed by any sensor sample) and accepted a missing
   vehicle map_checksum while an identity was registered. It now needs the pose-specific
   receive + observation time, the current boot and the registered checksum echoed.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.db.models import Robot, SceneLoadReceiptRow, SceneLoadRequest
from app.db.session import SessionLocal
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from test_web_r1c_scene_publish_load import (  # noqa: F401  (autouse cleanup fixture re-used)
    CHECKSUM,
    _baseline,
    _full_scene,
    _publish,
    _save,
    _scene,
)

from services import contracts_v21 as c
from services import sim_v21

SIM_ID = "firebot-sim-r002-01"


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


# ------------------------------------------------------------------ 1. receipt ordering
@pytest.fixture
def sim_robot(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "firebot_deployment_env", "SIM")
    monkeypatch.setattr(settings, "sim_downlink_enabled", True)
    boot = str(uuid4())
    with SessionLocal.begin() as db:
        r002 = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        created = robot is None
        if created:
            robot = Robot(vehicle_id=SIM_ID, site_id=r002.site_id, name="SIM R002")
            db.add(robot)
        robot.online_state, robot.boot_id = "ONLINE", boot
    yield boot
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        robot.latest_scene_load_id = None
        robot.loaded_scene_version_id = robot.loaded_scene_digest = None
        robot.loaded_scene_boot_id = None
        db.flush()
        db.execute(delete(SceneLoadReceiptRow).where(SceneLoadReceiptRow.robot_id == robot.id))
        db.execute(delete(SceneLoadRequest).where(SceneLoadRequest.robot_id == robot.id))
        if created:
            db.delete(robot)


def _receipt(load: dict, boot: str, result: str, at: str) -> dict:
    return {
        "contract_version": c.CONTRACT_VERSION,
        "kind": "SceneLoadReceipt",
        "receipt_id": str(uuid4()),
        "load_id": load["load_id"],
        "vehicle_id": SIM_ID,
        "environment": "SIM",
        "boot_id": boot,
        "seq": 3,
        "scene_id": load["scene_id"],
        "scene_version": load["scene_version"],
        "scene_digest": load["scene_digest"],
        "nav_map_checksum": load["nav_map_checksum"],
        "result": result,
        "reason_code": None if result == "LOADED" else "NAV_MAP_CHECKSUM_MISMATCH",
        "loaded_at": at if result == "LOADED" else None,
        "reported_at": at,
    }


def _apply(receipt: dict) -> tuple[str, str, int]:
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        code = sim_v21.handle_scene_receipt(db, robot, receipt, datetime.now(UTC))
    with SessionLocal() as db:
        state = db.get(SceneLoadRequest, receipt["load_id"]).state
        rows = db.scalar(select(func.count()).select_from(SceneLoadReceiptRow)) or 0
    return code, state, rows


def test_stale_rejected_receipt_never_finalises_the_load(client, auth, sim_robot):
    saved, _ = _full_scene(client, auth)
    pub = _publish(client, auth, saved).json()
    r = client.post(
        f"/api/v1/scenes/{pub['scene_id']}/load", json={"vehicle_id": SIM_ID}, headers=auth
    )
    assert r.status_code == 202, r.text
    load = r.json()
    now = datetime.now(UTC).isoformat()
    # OWNER repro: old boot + 2020 timestamp REJECTED -> refused, nothing written
    old = _receipt(load, str(uuid4()), "REJECTED", "2020-01-01T00:00:00+00:00")
    assert _apply(old) == ("RECEIPT_STALE_BOOT_ID", "PENDING", 0)
    # current boot but 2020 clock -> outside the load window
    assert _apply(_receipt(load, sim_robot, "REJECTED", "2020-01-01T00:00:00+00:00")) == (
        "RECEIPT_OUTSIDE_LOAD_WINDOW",
        "PENDING",
        0,
    )
    # current boot, other digest -> refused
    other = {**_receipt(load, sim_robot, "REJECTED", now), "scene_digest": "0" * 64}
    assert _apply(other)[:2] == ("RECEIPT_DIGEST_MISMATCH", "PENDING")
    # a genuine REJECTED for THIS load on THIS boot inside the window is final
    assert _apply(_receipt(load, sim_robot, "REJECTED", now)) == (
        "RECEIPT_REJECTED",
        "LOAD_REJECTED",
        1,
    )
    with SessionLocal() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == SIM_ID))
        assert robot.loaded_scene_version_id is None


# ------------------------------------------------------------------ 2. digest binds arrivals
def test_arrival_change_changes_the_published_digest(client, auth):
    a, parts = _full_scene(client, auth)
    b, _ = _full_scene(client, auth)
    # same content except ONE intermediate arrival: STOP -> PASS_THROUGH in scene b
    route = b["routes"][0]
    route["points"][1]["arrival"] = "PASS_THROUGH"
    r = client.put(
        f"/api/v1/scenes/{b['scene_id']}",
        json={
            "expected_revision": b["revision"],
            "points": [
                {k: p[k] for k in ("point_id", "code", "kind", "x", "y", "yaw", "slot_id")}
                for p in b["points"]
            ],
            "routes": [route],
            "parking_slots": b["parking_slots"],
            "corridors": b["corridors"],
        },
        headers=auth,
    )
    assert r.status_code == 200, r.text
    pa = _publish(client, auth, a).json()
    pb = _publish(client, auth, r.json()).json()
    ma = client.get(f"/api/v1/scenes/{pa['scene_id']}/manifest", headers=auth).json()["manifest"]
    mb = client.get(f"/api/v1/scenes/{pb['scene_id']}/manifest", headers=auth).json()["manifest"]
    assert ma["digest_alg"] == mb["digest_alg"] == c.DIGEST_ALG_V2
    assert ma["route_arrivals"][ma["routes"][0]["route_id"]][1] == "STOP"
    assert mb["route_arrivals"][mb["routes"][0]["route_id"]][1] == "PASS_THROUGH"
    # same document with only the arrival flipped back -> digests differ exactly on arrivals
    flipped = json.loads(json.dumps(ma))
    rid = flipped["routes"][0]["route_id"]
    flipped["route_arrivals"][rid][1] = "PASS_THROUGH"
    assert c.scene_digest(flipped) != ma["digest"] == c.scene_digest(ma)
    c.validate("SceneManifest", ma)
    # a manifest whose arrivals do not cover its routes is not a valid published scene
    broken = json.loads(json.dumps(ma))
    broken["route_arrivals"][rid] = ["STOP"]
    broken["digest"] = c.scene_digest(broken)
    with pytest.raises(c.ContractError, match="ROUTE_ARRIVALS_MISMATCH"):
        c.validate("SceneManifest", broken)


def test_historical_digest_v1_assets_still_verify_unchanged():
    doc = json.loads(
        json.dumps(
            next(
                v["payload"]
                for v in json.load(
                    open(
                        Path(__file__).resolve().parents[3]
                        / "packages/protocol-schemas/firebot-v2.1/vectors"
                        / "SceneManifest.vectors.json"
                    )
                )["valid"]
                if v["payload"]["status"] == "PUBLISHED"
            )
        )
    )
    assert "digest_alg" not in doc
    assert c.scene_digest(doc) == doc["digest"]  # scene-digest/1 unchanged
    # a v1 asset that carried arrivals OUTSIDE the digest still splits back to the same manifest
    stored = {**doc, "route_arrivals": {r["route_id"]: ["STOP"] for r in doc["routes"]}}
    manifest, arrivals = c.split_scene_asset(stored)
    assert "route_arrivals" not in manifest and c.scene_digest(manifest) == doc["digest"]
    assert arrivals
    with pytest.raises(c.ContractError, match="SCENE_DIGEST_ALG_UNKNOWN"):
        c.scene_digest({**doc, "digest_alg": "scene-digest/9"})

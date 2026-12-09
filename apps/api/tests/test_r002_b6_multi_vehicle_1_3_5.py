"""Firebot R002 B6 — 1 -> 3 -> 5 independent synthetic vehicle joint integration suite.

Verifies end-to-end isolation across B1..B5:
- Independent Site / Robot / MappingSession / frame_instance_id / Map (identical source_map_code
  and identical PGM/YAML SHA-256 bytes produce distinct Map.id & m-<session_hex> internal codes).
- Identical parking slot codes ("A-01") across 1, 3, and 5 synthetic vehicles cause ZERO cross-vehicle
  alarm, task, scene, snapshot, asset, or WebSocket leakage.
- REAL_CONTROL=NO-GO, supported_commands=[] remain strictly frozen (zero real downlink).
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.events import get_redis
from app.core.security import create_access_token, hash_password
from app.core.websocket import session_identity_valid
from app.db.models import (
    Command,
    FireEvent,
    Map,
    Robot,
    RobotCapability,
    Role,
    Site,
    Task,
    User,
    UserSiteScope,
    user_roles,
)
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _headers(user: User) -> dict[str, str]:
    tok = create_access_token(user.id, user.username, int(user.token_version or 0))
    return {"Authorization": f"Bearer {tok}"}


def _make_user(db, *, role_code: str, scope_mode: str, site_ids: list[str] | None = None) -> User:
    u = User(
        username=f"b6_{uuid4().hex[:10]}",
        password_hash=hash_password("TestPass1234!@#"),
        display_name="B6 Operator",
        status="ACTIVE",
        must_change_password=False,
        scope_mode=scope_mode,
        token_version=0,
    )
    db.add(u)
    db.flush()
    role = db.scalar(select(Role).where(Role.code == role_code))
    assert role is not None
    db.execute(user_roles.insert().values(user_id=u.id, role_id=role.id))
    for sid in site_ids or []:
        db.add(UserSiteScope(user_id=u.id, site_id=sid))
    db.flush()
    return u


def _map_bytes() -> tuple[bytes, bytes]:
    pgm = b"P5\n40 40\n255\n" + bytes([254] * (40 * 40))
    yaml_bytes = (
        b"image: shared_garage.pgm\n"
        b"resolution: 0.5\n"
        b"origin: [0.0, 0.0, 0.0]\n"
        b"negate: 0\n"
        b"occupied_thresh: 0.65\n"
        b"free_thresh: 0.196\n"
    )
    return yaml_bytes, pgm


@pytest.fixture(autouse=True)
def _setup() -> None:
    get_redis().flushdb()
    seed()


@pytest.mark.parametrize("vehicle_count", [1, 3, 5])
def test_b6_synthetic_multi_vehicle_isolation_1_3_5(vehicle_count: int) -> None:
    """Graduated 1 -> 3 -> 5 synthetic vehicle full-platform isolation & safety gate check."""
    yaml_bytes, pgm_bytes = _map_bytes()
    fleet: list[dict] = []

    with SessionLocal.begin() as db:
        cmd_count_before = int(db.scalar(select(func.count(Command.id))) or 0)
        for idx in range(vehicle_count):
            site = Site(code=f"B6S{vehicle_count}_{idx}_{uuid4().hex[:5]}", name=f"Site {idx}", active=True)
            db.add(site)
            db.flush()
            robot = Robot(
                vehicle_id=f"SIM-B6-{vehicle_count}-{idx}-{uuid4().hex[:5]}",
                site_id=site.id,
                name=f"Synthetic Vehicle {idx}",
                boot_id=f"boot-{vehicle_count}-{idx}-{uuid4().hex[:6]}",
                context_revision=0,
            )
            db.add(robot)
            db.flush()
            # Keep supported_commands strictly empty (REAL_CONTROL=NO-GO)
            db.add(
                RobotCapability(
                    robot_id=robot.id,
                    protocol_version="1.2.0",
                    supported_commands_json=[],
                    sensors_json=["smoke", "ir"],
                    media_json=["rgb", "thermal"],
                )
            )
            op = _make_user(db, role_code="administrator", scope_mode="ASSIGNED", site_ids=[site.id])
            fleet.append(
                {
                    "idx": idx,
                    "site_id": site.id,
                    "robot_id": robot.id,
                    "vehicle_id": robot.vehicle_id,
                    "boot_id": robot.boot_id,
                    "op_id": op.id,
                    "headers": _headers(op),
                }
            )

    map_ids: set[str] = set()
    internal_codes: set[str] = set()
    frame_ids: set[str] = set()

    # For each synthetic vehicle: create MappingSession -> seal -> import identical PGM/YAML ->
    # apply parking row A-01..A-02 -> create frozen FireEvent & Task
    for v in fleet:
        sess = client.post(
            f"/api/v1/robots/{v['vehicle_id']}/mapping-sessions",
            headers=v["headers"],
            json={
                "entry_event_id": f"entry-{vehicle_count}-{v['idx']}-{uuid4().hex[:6]}",
                "expected_context_revision": 0,
                "site_id": v["site_id"],
                "boot_id": v["boot_id"],
            },
        )
        assert sess.status_code == 201, sess.text
        sdata = sess.json()
        v["session_id"] = sdata["session_id"]
        v["frame_instance_id"] = sdata["frame_instance_id"]
        frame_ids.add(sdata["frame_instance_id"])

        seal = client.post(
            f"/api/v1/robots/{v['vehicle_id']}/mapping-sessions/{v['session_id']}/seal",
            headers=v["headers"],
            json={
                "expected_session_revision": 1,
                "expected_context_revision": 1,
                "manifest_sha256": f"{v['idx']:064x}",
                "manifest": {"roles": ["pgm", "yaml"]},
            },
        )
        assert seal.status_code == 200, seal.text

        imp = client.post(
            "/api/v1/scenes/import",
            headers=v["headers"],
            data={
                "site_id": v["site_id"],
                "map_code": "garage_main",  # Intentionally IDENTICAL across all 1/3/5 vehicles!
                "version": "1",
                "mapping_session_id": v["session_id"],
                "expected_session_revision": "2",
                "expected_context_revision": "1",
            },
            files={
                "yaml_file": ("shared_garage.yaml", yaml_bytes, "text/yaml"),
                "image_file": ("shared_garage.pgm", pgm_bytes, "image/x-portable-graymap"),
            },
        )
        assert imp.status_code == 201, imp.text
        idata = imp.json()
        v["scene_id"] = idata["scene_id"]
        v["map_id"] = idata["map_id"]
        map_ids.add(idata["map_id"])
        internal_codes.add(idata["map_code"])
        assert idata["source_map_code"] == "garage_main"

        row_apply = client.post(
            f"/api/v1/scenes/{v['scene_id']}/parking-rows/apply",
            headers=v["headers"],
            json={
                "start": {"x": 2.0, "y": 2.0},
                "end": {"x": 12.0, "y": 2.0},
                "width_m": 2.5,
                "depth_m": 5.0,
                "pitch_m": 2.5,
                "count": 2,
                "side": 1,
                "prefix": "A-",  # Identical slot codes A-01, A-02 across all vehicles!
                "start_number": 1,
                "expected_revision": 1,
            },
        )
        assert row_apply.status_code == 200, row_apply.text

        with SessionLocal.begin() as db:
            fe = FireEvent(
                event_code=f"FE-{vehicle_count}-{v['idx']}-{uuid4().hex[:6]}",
                robot_id=v["robot_id"],
                location_state="UNMATCHED",
                reported_slot_code="A-01",
                detection_method="IR",
                fire_type="THERMAL",
                fingerprint=f"fp-{vehicle_count}-{v['idx']}-{uuid4().hex[:6]}",
                site_id_snapshot=v["site_id"],
                mapping_session_id_snapshot=v["session_id"],
                attribution_state="FROZEN",
            )
            tk = Task(
                task_code=f"TK-{vehicle_count}-{v['idx']}-{uuid4().hex[:6]}",
                robot_id=v["robot_id"],
                type="PATROL",
                status="SUCCEEDED",
                phase="DONE",
                map_id_snapshot=v["map_id"],
                map_version_snapshot="1",
                semantic_revision_snapshot=1,
                created_by=v["op_id"],
                site_id_snapshot=v["site_id"],
                mapping_session_id_snapshot=v["session_id"],
                attribution_state="FROZEN",
            )
            db.add_all([fe, tk])
            db.flush()
            v["alarm_id"] = fe.id
            v["task_id"] = tk.id

    # Verify strict uniqueness of Map.id, internal Map.code, and frame_instance_id
    assert len(map_ids) == vehicle_count
    assert len(internal_codes) == vehicle_count
    assert len(frame_ids) == vehicle_count

    # Verify ZERO cross-vehicle leakage across REST (/monitor/snapshot, /scenes, /alarms, /tasks) & WS
    for v in fleet:
        snap = client.get("/api/v1/monitor/snapshot", headers=v["headers"])
        assert snap.status_code == 200
        sbody = snap.json()
        assert [r["id"] for r in sbody["robots"]] == [v["robot_id"]]
        assert sbody["robots"][0]["supported_commands"] == []
        assert sbody["robots"][0]["vehicle_context"]["mapping_session_id"] == v["session_id"]
        assert [a["id"] for a in sbody["alarms"]] == [v["alarm_id"]]

        ok_ws, ws_scope = session_identity_valid(v["op_id"], 0)
        assert ok_ws and ws_scope is not None
        assert ws_scope.allows({"event_type": "alarm.created", "data": {"robot_id": v["robot_id"]}}) is True

        for other in fleet:
            if other["idx"] == v["idx"]:
                continue
            assert client.get(f"/api/v1/scenes/{other['scene_id']}", headers=v["headers"]).status_code == 404
            assert client.get(f"/api/v1/tasks/{other['task_id']}", headers=v["headers"]).status_code == 404
            assert ws_scope.allows({"event_type": "alarm.created", "data": {"robot_id": other["robot_id"]}}) is False

    # Verify zero real vehicle downlink commands were emitted
    with SessionLocal() as db:
        cmd_count_after = int(db.scalar(select(func.count(Command.id))) or 0)
        assert cmd_count_after == cmd_count_before

"""WEB-R2 R2-3 #3 targeted defect fix (OWNER repro), real PostgreSQL; zero downlink.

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
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.db.models import Robot
from app.db.session import SessionLocal
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_web_r1c_scene_publish_load import (  # noqa: F401  (autouse cleanup fixture re-used)
    CHECKSUM,
    _baseline,
    _full_scene,
    _publish,
    _save,
    _scene,
)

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


# ------------------------------------------------------------------ 3. teach trust
def _latest(vehicle: str, boot: str, **over) -> None:
    now = datetime.now(UTC).isoformat()
    base = {
        "vehicle_id": vehicle,
        "x": 2.25,
        "y": -1.5,
        "theta": 1.25,
        "map_code": "SIM_GZ_R002",
        "map_version": "sim-1",
        "map_checksum": CHECKSUM,
        "localization_status": "OK",
        "pose_observed_at": now,
        "pose_received_at": now,
        "pose_boot_id": boot,
        "frame_id": "map",
        "server_received_at": now,
    }
    get_redis().set(f"robot:{vehicle}:latest", json.dumps({**base, **over}))


def _ago(seconds: float) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


# 未来时间戳必须在测试体执行时计算（parametrize 收集期求值会被慢收集/平台放大为“过期”），
# 用哨兵在执行期替换，冻结判定基准为执行时刻。
FUTURE = "__future_60s__"


@pytest.mark.parametrize(
    ("over", "checksum", "code"),
    [
        ({}, CHECKSUM, None),
        # OWNER repro: a sensor sample refreshed server_received_at, the POSE itself is old
        ({"pose_received_at": _ago(30), "server_received_at": _ago(0)}, CHECKSUM, "POSE_STALE"),
        ({"pose_received_at": None}, CHECKSUM, "POSE_PROVENANCE_MISSING"),
        ({"pose_observed_at": None}, CHECKSUM, "POSE_PROVENANCE_MISSING"),
        ({"pose_observed_at": _ago(30)}, CHECKSUM, "POSE_STALE"),
        ({"pose_observed_at": FUTURE}, CHECKSUM, "POSE_FROM_FUTURE"),
        # DAY06-A2：接收时间在未来同样明确拒绝（future 先于 stale 判定）
        ({"pose_received_at": FUTURE}, CHECKSUM, "POSE_FROM_FUTURE"),
        ({"pose_boot_id": "previous-boot"}, CHECKSUM, "POSE_BOOT_MISMATCH"),
        # OWNER repro: identity registered, vehicle checksum missing -> refused
        ({"map_checksum": None}, CHECKSUM, "POSE_MAP_UNVERIFIED"),
        ({"map_checksum": "other"}, CHECKSUM, "POSE_MAP_MISMATCH"),
        # WEB-R3 D: other nav-map version string, same code + checksum -> still eligible
        ({"map_version": "nav-v7"}, CHECKSUM, None),
        ({"frame_id": "odom"}, CHECKSUM, "POSE_FRAME_NOT_MAP"),
        # no registered identity at all -> automatic teach is not trustworthy
        ({}, None, "NAV_MAP_IDENTITY_NOT_REGISTERED"),
    ],
)
def test_teach_requires_a_trusted_pose(client, auth, over, checksum, code):
    # 执行期求值未来时间戳（见 FUTURE 说明）
    if over.get("pose_observed_at") == FUTURE:
        over["pose_observed_at"] = _ago(-60)
    if over.get("pose_received_at") == FUTURE:
        over["pose_received_at"] = _ago(-60)
    s = _scene(client, auth)
    if checksum:
        s = client.put(
            f"/api/v1/scenes/{s['scene_id']}/nav-map-checksum",
            json={"expected_revision": s["revision"], "map_checksum": checksum},
            headers=auth,
        ).json()
    boot = str(uuid4())
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        previous = (robot.online_state, robot.boot_id)
        robot.online_state, robot.boot_id = "ONLINE", boot
    try:
        _latest("R002", boot, **over)
        check = client.get(
            f"/api/v1/scenes/{s['scene_id']}/teach-eligibility",
            params={"vehicle_id": "R002"},
            headers=auth,
        ).json()
        assert check["eligible"] is (code is None) and check["code"] == code, check
        r = client.post(
            f"/api/v1/scenes/{s['scene_id']}/teach",
            json={
                "expected_revision": s["revision"],
                "vehicle_id": "R002",
                "point_id": str(uuid4()),
                "code": "T1",
                "kind": "INSPECTION",
            },
            headers=auth,
        )
        if code is None:
            assert r.status_code == 200, r.text
            assert [p["taught_from"] for p in r.json()["points"]] == ["VEHICLE_POSE"]
        else:
            assert r.status_code == 409 and r.json()["error"]["code"] == code, r.text
            scene = client.get(f"/api/v1/scenes/{s['scene_id']}", headers=auth).json()
            assert scene["points"] == []
            # manual coordinate editing stays available when teach is refused
            manual = _save(
                client,
                auth,
                scene,
                [
                    {
                        "point_id": str(uuid4()),
                        "code": "M1",
                        "kind": "INSPECTION",
                        "x": 1,
                        "y": 2,
                        "yaw": 0,
                    }
                ],
                [],
            )
            assert manual.status_code == 200, manual.text
    finally:
        with SessionLocal.begin() as db:
            robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
            robot.online_state, robot.boot_id = previous

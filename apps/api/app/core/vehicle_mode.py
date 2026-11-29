"""WEB-R4 P0-01 vehicle business mode: which map/task system a vehicle is operated with.

SCENE_V2     V2.1 scenes only (R002, firebot-vehicle-02, every synthetic firebot-sim-*): the
             console shows the bound/loaded V2 scene or an explicit "未配置" state, never the
             legacy site map; legacy task entries are refused server-side.
LEGACY_V1    the R001 compatibility path (legacy operating map + legacy tasks), unchanged.
LEGACY_TEST  a SCENE_V2 vehicle explicitly listed in LEGACY_MAP_TEST_VEHICLES while APP_ENV=test
             (dedicated legacy-map tests only; marked in every response that uses it).

The mode is decided by configuration, NOT by the map the vehicle currently reports: R3 derived
the legacy fallback from current_map_id, so an R002 that reported (or was seeded with) the demo
parking map got the 54-slot demo map and its task entry.
"""

from __future__ import annotations

from typing import Literal

from app.core.config import get_settings, is_synthetic_namespace
from app.core.errors import PlatformError

Mode = Literal["SCENE_V2", "LEGACY_V1", "LEGACY_TEST"]


def _ids(raw: str) -> set[str]:
    return {x.strip() for x in raw.split(",") if x.strip()}


def business_mode(vehicle_id: str) -> Mode:
    settings = get_settings()
    if is_synthetic_namespace(vehicle_id) or vehicle_id in _ids(settings.scene_v2_vehicles):
        if settings.app_env == "test" and vehicle_id in _ids(settings.legacy_map_test_vehicles):
            return "LEGACY_TEST"
        return "SCENE_V2"
    return "LEGACY_V1"


def legacy_allowed(vehicle_id: str) -> bool:
    return business_mode(vehicle_id) != "SCENE_V2"


def assert_legacy_task_allowed(robot) -> None:
    """Server-side refusal of every legacy task / motion entry for a SCENE_V2 vehicle."""
    if not legacy_allowed(robot.vehicle_id):
        raise PlatformError(
            "VEHICLE_REQUIRES_SCENE_V2",
            f"{robot.vehicle_id} 只能使用 V2.1 场景任务（地图场景 → 发布 → 加载），"
            "不能使用旧停车场任务",
            status_code=409,
            details={"vehicle_id": robot.vehicle_id, "business_mode": "SCENE_V2"},
        )

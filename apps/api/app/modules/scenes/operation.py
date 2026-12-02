"""R002 DAY06-A6 §A1 — 1 m 右侧作业停车：服务端权威预检（advisory，只读）。

POST /api/v1/scenes/{scene_id}/operation-precheck：对候选作业姿态（x/y/yaw + 可选 slot_id）
输出 名义 1 m / 计划边界净距 / 实测字段（恒 null）/ 车体与门帘候选带 / 逐项检查。
只读：不写库、不写 audit、不下行、不判定“可安全展开”（safe_to_deploy 恒 False）。
DRAFT 与 PUBLISHED 场景均可调用（运行页对已发布场景显示同一权威结果）。
"""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.dependencies import AuthContext, DbSession, require_permission
from app.core.errors import PlatformError
from app.db.models import Map, SceneCorridor, SceneParkingSlot
from app.modules.scenes import operation_geometry as og

router = APIRouter(prefix="/api/v1/scenes", tags=["scenes"])

UUID = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


class OperationPrecheckIn(BaseModel):
    x: float = Field(ge=-100000, le=100000)
    y: float = Field(ge=-100000, le=100000)
    yaw: float = Field(ge=-6.5, le=6.5)
    slot_id: str | None = Field(default=None, pattern=UUID)


def _corridor_polygon(centerline: list[dict[str, float]], width_m: float) -> list[og.Point]:
    """右车道走廊多边形（与前端 corridorPolygon 同公式：中心线为左沿，右沿按行进方向右法线外移）。"""  # noqa: E501
    pts: list[og.Point] = [(float(p["x"]), float(p["y"])) for p in centerline]
    right_pts: list[og.Point] = []
    for i, p in enumerate(pts):
        a = pts[max(0, i - 1)]
        b = pts[min(len(pts) - 1, i + 1)]
        length = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        nx, ny = (b[1] - a[1]) / length, -(b[0] - a[0]) / length
        right_pts.append((p[0] + nx * width_m, p[1] + ny * width_m))
    return pts + right_pts[::-1]


@router.post("/{scene_id}/operation-precheck")
def operation_precheck(
    scene_id: str,
    payload: OperationPrecheckIn,
    db: DbSession,
    _: AuthContext = Depends(require_permission("map.read")),
) -> dict[str, Any]:
    from app.modules.scenes.router import _v2
    from app.modules.scenes.versions import _classes, cell_of

    version = _v2(db, scene_id)
    slots = db.scalars(
        select(SceneParkingSlot)
        .where(SceneParkingSlot.map_version_id == scene_id)
        .order_by(SceneParkingSlot.code)
    ).all()
    corridors = db.scalars(
        select(SceneCorridor)
        .where(SceneCorridor.map_version_id == scene_id)
        .order_by(SceneCorridor.code)
    ).all()

    own: tuple[str, list[og.Point]] | None = None
    if payload.slot_id is not None:
        match = next((s for s in slots if s.slot_uid == payload.slot_id), None)
        if match is None:
            raise PlatformError(
                "OPERATION_SLOT_NOT_FOUND", "作业点引用的车位不在该场景版本中", status_code=422
            )
        own = (match.code, [(float(v["x"]), float(v["y"])) for v in match.polygon_json])
    other_slots: list[tuple[str, str, list[og.Point]]] = [
        (s.slot_uid, s.code, [(float(v["x"]), float(v["y"])) for v in s.polygon_json])
        for s in slots
        if s.slot_uid != payload.slot_id
    ]
    corridor_polys: list[tuple[str, str, list[og.Point]]] = [
        (c.corridor_uid, c.code, _corridor_polygon(c.centerline_json, float(c.width_m)))
        for c in corridors
    ]

    step = float(version.resolution_m_per_pixel)

    def _classifiers(grey, classes):
        def cell_at(x: float, y: float) -> str:
            return str(cell_of(version, grey, classes, x, y)["cell"])

        def bounds(x: float, y: float) -> bool:
            return cell_of(version, grey, classes, x, y)["cell"] != "outside"

        return cell_at, bounds

    try:
        grey, classes = _classes(db, version)
        cell_at, bounds = _classifiers(grey, classes)
    except PlatformError:
        # 栅格不可用：advisory 降级为 OPERATION_GRID_UNAVAILABLE，不伪装通过
        cell_at = bounds = None

    result = og.envelope_checks(
        payload.x,
        payload.y,
        payload.yaw,
        own_slot_id=payload.slot_id,
        own_slot=own,
        other_slots=other_slots,
        corridors=corridor_polys,
        cell_at=cell_at,
        bounds=bounds,
        step=step,
    )
    map_row = db.get(Map, version.map_id)
    budget = result["budget"]
    boundary = result["boundary"]
    return {
        "advisory": True,
        "scene_id": version.id,
        "scene_status": version.status,
        "scene_revision": version.revision,
        "map_identity": {
            "map_code": map_row.code if map_row else None,
            "map_version": version.version,
            "map_checksum": version.nav_map_checksum,
        },
        "pose": {"x": payload.x, "y": payload.y, "yaw": payload.yaw},
        "gaps": {
            "nominal_gap_m": budget["nominal_gap_m"],
            "door_depth_m": budget["door_depth_m"],
            "planned_gap_to_slot_boundary_m": boundary["gap"],
            # 实测字段：无现场观测一律 null（G06：不以地图推断真实测量）
            "measured_gap_m": None,
            "minimum_verified_gap_m": None,
            "planning_xy_tolerance_m": budget["planning_xy_tolerance_m"],
            "planning_yaw_tolerance_rad": budget["planning_yaw_tolerance_rad"],
            "lateral_envelope_extra_m": budget["lateral_envelope_extra_m"],
            "remaining_nominal_m": budget["remaining_nominal_m"],
        },
        "envelope": {
            "body_corners": [{"x": p[0], "y": p[1]} for p in result["body"]],
            "door_band_corners": [{"x": p[0], "y": p[1]} for p in result["band"]],
            "door_band_candidate": True,
            "door_band_note": (
                "门帘沿车长实际范围未提供，按整个右侧长边 0.5 m 保守预览（CANDIDATE），"
                "不用于真实放行"
            ),
        },
        "checks": result["checks"],
        "verification": {
            "status": "PENDING_VERIFICATION",
            "safe_to_deploy": False,
            "reasons": [
                "measured_gap：无现场实测作业侧净距",
                "door_envelope：实际机构扫掠/风载/限位未验证",
                "mechanical：机械状态合同缺失",
                "arrival：独立静止、目标位姿、任务代次/boot/地图身份未核验",
            ],
        },
        "source": None,
    }

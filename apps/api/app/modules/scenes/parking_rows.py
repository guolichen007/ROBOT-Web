"""Firebot R002 B4 (17 §4A) — Server-side deterministic parking row generator & CAS applier.

Uses the exact same world-coordinate geometric contract as `apps/web/src/lib/parking-row.ts`:
  u = normalize(end - start)
  v = side * (-u.y, u.x)
  a_i = start + i * pitch * u
  polygon = [a_i, a_i + w*u, a_i + w*u + d*v, a_i + d*v]  (CCW if side < 0)
  center = a_i + 0.5*w*u + 0.5*d*v
  yaw = normalize_yaw(atan2(v.y, v.x))  # display depth orientation; NOT a nav goal

Half-open boundary check matches NavMapGrid.contains (left/bottom inclusive, right/top exclusive).
Shared boundary edge (co-edge) is allowed; strictly positive interior overlap is rejected.
Purely a DRAFT scene edit — NEVER triggers any vehicle downlink.
"""

from __future__ import annotations

import math
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.core.audit import write_audit
from app.core.dependencies import AuthContext, DbSession, request_meta, require_any_permission
from app.core.errors import PlatformError
from app.core.idempotency import lookup, store
from app.core.scope import map_visible
from app.db.models import Map, MapVersion, SceneParkingSlot

router = APIRouter(prefix="/api/v1/scenes", tags=["scenes-parking-rows"])

MAX_ROW_SLOTS = 200
DIR_EPS = 1e-6
OVERLAP_EPS = 1e-6


class XYIn(BaseModel):
    x: float
    y: float


class ParkingRowSpecIn(BaseModel):
    start: XYIn
    end: XYIn
    width_m: float
    depth_m: float
    pitch_m: float
    count: int
    side: int
    prefix: str = Field(default="A-", max_length=32)
    start_number: int = Field(default=1)
    pad_width: int = Field(default=2, ge=1, le=6)


class ParkingRowApplyIn(ParkingRowSpecIn):
    expected_revision: int = Field(ge=1)


def _normalize_yaw(yaw: float) -> float:
    a = math.fmod(yaw, 2.0 * math.pi)
    if a > math.pi:
        a -= 2.0 * math.pi
    if a <= -math.pi:
        a += 2.0 * math.pi
    return a


def _polygon_area(poly: list[dict[str, float]]) -> float:
    total = 0.0
    n = len(poly)
    for i in range(n):
        a = poly[i]
        b = poly[(i + 1) % n]
        total += a["x"] * b["y"] - b["x"] * a["y"]
    return total / 2.0


def _point_in_map_half_open(pt: dict[str, float], version: MapVersion) -> bool:
    dx = pt["x"] - float(version.origin_x)
    dy = pt["y"] - float(version.origin_y)
    yaw = float(version.origin_yaw or version.rotation_rad or 0.0)
    c = math.cos(-yaw)
    s = math.sin(-yaw)
    lx = c * dx - s * dy
    ly = s * dx + c * dy
    return (
        lx >= -1e-9
        and ly >= -1e-9
        and lx < float(version.width_m) - 1e-9
        and ly < float(version.height_m) - 1e-9
    )


def _convex_interior_overlap(
    poly_a: list[dict[str, float]], poly_b: list[dict[str, float]]
) -> bool:
    for poly in (poly_a, poly_b):
        n = len(poly)
        for i in range(n):
            p1 = poly[i]
            p2 = poly[(i + 1) % n]
            ax = -(p2["y"] - p1["y"])
            ay = p2["x"] - p1["x"]
            length = math.hypot(ax, ay)
            if length < 1e-12:
                continue
            nx, ny = ax / length, ay / length
            min_a = min(p["x"] * nx + p["y"] * ny for p in poly_a)
            max_a = max(p["x"] * nx + p["y"] * ny for p in poly_a)
            min_b = min(p["x"] * nx + p["y"] * ny for p in poly_b)
            max_b = max(p["x"] * nx + p["y"] * ny for p in poly_b)
            if max_a <= min_b + OVERLAP_EPS or max_b <= min_a + OVERLAP_EPS:
                return False
    return True


def compute_parking_row(
    spec: ParkingRowSpecIn,
    existing_slots: list[SceneParkingSlot],
    version: MapVersion,
) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    code_conflicts: list[str] = []

    if not (
        math.isfinite(spec.start.x)
        and math.isfinite(spec.start.y)
        and math.isfinite(spec.end.x)
        and math.isfinite(spec.end.y)
    ):
        errors.append({"code": "NON_FINITE_COORDINATE", "message": "起点或方向点包含非有限数值"})
    if not math.isfinite(spec.width_m) or spec.width_m <= 0:
        errors.append({"code": "INVALID_WIDTH", "message": "车位宽度必须为正有限值"})
    if not math.isfinite(spec.depth_m) or spec.depth_m <= 0:
        errors.append({"code": "INVALID_DEPTH", "message": "车位深度必须为正有限值"})
    if not math.isfinite(spec.pitch_m) or spec.pitch_m < spec.width_m - 1e-9:
        errors.append({"code": "INVALID_PITCH", "message": "车位节距必须大于等于车位宽度"})
    if spec.count < 1 or spec.count > MAX_ROW_SLOTS:
        errors.append({"code": "INVALID_COUNT", "message": f"车位数量必须为 1..{MAX_ROW_SLOTS}"})
    if spec.side not in (1, -1):
        errors.append({"code": "INVALID_SIDE", "message": "朝向 side 必须为 +1 或 -1"})
    if spec.start_number < 0:
        errors.append({"code": "INVALID_START_NUMBER", "message": "起始编号必须为非负整数"})

    dx = spec.end.x - spec.start.x
    dy = spec.end.y - spec.start.y
    length = math.hypot(dx, dy)
    if not math.isfinite(length) or length < DIR_EPS:
        errors.append({"code": "ZERO_DIRECTION_VECTOR", "message": "起点与方向点重合"})

    if errors:
        return {"ok": False, "slots": [], "errors": errors, "code_conflicts": []}

    ux, uy = dx / length, dy / length
    vx, vy = spec.side * (-uy), spec.side * ux
    yaw = _normalize_yaw(math.atan2(vy, vx))
    existing_codes = {s.code for s in existing_slots}
    generated: list[dict[str, Any]] = []

    for i in range(spec.count):
        ax = spec.start.x + i * spec.pitch_m * ux
        ay = spec.start.y + i * spec.pitch_m * uy
        p0 = {"x": ax, "y": ay}
        p1 = {"x": ax + spec.width_m * ux, "y": ay + spec.width_m * uy}
        p2 = {
            "x": ax + spec.width_m * ux + spec.depth_m * vx,
            "y": ay + spec.width_m * uy + spec.depth_m * vy,
        }
        p3 = {"x": ax + spec.depth_m * vx, "y": ay + spec.depth_m * vy}
        poly = [p0, p1, p2, p3]
        if _polygon_area(poly) < 0:
            poly = [p0, p3, p2, p1]
        cx = ax + 0.5 * spec.width_m * ux + 0.5 * spec.depth_m * vx
        cy = ay + 0.5 * spec.width_m * uy + 0.5 * spec.depth_m * vy
        code = f"{spec.prefix}{str(spec.start_number + i).zfill(spec.pad_width)}"

        if any(not _point_in_map_half_open(pt, version) for pt in poly):
            errors.append(
                {
                    "code": "OUT_OF_MAP_BOUNDS",
                    "message": f"车位 {code} 超出地图半开边界",
                    "slot_code": code,
                    "index": i,
                }
            )
        if code in existing_codes:
            code_conflicts.append(code)
            errors.append(
                {
                    "code": "SLOT_CODE_CONFLICT",
                    "message": f"车位编号 {code} 与已有车位冲突",
                    "slot_code": code,
                    "index": i,
                }
            )
        for ex in existing_slots:
            if len(ex.polygon_json or []) >= 3 and _convex_interior_overlap(poly, ex.polygon_json):
                errors.append(
                    {
                        "code": "SLOT_OVERLAP",
                        "message": f"车位 {code} 与已有车位 {ex.code} 存在实质重叠",
                        "slot_code": code,
                        "index": i,
                    }
                )
                break

        generated.append(
            {
                "slot_id": str(uuid4()),
                "code": code,
                "polygon": poly,
                "center_x": cx,
                "center_y": cy,
                "center_yaw": yaw,
                "enabled": True,
            }
        )

    return {
        "ok": len(errors) == 0,
        "slots": generated,
        "errors": errors,
        "code_conflicts": code_conflicts,
    }


def _load_visible_draft(db, auth: AuthContext, scene_id: str) -> MapVersion:
    mv = db.get(MapVersion, scene_id)
    if not mv or mv.storage_version != 2:
        raise PlatformError("SCENE_NOT_FOUND", "场景不存在", status_code=404)
    m = db.get(Map, mv.map_id)
    if not m or not map_visible(db, auth, m):
        raise PlatformError("SCENE_NOT_FOUND", "场景不存在", status_code=404)
    if mv.status != "DRAFT":
        raise PlatformError("SCENE_NOT_DRAFT", "只能编辑 DRAFT 状态的场景", status_code=409)
    return mv


@router.post("/{scene_id}/parking-rows/preview")
def preview_parking_row_endpoint(
    scene_id: str,
    payload: ParkingRowSpecIn,
    db: DbSession,
    auth: AuthContext = Depends(require_any_permission("map.edit.parking", "map.edit", "map.read")),
) -> dict[str, Any]:
    mv = _load_visible_draft(db, auth, scene_id)
    existing = db.scalars(
        select(SceneParkingSlot).where(SceneParkingSlot.map_version_id == mv.id)
    ).all()
    return compute_parking_row(payload, list(existing), mv)


@router.post("/{scene_id}/parking-rows/apply")
def apply_parking_row_endpoint(
    scene_id: str,
    payload: ParkingRowApplyIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_any_permission("map.edit.parking", "map.edit")),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    mv = _load_visible_draft(db, auth, scene_id)
    endpoint = f"/scenes/{scene_id}/parking-rows/apply"
    body = payload.model_dump()
    if idempotency_key:
        cached = lookup(db, actor_id=auth.user.id, endpoint=endpoint, key=idempotency_key, payload=body)
        if cached:
            return cached.response_json

    existing = db.scalars(
        select(SceneParkingSlot).where(SceneParkingSlot.map_version_id == mv.id)
    ).all()
    result = compute_parking_row(payload, list(existing), mv)
    if not result["ok"]:
        raise PlatformError(
            result["errors"][0]["code"],
            result["errors"][0]["message"],
            status_code=422,
            details={"errors": result["errors"], "code_conflicts": result["code_conflicts"]},
        )

    # Atomic CAS revision bump
    res = db.execute(
        update(MapVersion)
        .where(
            MapVersion.id == mv.id,
            MapVersion.revision == payload.expected_revision,
            MapVersion.status == "DRAFT",
        )
        .values(revision=MapVersion.revision + 1)
    )
    if res.rowcount != 1:
        raise PlatformError("REVISION_CONFLICT", "场景草稿版本已过期，请刷新后重试", status_code=409)

    for s in result["slots"]:
        db.add(
            SceneParkingSlot(
                map_version_id=mv.id,
                slot_uid=s["slot_id"],
                code=s["code"],
                polygon_json=s["polygon"],
                center_x=s["center_x"],
                center_y=s["center_y"],
                center_yaw=s["center_yaw"],
                enabled=True,
            )
        )

    response = {
        "scene_id": mv.id,
        "revision": payload.expected_revision + 1,
        "added_count": len(result["slots"]),
        "slots": result["slots"],
    }
    write_audit(
        db,
        action="SCENE_PARKING_ROW_APPLY",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=mv.id,
        after={"added_count": len(result["slots"]), "revision": payload.expected_revision + 1},
        **request_meta(request),
    )
    if idempotency_key:
        store(
            db,
            actor_id=auth.user.id,
            endpoint=endpoint,
            key=idempotency_key,
            payload=body,
            response=response,
            status_code=200,
        )
    db.commit()
    return response

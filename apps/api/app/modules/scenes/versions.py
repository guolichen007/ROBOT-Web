"""WEB-R3 scene version lifecycle + grid checks.

- POST /scenes/{id}/drafts: copy a PUBLISHED / ARCHIVED (or DRAFT) version into a NEW draft —
  the only way to change a published scene (published versions stay immutable; the copy shares
  the immutable navigation and display assets by reference and keeps every point/route uid, so
  a task snapshot of the old version is never affected).
- POST /scenes/{id}/archive: PUBLISHED -> ARCHIVED (refused while a vehicle has it loaded).
- GET /scenes/{id}/point-checks: per point, the navigation-grid class of the cell under its
  centre (free / occupied / unknown / outside). This is GRID validity only: it never declares a
  point reachable for the whole vehicle (traversability stays a vehicle-side verification).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core.audit import write_audit
from app.core.dependencies import AuthContext, DbSession, request_meta, require_permission
from app.core.errors import PlatformError
from app.db.models import (
    Asset,
    MapVersion,
    Robot,
    SceneCorridor,
    SceneDisplayLayer,
    SceneLoadRequest,
    SceneParkingSlot,
    ScenePoint,
    SceneRoute,
    SceneRouteCorridor,
    SceneRoutePoint,
)
from app.modules.scenes import display

router = APIRouter(prefix="/api/v1/scenes", tags=["scenes"])
CHILD_MODELS = (
    SceneParkingSlot,
    ScenePoint,
    SceneRoute,
    SceneRoutePoint,
    SceneCorridor,
    SceneRouteCorridor,
)
VERSION_COPY = (
    "map_id",
    "width_m",
    "height_m",
    "origin_x",
    "origin_y",
    "rotation_rad",
    "resolution_m_per_pixel",
    "frame_id",
    "width_px",
    "height_px",
    "occupied_thresh",
    "free_thresh",
    "negate",
    "origin_yaw",
    "nav_image_sha256",
    "nav_yaml_sha256",
    "nav_image_asset_id",
    "nav_yaml_asset_id",
    "nav_map_checksum",
)


class DraftIn(BaseModel):
    version: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,32}$")


def _row_values(row, skip: tuple[str, ...]) -> dict[str, Any]:
    return {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in skip}


@router.post("/{scene_id}/drafts", status_code=201)
def new_draft(
    scene_id: str,
    payload: DraftIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
) -> dict:
    from app.modules.scenes.router import _assert_scene_visible, _v2, scene_payload

    src = _assert_scene_visible(db, auth, _v2(db, scene_id))
    if db.scalar(
        select(MapVersion.id).where(
            MapVersion.map_id == src.map_id, MapVersion.version == payload.version
        )
    ):
        raise PlatformError("SCENE_VERSION_EXISTS", "该地图版本号已存在", status_code=409)
    row = MapVersion(
        **{k: getattr(src, k) for k in VERSION_COPY},
        version=payload.version,
        status="DRAFT",
        storage_version=2,
        revision=1,
        semantic_revision=1,
        created_by=auth.user.id,
    )
    db.add(row)
    db.flush()
    for model in CHILD_MODELS:
        for child in db.scalars(select(model).where(model.map_version_id == src.id)).all():
            values = _row_values(child, ("id", "map_version_id"))
            db.add(model(map_version_id=row.id, **values))
    db.flush()
    for layer in db.scalars(
        select(SceneDisplayLayer).where(SceneDisplayLayer.map_version_id == src.id)
    ).all():
        values = _row_values(layer, ("id", "map_version_id", "created_by", "created_at"))
        db.add(
            SceneDisplayLayer(
                map_version_id=row.id,
                created_by=auth.user.id,
                created_at=datetime.now(UTC),
                **values,
            )
        )
    write_audit(
        db,
        action="SCENE_NEW_DRAFT",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=row.id,
        after={"copied_from": src.id, "source_status": src.status, "version": payload.version},
        **request_meta(request),
    )
    db.commit()
    return scene_payload(db, row)


@router.post("/{scene_id}/archive")
def archive_scene(
    scene_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.publish")),
) -> dict:
    from app.modules.scenes.router import _v2, scene_payload

    version = _v2(db, scene_id)
    # WEB-R4 P1-01: serialised with POST /load on the version row (no archive/load race)
    db.refresh(version, with_for_update=True)
    if version.status != "PUBLISHED":
        raise PlatformError("SCENE_NOT_PUBLISHED", "只有已发布场景可以归档", status_code=409)
    in_use = db.scalar(
        select(func.count()).select_from(Robot).where(Robot.loaded_scene_version_id == scene_id)
    )
    if in_use:
        raise PlatformError("SCENE_IN_USE", "车辆已加载该场景，不能归档", status_code=409)
    pending = db.scalar(
        select(func.count())
        .select_from(SceneLoadRequest)
        .where(
            SceneLoadRequest.map_version_id == scene_id,
            SceneLoadRequest.state == "PENDING",
            SceneLoadRequest.expires_at >= datetime.now(UTC),
        )
    )
    if pending:
        raise PlatformError(
            "SCENE_LOAD_PENDING", "该场景有进行中的加载请求，不能归档", status_code=409
        )
    version.status = "ARCHIVED"
    write_audit(
        db,
        action="SCENE_ARCHIVE",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=scene_id,
        **request_meta(request),
    )
    db.commit()
    return scene_payload(db, version)


_GRID_CACHE: dict[str, tuple[display.Grey, bytes]] = {}


def _classes(db, version: MapVersion) -> tuple[display.Grey, bytes]:
    from app.modules.scenes.console import _asset_bytes

    key = ":".join(
        str(v)
        for v in (
            version.nav_image_sha256,
            version.negate,
            version.occupied_thresh,
            version.free_thresh,
        )
    )
    hit = _GRID_CACHE.get(key)
    if hit is not None:
        return hit
    asset = db.get(Asset, version.nav_image_asset_id) if version.nav_image_asset_id else None
    data = _asset_bytes(asset, "NAV_IMAGE_MISSING")
    fmt = "pgm" if asset is not None and asset.mime_type.endswith("pgm") else "png"
    grey = display.nav_grey(data, fmt)
    classes = display.classify(
        grey,
        int(version.negate or 0),
        float(version.occupied_thresh if version.occupied_thresh is not None else 0.65),
        float(version.free_thresh if version.free_thresh is not None else 0.196),
    )
    if len(_GRID_CACHE) >= 4:
        _GRID_CACHE.clear()
    _GRID_CACHE[key] = (grey, classes)
    return grey, classes


def cell_of(version: MapVersion, grey: display.Grey, classes: bytes, x: float, y: float):
    import math

    r = float(version.resolution_m_per_pixel)
    yaw = float(version.origin_yaw or 0.0)
    dx, dy = x - float(version.origin_x), y - float(version.origin_y)
    u = (dx * math.cos(yaw) + dy * math.sin(yaw)) / r
    v = grey.height - (-dx * math.sin(yaw) + dy * math.cos(yaw)) / r
    col, row = math.floor(u), math.floor(v)
    if not (0 <= col < grey.width and 0 <= row < grey.height):
        return {"col": col, "row": row, "cell": "outside"}
    return {"col": col, "row": row, "cell": display.CLASS_NAMES[classes[row * grey.width + col]]}


@router.get("/{scene_id}/point-checks")
def point_checks(
    scene_id: str, db: DbSession, _: AuthContext = Depends(require_permission("map.read"))
) -> dict:
    from app.modules.scenes.router import _v2

    version = _v2(db, scene_id)
    grey, classes = _classes(db, version)
    points = db.scalars(
        select(ScenePoint).where(ScenePoint.map_version_id == scene_id).order_by(ScenePoint.code)
    ).all()
    return {
        "scene_id": scene_id,
        "rule": "GRID_CELL_UNDER_POINT_CENTER",
        "note": "仅栅格中心分类；不代表整车可到达或可原地旋转，可通行性由车端导航验证",
        "points": [
            {"point_id": p.point_uid, "code": p.code, **cell_of(version, grey, classes, p.x, p.y)}
            for p in points
        ],
    }

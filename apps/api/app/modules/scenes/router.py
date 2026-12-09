"""WEB-R1B V2.1 scene persistence (storage_version=2). Batch 1: import / read / save / delete.

Single write authority for storage_version=2 versions: this router. The legacy /parking-slots,
/inspection-points, /trajectories writers refuse them (app/modules/maps/router.py:draft()).
Concurrency: every write is one transaction that first runs
  UPDATE map_versions SET revision=revision+1 WHERE id=? AND revision=? AND status='DRAFT'
so a stale editor gets 409 REVISION_CONFLICT and nothing is written (no silent overwrite).
Cross-version references are additionally impossible at the DB level (composite FKs, 0011).
Publish / scene asset digest / vehicle load are NOT in this batch and are not motion authority.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.audit import write_audit
from app.core.config import get_settings
from app.core.dependencies import (
    AuthContext,
    DbSession,
    recheck_authz_in_tx,
    request_meta,
    require_any_permission,
    require_permission,
)
from app.core.errors import PlatformError
from app.core.scope import (
    allowed_direct_robot_ids,
    allowed_site_ids,
    assert_robot_visible,
    map_visible,
)
from app.db.models import (
    Asset,
    Map,
    MapVersion,
    MappingSession,
    Robot,
    SceneCorridor,
    SceneDisplayLayer,
    SceneLoadRequest,
    SceneParkingSlot,
    ScenePoint,
    SceneRoute,
    SceneRouteCorridor,
    SceneRoutePoint,
    Site,
    Task,
)
from app.modules.scenes.navmap import NavMapError, bind_image, parse_map_yaml, parse_raster

router = APIRouter(prefix="/api/v1/scenes", tags=["scenes"])
TEACH_POSE_MAX_AGE_S = 2.0
LOAD_REQUEST_TTL_S = 60
CODE = r"^[A-Za-z0-9_.-]{1,64}$"
UUID = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


class PointIn(BaseModel):
    point_id: str = Field(pattern=UUID)
    code: str = Field(pattern=CODE)
    kind: Literal["INSPECTION", "FIRE_OPERATION", "RETURN_HOME", "WAITING", "TRANSIT"]
    x: float = Field(ge=-100_000, le=100_000, allow_inf_nan=False)
    y: float = Field(ge=-100_000, le=100_000, allow_inf_nan=False)
    yaw: float = Field(ge=-3.1415927, le=3.1415927, allow_inf_nan=False)
    xy_tolerance_m: float | None = Field(default=None, gt=0, le=2, allow_inf_nan=False)
    yaw_tolerance_rad: float | None = Field(default=None, gt=0, le=3.1415927, allow_inf_nan=False)
    # VEHICLE_POSE can only be produced by POST /{id}/teach (server reads the live pose itself)
    taught_from: Literal["MANUAL_INPUT", "MAP_CLICK", "VEHICLE_POSE"] = "MANUAL_INPUT"
    # WEB-R1C: same-version slot reference by slot_id (composite FK, 0012)
    slot_id: str | None = Field(default=None, pattern=UUID)
    parking_slot_code: str | None = None

    @field_validator("parking_slot_code")
    @classmethod
    def slot_by_id_only(cls, value: str | None) -> str | None:
        if value:
            raise ValueError("reference parking slots by slot_id (same scene version)")
        return value


class XYIn(BaseModel):
    x: float = Field(ge=-100_000, le=100_000, allow_inf_nan=False)
    y: float = Field(ge=-100_000, le=100_000, allow_inf_nan=False)


class SlotIn(BaseModel):
    slot_id: str = Field(pattern=UUID)
    code: str = Field(pattern=CODE)
    polygon: list[XYIn] = Field(min_length=3, max_length=64)
    center_x: float = Field(ge=-100_000, le=100_000, allow_inf_nan=False)
    center_y: float = Field(ge=-100_000, le=100_000, allow_inf_nan=False)
    center_yaw: float = Field(ge=-3.1415927, le=3.1415927, allow_inf_nan=False)
    enabled: bool = True


class CorridorIn(BaseModel):
    corridor_id: str = Field(pattern=UUID)
    code: str = Field(pattern=CODE)
    kind: Literal["RIGHT_LANE"] = "RIGHT_LANE"
    centerline: list[XYIn] = Field(min_length=2, max_length=2000)
    width_m: float = Field(ge=0.5, le=10, allow_inf_nan=False)


class RoutePointIn(BaseModel):
    point_id: str = Field(pattern=UUID)
    # WEB-R1C: no default — every waypoint states its arrival explicitly, so a client can never
    # silently degrade an intermediate STOP to PASS_THROUGH by omitting the field
    arrival: Literal["PASS_THROUGH", "STOP"]


class RouteIn(BaseModel):
    route_id: str = Field(pattern=UUID)
    code: str = Field(pattern=CODE)
    closed: bool = False
    points: list[RoutePointIn] = Field(min_length=2, max_length=2000)
    corridor_ids: list[str] = Field(default_factory=list, max_length=200)


class SaveIn(BaseModel):
    expected_revision: int = Field(ge=1)
    points: list[PointIn] = Field(max_length=2000)
    routes: list[RouteIn] = Field(max_length=200)
    parking_slots: list[SlotIn] = Field(default_factory=list, max_length=2000)
    corridors: list[CorridorIn] = Field(default_factory=list, max_length=200)


class RevisionIn(BaseModel):
    expected_revision: int = Field(ge=1)


def _v2(db, version_id: str) -> MapVersion:
    version = db.get(MapVersion, version_id)
    if version is None:
        raise PlatformError("SCENE_NOT_FOUND", "场景版本不存在", status_code=404)
    if version.storage_version != 2:
        raise PlatformError(
            "LEGACY_STORAGE_VERSION", "该地图版本为旧存储格式（storage_version=1）", status_code=409
        )
    return version


def _bump(db, version_id: str, expected: int) -> int:
    """Atomic optimistic lock + DRAFT guard. Must be the first write of the transaction."""
    result = db.execute(
        update(MapVersion)
        .where(
            MapVersion.id == version_id,
            MapVersion.revision == expected,
            MapVersion.status == "DRAFT",
            MapVersion.storage_version == 2,
        )
        .values(revision=MapVersion.revision + 1)
        .returning(MapVersion.revision)
    ).first()
    if result is None:
        db.rollback()
        current = db.get(MapVersion, version_id)
        if current is None:
            raise PlatformError("SCENE_NOT_FOUND", "场景版本不存在", status_code=404)
        if current.status != "DRAFT":
            raise PlatformError("SCENE_NOT_DRAFT", "已发布/归档场景不可修改", status_code=409)
        raise PlatformError(
            "REVISION_CONFLICT",
            "场景已被他人修改，请重新加载后再保存",
            status_code=409,
            details={"expected_revision": expected, "current_revision": current.revision},
        )
    return int(result[0])


def scene_payload(db, version: MapVersion) -> dict[str, Any]:
    points = db.scalars(
        select(ScenePoint).where(ScenePoint.map_version_id == version.id).order_by(ScenePoint.code)
    ).all()
    routes = db.scalars(
        select(SceneRoute).where(SceneRoute.map_version_id == version.id).order_by(SceneRoute.code)
    ).all()
    refs = db.scalars(
        select(SceneRoutePoint)
        .where(SceneRoutePoint.map_version_id == version.id)
        .order_by(SceneRoutePoint.route_uid, SceneRoutePoint.seq)
    ).all()
    by_route: dict[str, list[dict[str, str]]] = {}
    for ref in refs:
        by_route.setdefault(ref.route_uid, []).append(
            {"point_id": ref.point_uid, "arrival": ref.arrival}
        )
    slots = db.scalars(
        select(SceneParkingSlot)
        .where(SceneParkingSlot.map_version_id == version.id)
        .order_by(SceneParkingSlot.code)
    ).all()
    corridors = db.scalars(
        select(SceneCorridor)
        .where(SceneCorridor.map_version_id == version.id)
        .order_by(SceneCorridor.code)
    ).all()
    route_corridors: dict[str, list[str]] = {}
    for rc in db.scalars(
        select(SceneRouteCorridor)
        .where(SceneRouteCorridor.map_version_id == version.id)
        .order_by(SceneRouteCorridor.route_uid, SceneRouteCorridor.seq)
    ).all():
        route_corridors.setdefault(rc.route_uid, []).append(rc.corridor_uid)
    map_row = db.get(Map, version.map_id)
    return {
        "scene_id": version.id,
        "map_id": version.map_id,
        "site_id": map_row.site_id if map_row else None,
        "map_code": map_row.code if map_row else None,
        "source_map_code": (
            map_row.source_map_code
            if map_row and map_row.source_map_code
            else (map_row.code if map_row else None)
        ),
        "mapping_session_id": map_row.mapping_session_id if map_row else None,
        "robot_id": map_row.robot_id if map_row else None,
        "version": version.version,
        "status": version.status,
        "storage_version": version.storage_version,
        "revision": version.revision,
        "traversability": version.traversability,
        "scene_digest": version.scene_digest,
        "published_at": version.published_at.isoformat() if version.published_at else None,
        "manifest_url": (
            f"/api/v1/scenes/{version.id}/manifest" if version.scene_asset_id else None
        ),
        "parking_slots": [
            {
                "slot_id": s.slot_uid,
                "code": s.code,
                "polygon": s.polygon_json,
                "center_x": s.center_x,
                "center_y": s.center_y,
                "center_yaw": s.center_yaw,
                "enabled": s.enabled,
            }
            for s in slots
        ],
        "corridors": [
            {
                "corridor_id": c.corridor_uid,
                "code": c.code,
                "kind": c.kind,
                "centerline": c.centerline_json,
                "width_m": c.width_m,
            }
            for c in corridors
        ],
        "nav_map": {
            "resolution_m_per_px": version.resolution_m_per_pixel,
            "origin": {"x": version.origin_x, "y": version.origin_y, "yaw": version.origin_yaw},
            "width_px": version.width_px,
            "height_px": version.height_px,
            "occupied_thresh": version.occupied_thresh,
            "free_thresh": version.free_thresh,
            "negate": version.negate,
            "image_sha256": version.nav_image_sha256,
            "yaml_sha256": version.nav_yaml_sha256,
            "map_checksum": version.nav_map_checksum,
            "image_url": f"/api/v1/scenes/{version.id}/nav-image",
        },
        "points": [
            {
                "point_id": p.point_uid,
                "code": p.code,
                "kind": p.kind,
                "x": p.x,
                "y": p.y,
                "yaw": p.yaw,
                "xy_tolerance_m": p.xy_tolerance_m,
                "yaw_tolerance_rad": p.yaw_tolerance_rad,
                "taught_from": p.taught_from,
                "slot_id": p.slot_uid,
            }
            for p in points
        ],
        "routes": [
            {
                "route_id": r.route_uid,
                "code": r.code,
                "closed": r.closed,
                "points": by_route.get(r.route_uid, []),
                "corridor_ids": route_corridors.get(r.route_uid, []),
            }
            for r in routes
        ],
        # WEB-R2: verified presentation layers (never part of the manifest / digest)
        "display_layers": _display_layers(db, version.id),
    }


def _display_layers(db, version_id: str) -> list[dict[str, Any]]:
    from app.modules.scenes.console import display_layers

    return display_layers(db, version_id)


def _store_asset(
    db, auth: AuthContext, name: str, content: bytes, mime: str, written: list[Path]
) -> Asset:
    """Write an asset file atomically (tmp + fsync + rename) and record it in `written`, so the
    caller can remove every file of a transaction that does not commit (no orphan files)."""
    import os

    settings = get_settings()
    root = settings.asset_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    suffix = Path(name).suffix.lower()
    target = (root / f"{uuid4().hex}{suffix}").resolve()
    if root not in target.parents:
        raise PlatformError("ASSET_PATH_INVALID", "非法文件路径", status_code=400)
    tmp = target.with_name(target.name + ".part")
    try:
        with open(tmp, "xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise PlatformError(
            "ASSET_WRITE_FAILED", "地图文件写入失败，未导入", status_code=500
        ) from exc
    written.append(target)
    row = Asset(
        object_name=target.name,
        original_filename=Path(name).name,
        mime_type=mime,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        created_by=auth.user.id,
    )
    db.add(row)
    db.flush()
    return row


@router.post("/import", status_code=201)
async def import_nav_map(
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_any_permission("map.asset.upload", "map.edit")),
    site_id: str = Form(...),
    map_code: str = Form(..., pattern=CODE),
    version: str = Form(..., pattern=r"^[A-Za-z0-9_.-]{1,32}$"),
    yaml_file: UploadFile = File(...),
    image_file: UploadFile = File(...),
    mapping_session_id: str | None = Form(default=None),
    expected_session_revision: int | None = Form(default=None),
    expected_context_revision: int | None = Form(default=None),
) -> dict:
    """YAML + PGM/PNG → new DRAFT scene (storage_version=2). Server-side validation is final."""
    settings = get_settings()
    sites = allowed_site_ids(db, auth)
    if sites is not None and site_id not in sites:
        # Check if user has direct robot access via mapping_session_id; otherwise 404
        if not mapping_session_id:
            raise PlatformError("SITE_NOT_FOUND", "站点不存在", status_code=404)
    if db.get(Site, site_id) is None:
        raise PlatformError("SITE_NOT_FOUND", "站点不存在", status_code=404)
    yaml_bytes = await yaml_file.read(64 * 1024 + 1)
    image_bytes = await image_file.read(settings.upload_max_bytes + 1)
    try:
        meta = parse_map_yaml(yaml_bytes)
        bind_image(meta, image_file.filename or "")
        raster = parse_raster(image_file.filename or "", image_bytes, settings.upload_max_bytes)
    except NavMapError as exc:
        raise PlatformError(exc.code, f"导航地图被拒绝：{exc}", status_code=422) from exc
    written: list[Path] = []
    try:
        return _import_tx(
            request,
            db,
            auth,
            site_id,
            map_code,
            version,
            meta,
            raster,
            image_file.filename or "map",
            image_bytes,
            yaml_file.filename or "map.yaml",
            yaml_bytes,
            written,
            mapping_session_id=mapping_session_id,
            expected_session_revision=expected_session_revision,
            expected_context_revision=expected_context_revision,
        )
    except BaseException:
        # WEB-R1C: any failure before commit (duplicate version, DB error, write error) removes
        # every file this import wrote — the DB rolled back, so they would be orphans
        db.rollback()
        for path in written:
            path.unlink(missing_ok=True)
        raise


def _import_tx(
    request,
    db,
    auth,
    site_id,
    map_code,
    version,
    meta,
    raster,
    image_name,
    image_bytes,
    yaml_name,
    yaml_bytes,
    written: list[Path],
    *,
    mapping_session_id: str | None = None,
    expected_session_revision: int | None = None,
    expected_context_revision: int | None = None,
) -> dict:
    session_row: MappingSession | None = None
    if mapping_session_id:
        # R002 B1 (01 §2.1): Independent session map identity. NEVER reuse a legacy Map
        # by (site_id, map_code). Lock order: Authz -> Robot -> MappingSession.
        actor_ctx = recheck_authz_in_tx(db, auth)
        session_row = db.get(MappingSession, mapping_session_id)
        if not session_row:
            raise PlatformError("RESOURCE_NOT_FOUND", "建图会话不存在", status_code=404)
        robot_stmt = select(Robot).where(Robot.id == session_row.robot_id)
        if db.get_bind().dialect.name == "postgresql":
            robot_stmt = robot_stmt.with_for_update()
        robot_row = db.scalar(robot_stmt)
        if not robot_row:
            raise PlatformError("RESOURCE_NOT_FOUND", "机器人不存在", status_code=404)
        assert_robot_visible(db, actor_ctx, robot_row)

        sess_stmt = select(MappingSession).where(MappingSession.id == mapping_session_id)
        if db.get_bind().dialect.name == "postgresql":
            sess_stmt = sess_stmt.with_for_update()
        session_row = db.scalar(sess_stmt)
        if not session_row:
            raise PlatformError("RESOURCE_NOT_FOUND", "建图会话不存在", status_code=404)
        if session_row.site_id != site_id:
            raise PlatformError("SESSION_SITE_MISMATCH", "站点与建图会话归属不一致", status_code=409)
        if session_row.status in ("REJECTED", "ABORTED", "CLOSED"):
            raise PlatformError("SESSION_TERMINAL", "已终态建图会话拒绝导入地图", status_code=409)
        if not robot_row.boot_id or session_row.boot_id != robot_row.boot_id:
            raise PlatformError("BOOT_ID_MISMATCH", "建图会话与车辆当前可信 boot_id 不一致", status_code=409)
        if robot_row.current_mapping_session_id != session_row.id:
            raise PlatformError("SESSION_NOT_CURRENT", "建图会话已非当前活动会话", status_code=409)
        # Q07 (MAP-16..26): New session mode MUST supply explicit CAS revisions and be SEALED/UPLOADING.
        if expected_session_revision is None or expected_context_revision is None:
            raise PlatformError(
                "CAS_REVISIONS_REQUIRED",
                "建图会话导入必须显式提供 expected_session_revision 与 expected_context_revision",
                status_code=422,
            )
        if session_row.status not in ("SEALED", "UPLOADING"):
            raise PlatformError(
                "SESSION_NOT_SEALED",
                f"建图会话当前状态 {session_row.status} 未封存，禁止直接导入地图",
                status_code=409,
            )
        if int(session_row.session_revision or 1) != expected_session_revision:
            raise PlatformError("SESSION_REVISION_CONFLICT", "建图会话版本冲突", status_code=409)
        if int(robot_row.context_revision or 0) != expected_context_revision:
            raise PlatformError("CONTEXT_REVISION_CONFLICT", "车辆上下文版本冲突", status_code=409)
        # Q07: Verify sealed manifest integrity against actual uploaded bytes
        if not session_row.manifest_sha256:
            raise PlatformError("MANIFEST_MISSING", "建图会话缺少封存 manifest 摘要", status_code=422)
        actual_img_sha = hashlib.sha256(image_bytes).hexdigest()
        actual_yaml_sha = hashlib.sha256(yaml_bytes).hexdigest()
        manifest_obj = session_row.manifest_json or {}
        if isinstance(manifest_obj, dict):
            exp_img = manifest_obj.get("nav_image_sha256") or manifest_obj.get("image_sha256")
            exp_yaml = manifest_obj.get("nav_yaml_sha256") or manifest_obj.get("yaml_sha256")
            if exp_img and str(exp_img) != actual_img_sha:
                raise PlatformError(
                    "MANIFEST_DIGEST_MISMATCH",
                    "上传导航栅格字节与封存 manifest 摘要不一致",
                    status_code=422,
                )
            if exp_yaml and str(exp_yaml) != actual_yaml_sha:
                raise PlatformError(
                    "MANIFEST_DIGEST_MISMATCH",
                    "上传导航 YAML 字节与封存 manifest 摘要不一致",
                    status_code=422,
                )

        internal_code = f"m-{session_row.id.replace('-', '')}"
        map_row = db.scalar(select(Map).where(Map.mapping_session_id == session_row.id))
        if map_row is not None and db.scalar(
            select(MapVersion.id).where(MapVersion.map_id == map_row.id, MapVersion.version == version)
        ):
            raise PlatformError("SCENE_VERSION_EXISTS", "该地图版本号已存在", status_code=409)
        if map_row is None:
            map_row = Map(
                site_id=site_id,
                code=internal_code,
                name=map_code,
                source_map_code=map_code,
                mapping_session_id=session_row.id,
                robot_id=session_row.robot_id,
            )
            db.add(map_row)
            db.flush()
        session_row.status = "INGESTED"
        session_row.session_revision = int(session_row.session_revision or 1) + 1
    else:
        # Legacy compatibility mode: NEVER allow colliding with or hitting session-isolated m-... maps (Q07)
        if str(map_code).startswith("m-"):
            raise PlatformError(
                "SESSION_MAP_CODE_RESERVED",
                "内部会话地图前缀 m- 仅允许通过建图会话导入",
                status_code=409,
            )
        map_row = db.scalar(select(Map).where(Map.site_id == site_id, Map.code == map_code))
        if map_row is not None and map_row.mapping_session_id is not None:
            raise PlatformError(
                "SESSION_MAP_ISOLATED",
                "旧版导入路径不得命中已隔离的建图会话地图",
                status_code=409,
            )
        if map_row is not None and db.scalar(
            select(MapVersion.id).where(MapVersion.map_id == map_row.id, MapVersion.version == version)
        ):
            raise PlatformError("SCENE_VERSION_EXISTS", "该地图版本号已存在", status_code=409)
        if map_row is None:
            # concurrent first imports of the same map race here: the loser re-reads the winner's
            # row inside a savepoint instead of failing the whole request (found by R1C race test)
            try:
                with db.begin_nested():
                    map_row = Map(
                        site_id=site_id,
                        code=map_code,
                        name=map_code,
                        source_map_code=map_code,
                    )
                    db.add(map_row)
                    db.flush()
            except IntegrityError:
                map_row = db.scalar(select(Map).where(Map.site_id == site_id, Map.code == map_code))
                if map_row is None:
                    raise
    image_asset = _store_asset(db, auth, image_name, image_bytes, f"image/x-{raster.fmt}", written)
    yaml_asset = _store_asset(db, auth, yaml_name, yaml_bytes, "text/yaml", written)
    row = MapVersion(
        map_id=map_row.id,
        version=version,
        status="DRAFT",
        storage_version=2,
        revision=1,
        semantic_revision=1,
        width_m=raster.width * meta.resolution,
        height_m=raster.height * meta.resolution,
        origin_x=meta.origin_x,
        origin_y=meta.origin_y,
        origin_yaw=meta.origin_yaw,
        rotation_rad=0.0,
        resolution_m_per_pixel=meta.resolution,
        frame_id="map",
        width_px=raster.width,
        height_px=raster.height,
        occupied_thresh=meta.occupied_thresh,
        free_thresh=meta.free_thresh,
        negate=meta.negate,
        nav_image_sha256=image_asset.sha256,
        nav_yaml_sha256=yaml_asset.sha256,
        nav_image_asset_id=image_asset.id,
        nav_yaml_asset_id=yaml_asset.id,
        created_by=auth.user.id,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError as exc:  # concurrent import of the same version
        raise PlatformError("SCENE_VERSION_EXISTS", "该地图版本号已存在", status_code=409) from exc
    write_audit(
        db,
        action="SCENE_IMPORT",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=row.id,
        after={"image_sha256": image_asset.sha256, "yaml_sha256": yaml_asset.sha256},
        **request_meta(request),
    )
    db.commit()
    return scene_payload(db, row)


def _assert_scene_visible(db, auth: AuthContext, version: MapVersion) -> MapVersion:
    map_row = db.get(Map, version.map_id)
    if not map_row or not map_visible(db, auth, map_row):
        raise PlatformError("SCENE_NOT_FOUND", "场景不存在", status_code=404)
    return version


@router.get("/{scene_id}")
def read_scene(
    scene_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("map.read"))
) -> dict:
    return scene_payload(db, _assert_scene_visible(db, auth, _v2(db, scene_id)))


@router.get("/{scene_id}/nav-image")
def nav_image(
    scene_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("map.read"))
):
    from fastapi.responses import FileResponse

    version = _assert_scene_visible(db, auth, _v2(db, scene_id))
    asset = db.get(Asset, version.nav_image_asset_id) if version.nav_image_asset_id else None
    if asset is None:
        raise PlatformError("NAV_IMAGE_MISSING", "导航地图图像缺失", status_code=404)
    root = get_settings().asset_root.resolve()
    path = (root / asset.object_name).resolve()
    if root not in path.parents or not path.exists():
        raise PlatformError("NAV_IMAGE_MISSING", "导航地图图像缺失", status_code=404)
    return FileResponse(
        path, media_type="application/octet-stream", filename=asset.original_filename
    )


def _validate(payload: SaveIn) -> None:
    ids = [p.point_id for p in payload.points]
    codes = [p.code for p in payload.points]
    if len(set(ids)) != len(ids) or len(set(codes)) != len(codes):
        raise PlatformError("DUPLICATE_POINT", "点位 ID 或编号重复", status_code=422)
    rids = [r.route_id for r in payload.routes]
    rcodes = [r.code for r in payload.routes]
    if len(set(rids)) != len(rids) or len(set(rcodes)) != len(rcodes):
        raise PlatformError("DUPLICATE_ROUTE", "路线 ID 或编号重复", status_code=422)
    sids = [s.slot_id for s in payload.parking_slots]
    scodes = [s.code for s in payload.parking_slots]
    if len(set(sids)) != len(sids) or len(set(scodes)) != len(scodes):
        raise PlatformError("DUPLICATE_SLOT", "车位 ID 或编号重复", status_code=422)
    # W1 §5.2: ring geometry is rejected at save time (duplicate vertex / self-intersection /
    # zero area); the same shared rule runs again inside the publish digest path.
    from services.contracts_v21 import polygon_ring_issues

    for slot in payload.parking_slots:
        issues = polygon_ring_issues([{"x": v.x, "y": v.y} for v in slot.polygon], slot.code)
        if issues:
            raise PlatformError(issues[0]["code"], f"车位 {slot.code} 多边形无效", status_code=422)
    cids = [c.corridor_id for c in payload.corridors]
    ccodes = [c.code for c in payload.corridors]
    if len(set(cids)) != len(cids) or len(set(ccodes)) != len(ccodes):
        raise PlatformError("DUPLICATE_CORRIDOR", "走廊 ID 或编号重复", status_code=422)
    for corridor in payload.corridors:
        line = corridor.centerline
        if any(
            math.hypot(b.x - a.x, b.y - a.y) < 1e-3 for a, b in zip(line, line[1:], strict=False)
        ):
            raise PlatformError("CORRIDOR_ZERO_LENGTH_SEGMENT", corridor.code, status_code=422)
    known_slots = set(sids)
    for p in payload.points:
        if p.slot_id and p.slot_id not in known_slots:
            raise PlatformError("POINT_SLOT_REF_MISSING", p.code, status_code=422)
    known = set(ids)
    known_corridors = set(cids)
    for route in payload.routes:
        refs = [ref.point_id for ref in route.points]
        missing = [ref for ref in refs if ref not in known]
        if missing:
            raise PlatformError(
                "ROUTE_POINT_REF_MISSING",
                f"路线 {route.code} 引用了不存在的点位",
                status_code=422,
                details={"route": route.code, "missing": missing},
            )
        if any(a == b for a, b in zip(refs, refs[1:], strict=False)):
            raise PlatformError("ROUTE_REPEATED_ADJACENT_POINT", route.code, status_code=422)
        if route.points[-1].arrival != "STOP":
            # contract: a route must end in a must-reach STOP (success anchor)
            raise PlatformError("ROUTE_FINAL_WAYPOINT_NOT_STOP", route.code, status_code=422)
        missing_c = [c for c in route.corridor_ids if c not in known_corridors]
        if missing_c:
            raise PlatformError("ROUTE_CORRIDOR_REF_MISSING", route.code, status_code=422)


def _write_children(db, scene_id: str, payload: SaveIn, taught: dict[str, str]) -> None:
    """Replace every child row of a DRAFT version (same transaction as the revision bump)."""
    for model in (
        SceneRouteCorridor,
        SceneRoutePoint,
        SceneRoute,
        ScenePoint,
        SceneCorridor,
        SceneParkingSlot,
    ):
        db.execute(delete(model).where(model.map_version_id == scene_id))
    for s in payload.parking_slots:
        db.add(
            SceneParkingSlot(
                map_version_id=scene_id,
                slot_uid=s.slot_id,
                code=s.code,
                polygon_json=[{"x": v.x, "y": v.y} for v in s.polygon],
                center_x=s.center_x,
                center_y=s.center_y,
                center_yaw=s.center_yaw,
                enabled=s.enabled,
            )
        )
    for c in payload.corridors:
        db.add(
            SceneCorridor(
                map_version_id=scene_id,
                corridor_uid=c.corridor_id,
                code=c.code,
                kind=c.kind,
                centerline_json=[{"x": v.x, "y": v.y} for v in c.centerline],
                width_m=c.width_m,
            )
        )
    db.flush()
    for p in payload.points:
        # provenance: VEHICLE_POSE is kept only for points the server itself taught
        source = p.taught_from
        if source == "VEHICLE_POSE" and taught.get(p.point_id) != "VEHICLE_POSE":
            source = "MANUAL_INPUT"
        db.add(
            ScenePoint(
                map_version_id=scene_id,
                point_uid=p.point_id,
                code=p.code,
                kind=p.kind,
                x=p.x,
                y=p.y,
                yaw=p.yaw,
                xy_tolerance_m=p.xy_tolerance_m,
                yaw_tolerance_rad=p.yaw_tolerance_rad,
                taught_from=source,
                slot_uid=p.slot_id,
            )
        )
    db.flush()
    for r in payload.routes:
        db.add(
            SceneRoute(map_version_id=scene_id, route_uid=r.route_id, code=r.code, closed=r.closed)
        )
    db.flush()
    for r in payload.routes:
        for seq, ref in enumerate(r.points):
            db.add(
                SceneRoutePoint(
                    map_version_id=scene_id,
                    route_uid=r.route_id,
                    seq=seq,
                    point_uid=ref.point_id,
                    arrival=ref.arrival,
                )
            )
        for seq, corridor_id in enumerate(r.corridor_ids):
            db.add(
                SceneRouteCorridor(
                    map_version_id=scene_id, route_uid=r.route_id, seq=seq, corridor_uid=corridor_id
                )
            )


def _assert_scene_put_diff_authorized(db, auth: AuthContext, scene_id: str, payload: SaveIn) -> None:
    """AUTH-29 & R6-04: Inside the CAS lock, compare existing vs target scene children by UID
    and require matching fine-grained permission for every added/modified/deleted category."""
    if "map.edit" in auth.permissions:
        return  # Legacy full-edit compatibility permission

    old_slots = {
        s.slot_uid: (
            s.code,
            s.polygon_json,
            round(float(s.center_x), 6),
            round(float(s.center_y), 6),
            round(float(s.center_yaw), 6),
            bool(s.enabled),
        )
        for s in db.scalars(
            select(SceneParkingSlot).where(SceneParkingSlot.map_version_id == scene_id)
        ).all()
    }
    new_slots = {
        s.slot_id: (
            s.code,
            [{"x": v.x, "y": v.y} for v in s.polygon],
            round(float(s.center_x), 6),
            round(float(s.center_y), 6),
            round(float(s.center_yaw), 6),
            bool(s.enabled),
        )
        for s in payload.parking_slots
    }
    if old_slots != new_slots and "map.edit.parking" not in auth.permissions:
        raise PlatformError(
            "PERMISSION_DENIED",
            "修改或删除车位需要 map.edit.parking 权限",
            status_code=403,
            details={"permission": "map.edit.parking"},
        )

    old_points = {
        p.point_uid: (
            p.code,
            p.kind,
            round(float(p.x), 6),
            round(float(p.y), 6),
            round(float(p.yaw), 6),
            p.xy_tolerance_m,
            p.yaw_tolerance_rad,
            p.slot_uid,
        )
        for p in db.scalars(
            select(ScenePoint).where(ScenePoint.map_version_id == scene_id)
        ).all()
    }
    new_points = {
        p.point_id: (
            p.code,
            p.kind,
            round(float(p.x), 6),
            round(float(p.y), 6),
            round(float(p.yaw), 6),
            p.xy_tolerance_m,
            p.yaw_tolerance_rad,
            p.slot_id,
        )
        for p in payload.points
    }
    if old_points != new_points and "map.edit.points" not in auth.permissions:
        raise PlatformError(
            "PERMISSION_DENIED",
            "修改或删除点位需要 map.edit.points 权限",
            status_code=403,
            details={"permission": "map.edit.points"},
        )

    old_route_pts: dict[str, list[tuple[str, str]]] = {}
    for rp in db.scalars(
        select(SceneRoutePoint)
        .where(SceneRoutePoint.map_version_id == scene_id)
        .order_by(SceneRoutePoint.route_uid, SceneRoutePoint.seq)
    ).all():
        old_route_pts.setdefault(rp.route_uid, []).append((rp.point_uid, rp.arrival))
    old_route_corrs: dict[str, list[str]] = {}
    for rc in db.scalars(
        select(SceneRouteCorridor)
        .where(SceneRouteCorridor.map_version_id == scene_id)
        .order_by(SceneRouteCorridor.route_uid, SceneRouteCorridor.seq)
    ).all():
        old_route_corrs.setdefault(rc.route_uid, []).append(rc.corridor_uid)
    old_routes = {
        r.route_uid: (
            r.code,
            bool(r.closed),
            old_route_pts.get(r.route_uid, []),
            old_route_corrs.get(r.route_uid, []),
        )
        for r in db.scalars(
            select(SceneRoute).where(SceneRoute.map_version_id == scene_id)
        ).all()
    }
    new_routes = {
        r.route_id: (
            r.code,
            bool(r.closed),
            [(ref.point_id, ref.arrival) for ref in r.points],
            list(r.corridor_ids),
        )
        for r in payload.routes
    }
    old_corridors = {
        c.corridor_uid: (c.code, c.kind, c.centerline_json, round(float(c.width_m), 6))
        for c in db.scalars(
            select(SceneCorridor).where(SceneCorridor.map_version_id == scene_id)
        ).all()
    }
    new_corridors = {
        c.corridor_id: (
            c.code,
            c.kind,
            [{"x": v.x, "y": v.y} for v in c.centerline],
            round(float(c.width_m), 6),
        )
        for c in payload.corridors
    }
    if (old_routes != new_routes or old_corridors != new_corridors) and (
        "map.edit.routes" not in auth.permissions
    ):
        raise PlatformError(
            "PERMISSION_DENIED",
            "修改或删除巡检路线/走廊需要 map.edit.routes 权限",
            status_code=403,
            details={"permission": "map.edit.routes"},
        )


@router.put("/{scene_id}")
def save_scene(
    scene_id: str,
    payload: SaveIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(
        require_any_permission("map.edit", "map.edit.parking", "map.edit.points", "map.edit.routes")
    ),
) -> dict:
    """Full draft save in ONE transaction, guarded by expected_revision (no silent overwrite)."""
    version = _assert_scene_visible(db, auth, _v2(db, scene_id))
    _validate(payload)
    # Lock draft version row and check UID-level diff authorization inside the same tx
    _assert_scene_put_diff_authorized(db, auth, version.id, payload)
    taught: dict[str, str] = {
        uid: source
        for uid, source in db.execute(
            select(ScenePoint.point_uid, ScenePoint.taught_from).where(
                ScenePoint.map_version_id == scene_id
            )
        ).tuples()
    }
    new_revision = _bump(db, scene_id, payload.expected_revision)
    _write_children(db, scene_id, payload, taught)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise PlatformError("SCENE_INTEGRITY", "场景引用不一致，未保存", status_code=422) from exc
    write_audit(
        db,
        action="SCENE_SAVE",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=scene_id,
        after={
            "revision": new_revision,
            "points": len(payload.points),
            "routes": len(payload.routes),
            "parking_slots": len(payload.parking_slots),
            "corridors": len(payload.corridors),
        },
        **request_meta(request),
    )
    try:
        db.commit()  # deferred composite FKs are verified here
    except IntegrityError as exc:
        db.rollback()
        raise PlatformError("SCENE_INTEGRITY", "场景引用不一致，未保存", status_code=422) from exc
    return scene_payload(db, _v2(db, scene_id))


@router.delete("/{scene_id}/points/{point_id}")
def delete_point(
    scene_id: str,
    point_id: str,
    payload: RevisionIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
) -> dict:
    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.edit")
    _assert_scene_visible(db, actor_ctx, _v2(db, scene_id))
    used_by = db.scalar(
        select(SceneRoutePoint.route_uid).where(
            SceneRoutePoint.map_version_id == scene_id, SceneRoutePoint.point_uid == point_id
        )
    )
    if used_by:
        raise PlatformError(
            "POINT_REFERENCED_BY_ROUTE", "点位仍被路线引用，请先从路线移除", status_code=409
        )
    new_revision = _bump(db, scene_id, payload.expected_revision)
    deleted = db.execute(
        delete(ScenePoint).where(
            ScenePoint.map_version_id == scene_id, ScenePoint.point_uid == point_id
        )
    ).rowcount
    if not deleted:
        db.rollback()
        raise PlatformError("POINT_NOT_FOUND", "点位不存在", status_code=404)
    write_audit(
        db,
        action="SCENE_POINT_DELETE",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=scene_id,
        after={"revision": new_revision, "point_id": point_id},
        **request_meta(request),
    )
    db.commit()
    return scene_payload(db, _v2(db, scene_id))


@router.delete("/{scene_id}/routes/{route_id}")
def delete_route(
    scene_id: str,
    route_id: str,
    payload: RevisionIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
) -> dict:
    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.edit")
    _assert_scene_visible(db, actor_ctx, _v2(db, scene_id))
    new_revision = _bump(db, scene_id, payload.expected_revision)
    deleted = db.execute(
        delete(SceneRoute).where(
            SceneRoute.map_version_id == scene_id, SceneRoute.route_uid == route_id
        )
    ).rowcount
    if not deleted:
        db.rollback()
        raise PlatformError("ROUTE_NOT_FOUND", "路线不存在", status_code=404)
    write_audit(
        db,
        action="SCENE_ROUTE_DELETE",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=scene_id,
        after={"revision": new_revision, "route_id": route_id},
        **request_meta(request),
    )
    db.commit()
    return scene_payload(db, _v2(db, scene_id))


# ---------------------------------------------------------------- WEB-R1C batch 2 (0012)


class ChecksumIn(BaseModel):
    expected_revision: int = Field(ge=1)
    # wire 1.3 location.map_checksum, as reported by the vehicle (algorithm is vehicle-defined)
    map_checksum: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")


@router.put("/{scene_id}/nav-map-checksum")
def set_nav_map_checksum(
    scene_id: str,
    payload: ChecksumIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
) -> dict:
    """Register the navigation-map identity the vehicle reports (DRAFT only, revision-guarded).
    Publishing requires it: a scene is bound to exactly one nav-map identity."""
    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.edit")
    _assert_scene_visible(db, actor_ctx, _v2(db, scene_id))
    new_revision = _bump(db, scene_id, payload.expected_revision)
    db.execute(
        update(MapVersion)
        .where(MapVersion.id == scene_id)
        .values(nav_map_checksum=payload.map_checksum)
        .execution_options(synchronize_session=False)
    )
    write_audit(
        db,
        action="SCENE_NAV_MAP_CHECKSUM",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=scene_id,
        after={"revision": new_revision, "map_checksum": payload.map_checksum},
        **request_meta(request),
    )
    db.commit()
    db.expire_all()
    return scene_payload(db, _v2(db, scene_id))


@router.get("")
def list_scenes(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.read")),
    site_id: str | None = None,
    page: int = 1,
    page_size: int = 200,
    q: str | None = None,
    status: Literal["DRAFT", "PUBLISHED", "ARCHIVED"] | None = None,
) -> dict:
    """Saved V2.1 scenes (storage_version=2) for the reopen entry of the editor.

    WEB-HARDWARE-READY-02 MAP-01..03 + R002 R1：先按 AuthContext 范围过滤再统计 total 与分页。
    """
    page = max(1, page)
    page_size = min(max(1, page_size), 200)
    query = (
        select(MapVersion, Map)
        .join(Map, Map.id == MapVersion.map_id)
        .where(MapVersion.storage_version == 2)
    )
    sites = allowed_site_ids(db, auth)
    if sites is not None:
        direct_robots = allowed_direct_robot_ids(auth)
        clauses = []
        if sites:
            clauses.append(Map.site_id.in_(sites))
        if direct_robots:
            clauses.append(Map.robot_id.in_(direct_robots))
        if not clauses:
            return {"items": [], "total": 0, "page": page, "page_size": page_size}
        query = query.where(or_(*clauses) if len(clauses) > 1 else clauses[0])
    if site_id:
        query = query.where(Map.site_id == site_id)
    if status:
        query = query.where(MapVersion.status == status)
    if q and q.strip():
        like = f"%{q.strip()}%"
        query = query.where(or_(Map.code.ilike(like), MapVersion.version.ilike(like)))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.execute(
        query.order_by(MapVersion.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    items = []
    for v, m in rows:
        items.append(
            {
                "scene_id": v.id,
                "map_code": m.code,
                "site_id": m.site_id,
                "version": v.version,
                "status": v.status,
                "revision": v.revision,
                "scene_digest": v.scene_digest,
                "traversability": v.traversability,
                "nav_image_sha256": v.nav_image_sha256,
                "nav_yaml_sha256": v.nav_yaml_sha256,
                "nav_map_checksum": v.nav_map_checksum,
                "has_nav_image": v.nav_image_asset_id is not None,
                "has_nav_yaml": v.nav_yaml_asset_id is not None,
                "display_layers": db.scalar(
                    select(func.count())
                    .select_from(SceneDisplayLayer)
                    .where(SceneDisplayLayer.map_version_id == v.id)
                ),
                "created_at": v.created_at.isoformat() if v.created_at else None,
                "published_at": v.published_at.isoformat() if v.published_at else None,
                "points": db.scalar(
                    select(func.count())
                    .select_from(ScenePoint)
                    .where(ScenePoint.map_version_id == v.id)
                ),
                "routes": db.scalar(
                    select(func.count())
                    .select_from(SceneRoute)
                    .where(SceneRoute.map_version_id == v.id)
                ),
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


class CompareIn(BaseModel):
    other: str = Field(pattern=UUID)


def _uid_set(db, model, version_id: str, key: str) -> set[str]:
    return {
        str(getattr(row, key))
        for row in db.scalars(select(model).where(model.map_version_id == version_id)).all()
    }


def _field_diff(base: Any, other: Any) -> dict[str, Any]:
    return {"base": base, "other": other, "changed": base != other}


@router.get("/{scene_id}/compare")
def compare_versions(
    scene_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.read")),
    other: str | None = None,
) -> dict:
    """MAP-05 + R002 R1 版本比较：两侧版本均必须对当前账号可见（不可见返回 404）。"""
    if not other:
        raise PlatformError("COMPARE_TARGET_REQUIRED", "缺少 other 版本 ID", status_code=422)
    base = _assert_scene_visible(db, auth, _v2(db, scene_id))
    target = _assert_scene_visible(db, auth, _v2(db, other))
    if base.map_id != target.map_id:
        raise PlatformError(
            "SCENE_SITE_MISMATCH", "只能比较同一地图（站点）下的版本", status_code=409
        )
    models = (
        (ScenePoint, "point_uid"),
        (SceneRoute, "route_uid"),
        (SceneParkingSlot, "slot_uid"),
        (SceneCorridor, "corridor_uid"),
    )
    identity_fields = (
        ("nav_image_sha256", "导航栅格"),
        ("nav_yaml_sha256", "导航 YAML"),
        ("nav_map_checksum", "车端导航地图校验和"),
        ("width_px", "栅格宽"),
        ("height_px", "栅格高"),
        ("resolution_m_per_pixel", "分辨率"),
        ("origin_x", "原点 X"),
        ("origin_y", "原点 Y"),
        ("origin_yaw", "原点偏航"),
        ("negate", "negate"),
        ("occupied_thresh", "占用阈值"),
        ("free_thresh", "空闲阈值"),
    )
    diff: dict[str, Any] = {"identity": {}, "geometry": {}, "children": {}}
    for field, label in identity_fields:
        diff["geometry"][field] = {
            "label": label,
            **_field_diff(getattr(base, field), getattr(target, field)),
        }
    diff["identity"] = {
        "version": _field_diff(base.version, target.version),
        "status": _field_diff(base.status, target.status),
        "revision": _field_diff(base.revision, target.revision),
        "scene_digest": _field_diff(base.scene_digest, target.scene_digest),
        "traversability": _field_diff(base.traversability, target.traversability),
    }
    for model, key in models:
        base_uids = _uid_set(db, model, base.id, key)
        other_uids = _uid_set(db, model, target.id, key)
        diff["children"][model.__tablename__] = {
            "base_count": len(base_uids),
            "other_count": len(other_uids),
            "added": sorted(other_uids - base_uids),
            "removed": sorted(base_uids - other_uids),
        }
    return {
        "base": {"scene_id": base.id, "version": base.version, "status": base.status},
        "other": {"scene_id": target.id, "version": target.version, "status": target.status},
        "diff": diff,
    }


class TeachIn(BaseModel):
    expected_revision: int = Field(ge=1)
    vehicle_id: str = Field(min_length=1, max_length=64)
    point_id: str = Field(pattern=UUID)
    code: str = Field(pattern=CODE)
    kind: Literal["INSPECTION", "FIRE_OPERATION", "RETURN_HOME", "WAITING", "TRANSIT"]


TEACH_POSE_FUTURE_TOLERANCE_S = 0.5
TEACH_OBSERVED_MAX_AGE_S = 3.0


def _iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def teach_eligibility(
    db, version: MapVersion, robot, latest: dict[str, Any], now: datetime
) -> tuple[str | None, str, dict[str, Any] | None]:
    """WEB-R2 R2-3: (refusal code | None, readable detail, pose). Automatic teach needs a pose the
    server can trust: online, localised, a POSE-specific receive time <= 2 s (never the shared
    server_received_at that any sensor sample refreshes), a vehicle observation time that is
    neither stale nor from the future, the CURRENT boot session, and the scene's registered
    navigation-map identity echoed by the vehicle (checksum present and equal). Anything less is
    refused; manual coordinate editing stays available."""
    if version.status != "DRAFT":
        return "SCENE_NOT_DRAFT", "已发布/归档场景不可修改", None
    if robot.online_state != "ONLINE":
        return "POSE_NOT_LIVE", f"车辆 {robot.online_state}", None
    if latest.get("localization_status") != "OK" or latest.get("x") is None:
        return "POSE_NOT_LIVE", "定位不可用", None
    received = _iso(latest.get("pose_received_at"))
    if received is None:
        return "POSE_PROVENANCE_MISSING", "位姿缺少专属接收时间，不能确认新鲜度", None
    age = (now - received).total_seconds()
    # 判定优先级：未来时间戳先行（DAY06-A2：未来位姿不得以 POSE_STALE 名义混过）
    if age < -TEACH_POSE_FUTURE_TOLERANCE_S:
        return "POSE_FROM_FUTURE", f"位姿接收时间超前 {-age:.1f}s", None
    if age > TEACH_POSE_MAX_AGE_S:
        return "POSE_STALE", f"位姿 {age:.1f}s 前接收", None
    observed = _iso(latest.get("pose_observed_at"))
    if observed is None:
        return "POSE_PROVENANCE_MISSING", "位姿缺少车端观测时间", None
    observed_age = (now - observed).total_seconds()
    if observed_age < -TEACH_POSE_FUTURE_TOLERANCE_S:
        return "POSE_FROM_FUTURE", f"车端观测时间超前 {-observed_age:.1f}s", None
    if observed_age > TEACH_OBSERVED_MAX_AGE_S:
        return "POSE_STALE", f"车端观测 {observed_age:.1f}s 前", None
    if robot.boot_id is None or latest.get("pose_boot_id") != robot.boot_id:
        return "POSE_BOOT_MISMATCH", "位姿不属于车辆当前启动会话", None
    if latest.get("frame_id") != "map":
        return "POSE_FRAME_NOT_MAP", f"位姿坐标系 {latest.get('frame_id')} 不是 map", None
    # WEB-R3: navigation-map identity = map_code + checksum (shared rule, pose_quality.py);
    # the business scene version is NOT the vehicle's navigation-map version
    from app.modules.scenes.pose_quality import map_identity

    map_row = db.get(Map, version.map_id)
    identity = map_identity(
        latest,
        {
            "map_code": map_row.code if map_row else None,
            "map_checksum": version.nav_map_checksum,
            "scene_version": version.version,
        },
    )
    if identity["state"] in ("MISMATCH", "UNKNOWN"):
        return (
            "POSE_MAP_MISMATCH",
            f"车辆地图 {latest.get('map_code')} 与场景地图不一致（{identity['reason']}）",
            None,
        )
    if identity["reason"] == "SCENE_CHECKSUM_NOT_REGISTERED":
        return (
            "NAV_MAP_IDENTITY_NOT_REGISTERED",
            "场景未登记车端导航地图校验和，不能自动示教（可人工编辑坐标）",
            None,
        )
    if identity["state"] != "MATCH":
        return "POSE_MAP_UNVERIFIED", "车辆未上报导航地图校验和", None
    try:
        x, y, theta = float(latest["x"]), float(latest["y"]), float(latest["theta"])
    except (KeyError, TypeError, ValueError):
        return "POSE_NOT_LIVE", "位姿或朝向字段缺失", None
    yaw = math.atan2(math.sin(theta), math.cos(theta))
    if not all(map(math.isfinite, (x, y, yaw))):
        return "POSE_NOT_LIVE", "位姿非有限数", None
    return (
        None,
        "可示教",
        {
            "x": x,
            "y": y,
            "yaw": yaw,
            "observed_at": observed.isoformat(),
            "received_at": received.isoformat(),
            "boot_id": robot.boot_id,
            "source": latest.get("pose_source"),
        },
    )


def _latest_pose(robot) -> dict[str, Any]:
    from app.core.events import get_redis

    raw = get_redis().get(f"robot:{robot.vehicle_id}:latest")
    return json.loads(raw) if raw else {}


@router.get("/{scene_id}/teach-eligibility")
def teach_check(
    scene_id: str,
    vehicle_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
) -> dict:
    """Read-only pre-check of 当前位置示教 (same rules as POST /teach; writes nothing)."""
    from app.modules.robots.router import find_robot

    version = _assert_scene_visible(db, auth, _v2(db, scene_id))
    robot = find_robot(db, vehicle_id, auth)
    latest = _latest_pose(robot)
    code, detail, pose = teach_eligibility(db, version, robot, latest, datetime.now(UTC))
    return {"eligible": code is None, "code": code, "detail": detail, "pose": pose}


@router.post("/{scene_id}/teach")
def teach_point(
    scene_id: str,
    payload: TeachIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
) -> dict:
    """当前位置示教: the SERVER reads the vehicle's live pose (never the browser's numbers).
    Only a trusted pose (teach_eligibility) is accepted; read-only on the vehicle."""
    from app.modules.robots.router import find_robot

    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.edit")
    version = _assert_scene_visible(db, actor_ctx, _v2(db, scene_id))
    robot = find_robot(db, payload.vehicle_id, actor_ctx)
    latest = _latest_pose(robot)
    code, detail, pose = teach_eligibility(db, version, robot, latest, datetime.now(UTC))
    if code is not None or pose is None:
        raise PlatformError(code or "POSE_NOT_LIVE", detail, status_code=409)
    x, y, yaw = pose["x"], pose["y"], pose["yaw"]
    received = pose["received_at"]
    if db.scalar(
        select(ScenePoint.id).where(
            ScenePoint.map_version_id == scene_id, ScenePoint.code == payload.code
        )
    ):
        raise PlatformError("DUPLICATE_POINT", payload.code, status_code=422)
    new_revision = _bump(db, scene_id, payload.expected_revision)
    db.add(
        ScenePoint(
            map_version_id=scene_id,
            point_uid=payload.point_id,
            code=payload.code,
            kind=payload.kind,
            x=round(x, 4),
            y=round(y, 4),
            yaw=round(yaw, 6),
            taught_from="VEHICLE_POSE",
        )
    )
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise PlatformError("DUPLICATE_POINT", payload.code, status_code=422) from exc
    write_audit(
        db,
        action="SCENE_TEACH_POINT",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=scene_id,
        after={
            "revision": new_revision,
            "point_id": payload.point_id,
            "vehicle_id": robot.vehicle_id,
            "boot_id": latest.get("boot_id"),
            "pose": {"x": x, "y": y, "yaw": yaw},
            "pose_received_at": received,
            "pose_observed_at": pose["observed_at"],
            "pose_source": pose["source"],
        },
        **request_meta(request),
    )
    db.commit()
    return scene_payload(db, _v2(db, scene_id))


def nav_map_version(version: MapVersion) -> str:
    return f"nav-{(version.nav_image_sha256 or version.nav_map_checksum or 'unknown')[:12]}"


def build_manifest(db, version: MapVersion, *, published_at: str, published_by: str) -> dict:
    """SceneManifest (contract 2.1.0-draft.3) of a version, exactly as stored."""
    from services import contracts_v21 as c

    body = scene_payload(db, version)
    map_row = db.get(Map, version.map_id)
    site = db.get(Site, map_row.site_id) if map_row else None
    slot_code = {s["slot_id"]: s["code"] for s in body["parking_slots"]}
    manifest: dict[str, Any] = {
        "contract_version": c.CONTRACT_VERSION,
        "kind": "SceneManifest",
        "scene_id": version.id,
        "scene_version": version.revision,
        "base_scene_version": None,
        "status": "PUBLISHED",
        "site_code": site.code if site else "UNKNOWN",
        "nav_map": {
            "map_code": body["map_code"],
            # WEB-R4: the NAVIGATION map's version, derived from its own content. R3 wrote the
            # scene version label here (it changed on every scene copy while the nav map did
            # not). Informational only: nav-map identity is map_code + map_checksum.
            "map_version": nav_map_version(version),
            "frame_id": "map",
            "resolution_m_per_px": version.resolution_m_per_pixel,
            "origin": {
                "x": version.origin_x,
                "y": version.origin_y,
                "yaw": version.origin_yaw or 0.0,
                "frame_id": "map",
            },
            "width_px": version.width_px,
            "height_px": version.height_px,
            "image_sha256": version.nav_image_sha256,
            "yaml_sha256": version.nav_yaml_sha256,
            "map_checksum": version.nav_map_checksum,
            "occupied_thresh": version.occupied_thresh,
            "free_thresh": version.free_thresh,
            "negate": version.negate,
        },
        "points": [
            {
                "point_id": p["point_id"],
                "code": p["code"],
                "kind": p["kind"],
                "pose": {"x": p["x"], "y": p["y"], "yaw": p["yaw"], "frame_id": "map"},
                "parking_slot_code": slot_code.get(p["slot_id"]) if p["slot_id"] else None,
                **({"xy_tolerance_m": p["xy_tolerance_m"]} if p["xy_tolerance_m"] else {}),
                **({"yaw_tolerance_rad": p["yaw_tolerance_rad"]} if p["yaw_tolerance_rad"] else {}),
                "taught_from": p["taught_from"],
            }
            for p in body["points"]
        ],
        "parking_slots": [
            {
                "slot_id": s["slot_id"],
                "code": s["code"],
                "polygon": s["polygon"],
                "center": {
                    "x": s["center_x"],
                    "y": s["center_y"],
                    "yaw": s["center_yaw"],
                    "frame_id": "map",
                },
                "enabled": s["enabled"],
            }
            for s in body["parking_slots"]
        ],
        "routes": [
            {
                "route_id": r["route_id"],
                "code": r["code"],
                "point_refs": [x["point_id"] for x in r["points"]],
                "closed": r["closed"],
                "corridor_refs": r["corridor_ids"],
            }
            for r in body["routes"]
        ],
        "corridors": [
            {
                "corridor_id": co["corridor_id"],
                "code": co["code"],
                "kind": co["kind"],
                "centerline": co["centerline"],
                "width_m": co["width_m"],
            }
            for co in body["corridors"]
        ],
        "validation": {
            "schema_ok": True,
            "references_ok": True,
            # never claimed without real planner evidence (contract rule)
            "traversability": version.traversability,
            "traversability_evidence": None,
            "checked_at": published_at,
            "issues": [],
        },
        "digest": None,
        # WEB-R2 R2-3: versioned digest that binds every waypoint arrival (STOP/PASS_THROUGH)
        "digest_alg": c.DIGEST_ALG_V2,
        "route_arrivals": route_arrivals(db, version.id),
        "created_at": version.created_at.isoformat(),
        "published_at": published_at,
        "published_by": published_by,
    }
    manifest["digest"] = c.scene_digest(manifest)
    return manifest


def route_arrivals(db, version_id: str) -> dict[str, list[str]]:
    """Per-route arrival list (manifest routes have point_refs only; arrivals ride alongside)."""
    out: dict[str, list[str]] = {}
    for ref in db.scalars(
        select(SceneRoutePoint)
        .where(SceneRoutePoint.map_version_id == version_id)
        .order_by(SceneRoutePoint.route_uid, SceneRoutePoint.seq)
    ).all():
        out.setdefault(ref.route_uid, []).append(ref.arrival)
    return out


@router.post("/{scene_id}/publish")
def publish_scene(
    scene_id: str,
    payload: RevisionIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.publish")),
) -> dict:
    """Atomic publish (one transaction): validate -> DRAFT->PUBLISHED guarded by revision ->
    canonical digest -> immutable manifest asset (sha256). Publishing is NOT a load and NOT a
    motion authorisation; traversability stays as proven (PENDING_VERIFICATION by default)."""
    from services import contracts_v21 as c

    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.publish")
    version = _assert_scene_visible(db, actor_ctx, _v2(db, scene_id))
    if version.status != "DRAFT":
        raise PlatformError("SCENE_NOT_DRAFT", "已发布/归档场景不可再次发布", status_code=409)
    if not version.nav_map_checksum:
        raise PlatformError(
            "NAV_MAP_CHECKSUM_MISSING",
            "导航地图校验和（车端 map_checksum）未登记，不能发布",
            status_code=409,
        )
    now = datetime.now(UTC)
    published_at = now.isoformat()
    # the exact rows of THIS revision (the bump below fails if anyone saved meanwhile)
    manifest = build_manifest(db, version, published_at=published_at, published_by=auth.user.id)
    manifest["scene_version"] = payload.expected_revision
    manifest["digest"] = c.scene_digest(manifest)
    try:
        c.validate("SceneManifest", manifest)
    except c.ContractError as exc:
        raise PlatformError(
            "SCENE_INVALID", f"{exc.code}: {exc}", status_code=422, details={"code": exc.code}
        ) from exc
    for name, arrivals in route_arrivals(db, scene_id).items():
        if not arrivals or arrivals[-1] != "STOP":
            raise PlatformError("ROUTE_FINAL_WAYPOINT_NOT_STOP", name, status_code=422)
    # the stored asset IS the digested manifest (arrivals included under scene-digest/2)
    content = json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    written: list[Path] = []
    try:
        asset = _store_asset(
            db,
            auth,
            f"scene-{scene_id}-v{payload.expected_revision}.json",
            content,
            "application/json",
            written,
        )
        # ONE guarded statement flips DRAFT->PUBLISHED together with digest + asset + time:
        # ck_map_versions_v2_published_digest can never observe a half-published row, and a
        # concurrent save/publish (revision moved) matches 0 rows.
        result = db.execute(
            update(MapVersion)
            .where(
                MapVersion.id == scene_id,
                MapVersion.revision == payload.expected_revision,
                MapVersion.status == "DRAFT",
                MapVersion.storage_version == 2,
            )
            .values(
                status="PUBLISHED",
                scene_digest=manifest["digest"],
                scene_asset_id=asset.id,
                published_at=now,
                published_by=auth.user.id,
            )
            .returning(MapVersion.id)
            .execution_options(synchronize_session=False)
        ).first()
        if result is None:
            current_status, current_revision = db.execute(
                select(MapVersion.status, MapVersion.revision).where(MapVersion.id == scene_id)
            ).one()
            if current_status != "DRAFT":
                raise PlatformError(
                    "SCENE_NOT_DRAFT", "已发布/归档场景不可再次发布", status_code=409
                )
            raise PlatformError(
                "REVISION_CONFLICT",
                "场景已被他人修改，请重新加载后再发布",
                status_code=409,
                details={
                    "expected_revision": payload.expected_revision,
                    "current_revision": current_revision,
                },
            )
        write_audit(
            db,
            action="SCENE_PUBLISH",
            resource_type="MAP_VERSION",
            user_id=auth.user.id,
            resource_id=scene_id,
            after={
                "scene_version": payload.expected_revision,
                "scene_digest": manifest["digest"],
                "asset_sha256": asset.sha256,
                "traversability": version.traversability,
            },
            **request_meta(request),
        )
        db.commit()
    except BaseException:
        db.rollback()
        for path in written:
            path.unlink(missing_ok=True)
        raise
    db.expire_all()
    return scene_payload(db, _v2(db, scene_id))


def _verified_asset_bytes(db, version: MapVersion) -> bytes:
    asset = db.get(Asset, version.scene_asset_id) if version.scene_asset_id else None
    if asset is None:
        raise PlatformError("SCENE_ASSET_MISSING", "场景资产缺失", status_code=404)
    root = get_settings().asset_root.resolve()
    path = (root / asset.object_name).resolve()
    if root not in path.parents or not path.exists():
        raise PlatformError("SCENE_ASSET_MISSING", "场景资产缺失", status_code=404)
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != asset.sha256:
        # an immutable asset that no longer matches its recorded hash is never served
        raise PlatformError("SCENE_ASSET_TAMPERED", "场景资产与记录摘要不一致", status_code=409)
    return content


@router.get("/{scene_id}/manifest")
def scene_manifest(
    scene_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("map.read"))
) -> dict:
    from services import contracts_v21 as c

    version = _assert_scene_visible(db, auth, _v2(db, scene_id))
    content = _verified_asset_bytes(db, version)
    doc, arrivals = c.split_scene_asset(json.loads(content))
    if doc.get("digest") != version.scene_digest or c.scene_digest(doc) != version.scene_digest:
        raise PlatformError("SCENE_DIGEST_MISMATCH", "场景摘要不一致", status_code=409)
    return {
        "manifest": doc,
        "route_arrivals": arrivals,
        "asset_sha256": hashlib.sha256(content).hexdigest(),
    }


class LoadIn(BaseModel):
    vehicle_id: str = Field(min_length=1, max_length=64)


@router.post("/{scene_id}/load", status_code=202)
def request_scene_load(
    scene_id: str,
    payload: LoadIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.publish")),
) -> dict:
    """Record a SceneLoadRequest for an isolated SIM vehicle. REAL vehicles are refused (no scene
    downlink exists in this release); nothing is published to any MQTT topic here — the SIM
    executor fetches the request over the isolated channel and answers with a receipt."""
    from app.core.config import is_synthetic_namespace
    from app.modules.robots.router import find_robot
    from services import contracts_v21 as c

    settings = get_settings()
    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.publish")
    version = _assert_scene_visible(db, actor_ctx, _v2(db, scene_id))
    # WEB-R4 P1-01: load and archive of the same version are serialised on the version row
    db.refresh(version, with_for_update=True)
    if version.status != "PUBLISHED" or not version.scene_digest:
        raise PlatformError("SCENE_NOT_PUBLISHED", "只有已发布场景可加载", status_code=409)
    robot = find_robot(db, payload.vehicle_id, auth)
    if (
        not is_synthetic_namespace(robot.vehicle_id)
        or settings.firebot_deployment_env != "SIM"
        or not settings.sim_downlink_enabled
    ):
        raise PlatformError(
            "SCENE_LOAD_SIM_ONLY",
            "场景加载本期只在隔离 SIM 环境演练；真实车辆不下发",
            status_code=409,
        )
    map_row = db.get(Map, version.map_id)
    if map_row is None or map_row.site_id != robot.site_id:  # WEB-R4 P0-05
        raise PlatformError("SCENE_SITE_MISMATCH", "场景与车辆不属于同一站点", status_code=409)
    if not robot.boot_id or robot.online_state != "ONLINE":
        raise PlatformError("VEHICLE_NOT_READY", "车辆未在线或启动会话未知", status_code=409)
    from services.sim_v21 import SIM_MISSION_TYPE, TERMINAL_STATUSES, clear_loaded_scene

    db.execute(select(Robot.id).where(Robot.id == robot.id).with_for_update())
    open_mission = db.scalar(
        select(Task.id).where(
            Task.robot_id == robot.id,
            Task.type == SIM_MISSION_TYPE,
            Task.status.not_in(TERMINAL_STATUSES),
        )
    )
    if open_mission:
        # never swap the scene under a running / unreviewed mission
        raise PlatformError("TASK_CONFLICT", "车辆有未结束任务，不能加载新场景", status_code=409)
    manifest_doc = _manifest_or_none(db, version)  # never request a load of a tampered asset
    if manifest_doc is None or manifest_doc.get("digest_alg") != c.DIGEST_ALG_V2:
        # WEB-R3: scene-digest/1 did not bind waypoint arrivals; the published asset is never
        # rewritten — publish a new version instead
        raise PlatformError(
            "SCENE_DIGEST_V1_REPUBLISH_REQUIRED",
            "历史 scene-digest/1 场景未绑定航点停靠属性，请发布新版本后再加载",
            status_code=409,
        )
    now = datetime.now(UTC)
    load = SceneLoadRequest(
        load_id=str(uuid4()),
        robot_id=robot.id,
        vehicle_id=robot.vehicle_id,
        environment="SIM",
        map_version_id=version.id,
        scene_version=version.revision,
        scene_digest=version.scene_digest,
        nav_map_checksum=version.nav_map_checksum or "",
        target_boot_id=robot.boot_id,
        issued_at=now,
        expires_at=now + timedelta(seconds=LOAD_REQUEST_TTL_S),
        issued_by=auth.user.id,
        state="PENDING",
        payload_json={},
    )
    load.payload_json = {
        "contract_version": c.CONTRACT_VERSION,
        "kind": "SceneLoadRequest",
        "load_id": load.load_id,
        "vehicle_id": robot.vehicle_id,
        "environment": "SIM",
        "target_boot_id": robot.boot_id,
        "scene_id": version.id,
        "scene_version": version.revision,
        "scene_digest": version.scene_digest,
        "nav_map_checksum": version.nav_map_checksum,
        "issued_at": now.isoformat(),
        "expires_at": load.expires_at.isoformat(),
        "operator_id": auth.user.id,
    }
    c.validate("SceneLoadRequest", load.payload_json)
    # supersede older pending loads of this vehicle: only the newest load_id may confirm
    db.execute(
        update(SceneLoadRequest)
        .where(SceneLoadRequest.robot_id == robot.id, SceneLoadRequest.state == "PENDING")
        .values(state="SUPERSEDED")
    )
    db.add(load)
    db.flush()
    robot.latest_scene_load_id = load.load_id
    # WEB-R4 P1-01 (conservative): while a NEW load is not confirmed, the previously confirmed
    # scene is no longer an executable basis — no task can be admitted on the old load
    clear_loaded_scene(robot)
    write_audit(
        db,
        action="SCENE_LOAD_REQUEST",
        resource_type="MAP_VERSION",
        user_id=auth.user.id,
        resource_id=scene_id,
        after={"load_id": load.load_id, "vehicle_id": robot.vehicle_id, "boot": robot.boot_id},
        **request_meta(request),
    )
    db.commit()
    return load.payload_json


def _manifest_or_none(db, version: MapVersion) -> dict | None:
    if version.status != "PUBLISHED" or not version.scene_asset_id:
        return None
    from services import contracts_v21 as c

    doc, _ = c.split_scene_asset(json.loads(_verified_asset_bytes(db, version)))
    return doc


# WEB-R4 P0-05: GET /sim-missions/{id} moved to scenes/missions.py (site-scoped, same response
# fields + lifecycle/review fields). The R3 version here resolved a mission by UUID alone.


@router.get("/sim-vehicles/{vehicle_id}/loaded-scene")
def sim_vehicle_scene(
    vehicle_id: str, db: DbSession, auth: AuthContext = Depends(require_permission("robot.read"))
) -> dict:
    """VehicleSnapshot.scene as persisted (confirmed load only counts on the current boot)."""
    from app.modules.robots.router import find_robot
    from services.sim_v21 import scene_state

    robot = find_robot(db, vehicle_id, auth)
    return {**scene_state(robot, db), "latest_load_id": robot.latest_scene_load_id}

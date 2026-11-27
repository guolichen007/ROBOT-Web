"""WEB-R2 console map: verified display layers of a scene + which scene a vehicle's console shows.

Display only. Nothing here loads a scene onto a vehicle, admits a task or authorises motion, and
nothing publishes to any vehicle topic. The vehicle pose shown on the map is read from that
vehicle's own realtime projection (never another vehicle's, never a SIM credential for REAL),
and is drawn as LIVE only when it is fresh, from the current boot session, and reported on the
same navigation map as the scene. An unknown pose is never replaced by HOME or any other point.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.core.audit import write_audit
from app.core.config import get_settings, is_synthetic_namespace
from app.core.dependencies import AuthContext, DbSession, request_meta, require_permission
from app.core.errors import PlatformError
from app.db.models import (
    Asset,
    Map,
    MapVersion,
    Robot,
    RobotConsoleScene,
    RobotIntegrationProfile,
    SceneDisplayLayer,
    Site,
)
from app.modules.scenes import display
from app.modules.scenes.navmap import NavMapError
from app.modules.scenes.router import _store_asset, _v2, scene_payload

router = APIRouter(prefix="/api/v1/scenes", tags=["scenes"])
POSE_STALE_DEFAULT_S = 3.0
POSE_FUTURE_TOLERANCE_S = 1.0


def _asset_bytes(asset: Asset | None, code: str) -> bytes:
    if asset is None:
        raise PlatformError(code, "资产缺失", status_code=404)
    root = get_settings().asset_root.resolve()
    path = (root / asset.object_name).resolve()
    if root not in path.parents or not path.exists():
        raise PlatformError(code, "资产缺失", status_code=404)
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != asset.sha256:
        raise PlatformError("ASSET_TAMPERED", "资产与记录摘要不一致", status_code=409)
    return content


def layer_payload(row: SceneDisplayLayer) -> dict[str, Any]:
    return {
        "kind": row.kind,
        "sha256": row.sha256,
        "width_px": row.width_px,
        "height_px": row.height_px,
        "nav_image_sha256": row.nav_image_sha256,
        "palette": row.palette_json,
        "class_counts": row.class_counts_json,
        "source_note": row.source_note,
        # content-addressed URL: a cached layer can never be shown for another scene/version
        "url": f"/api/v1/scenes/{row.map_version_id}/display-layers/{row.kind}?sha256={row.sha256}",
    }


def display_layers(db, version_id: str) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(SceneDisplayLayer)
        .where(SceneDisplayLayer.map_version_id == version_id)
        .order_by(SceneDisplayLayer.kind)
    ).all()
    return [layer_payload(r) for r in rows]


@router.put("/{scene_id}/display-layers/{kind}", status_code=201)
async def put_display_layer(
    scene_id: str,
    kind: Literal["OPERATIONAL", "RAW"],
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
    image_file: UploadFile = File(...),
    source_note: str | None = Form(default=None, max_length=255),
) -> dict:
    """Attach a verified presentation layer. The server decodes the stored navigation image and
    the uploaded PNG completely and compares every pixel; anything else is refused (422)."""
    version = _v2(db, scene_id)
    existing = db.scalar(
        select(SceneDisplayLayer).where(
            SceneDisplayLayer.map_version_id == scene_id, SceneDisplayLayer.kind == kind
        )
    )
    if existing is not None and version.status != "DRAFT":
        raise PlatformError(
            "SCENE_PUBLISHED_IMMUTABLE", "已发布/归档场景的展示层只增不改", status_code=409
        )
    nav_asset = db.get(Asset, version.nav_image_asset_id) if version.nav_image_asset_id else None
    nav_bytes = _asset_bytes(nav_asset, "NAV_IMAGE_MISSING")
    if nav_asset is None or nav_asset.sha256 != version.nav_image_sha256:
        raise PlatformError("NAV_IMAGE_TAMPERED", "导航栅格与场景记录不一致", status_code=409)
    data = await image_file.read(display.DISPLAY_MAX_BYTES + 1)
    fmt = "pgm" if nav_asset.mime_type.endswith("pgm") else "png"
    try:
        grey = display.nav_grey(nav_bytes, fmt)
        classes = display.classify(
            grey,
            int(version.negate or 0),
            float(version.occupied_thresh if version.occupied_thresh is not None else 0.65),
            float(version.free_thresh if version.free_thresh is not None else 0.196),
        )
        if kind == "OPERATIONAL":
            palette: dict[str, Any] = display.verify_operational(data, grey, classes)
        else:
            display.verify_raw(data, grey)
            palette = {"mode": "L", "maxval": grey.maxval}
    except NavMapError as exc:
        raise PlatformError(exc.code, f"展示层被拒绝：{exc}", status_code=422) from exc
    written: list[Path] = []
    old_asset_id = existing.asset_id if existing else None
    try:
        if existing is not None:
            db.execute(delete(SceneDisplayLayer).where(SceneDisplayLayer.id == existing.id))
        asset = _store_asset(
            db, auth, f"scene-{scene_id}-{kind.lower()}.png", data, "image/png", written
        )
        row = SceneDisplayLayer(
            map_version_id=scene_id,
            kind=kind,
            asset_id=asset.id,
            sha256=asset.sha256,
            width_px=grey.width,
            height_px=grey.height,
            nav_image_sha256=nav_asset.sha256,
            palette_json=palette,
            class_counts_json=display.class_counts(classes),
            source_note=source_note,
            created_by=auth.user.id,
            created_at=datetime.now(UTC),
        )
        db.add(row)
        db.flush()
        write_audit(
            db,
            action="SCENE_DISPLAY_LAYER",
            resource_type="MAP_VERSION",
            user_id=auth.user.id,
            resource_id=scene_id,
            after={
                "kind": kind,
                "sha256": asset.sha256,
                "replaced_asset_id": old_asset_id,
                "nav_image_sha256": nav_asset.sha256,
            },
            **request_meta(request),
        )
        db.commit()
    except BaseException:
        db.rollback()
        for path in written:
            path.unlink(missing_ok=True)
        raise
    return layer_payload(row)


@router.get("/{scene_id}/display-layers/{kind}")
def get_display_layer(
    scene_id: str,
    kind: Literal["OPERATIONAL", "RAW"],
    db: DbSession,
    _: AuthContext = Depends(require_permission("map.read")),
    sha256: str | None = None,
) -> Response:
    _v2(db, scene_id)
    row = db.scalar(
        select(SceneDisplayLayer).where(
            SceneDisplayLayer.map_version_id == scene_id, SceneDisplayLayer.kind == kind
        )
    )
    if row is None:
        raise PlatformError("DISPLAY_LAYER_MISSING", "该场景没有此展示层", status_code=404)
    if sha256 is not None and sha256 != row.sha256:
        # the caller asked for a specific content: never answer with a different picture
        raise PlatformError("DISPLAY_LAYER_CHANGED", "展示层已更新，请刷新场景", status_code=409)
    content = _asset_bytes(db.get(Asset, row.asset_id), "DISPLAY_LAYER_MISSING")
    return Response(
        content,
        media_type="image/png",
        headers={
            "ETag": f'"{row.sha256}"',
            "Cache-Control": "private, max-age=86400, immutable" if sha256 else "no-store",
        },
    )


class BindIn(BaseModel):
    vehicle_id: str = Field(min_length=1, max_length=64)


@router.put("/{scene_id}/console-binding")
def bind_console_scene(
    scene_id: str,
    payload: BindIn,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
) -> dict:
    """Choose the scene a vehicle's console map shows. A DRAFT is shown only as a marked draft
    preview. Display only: not a load, not task admission, not motion authority."""
    from app.modules.robots.router import find_robot

    version = _v2(db, scene_id)
    if version.status == "ARCHIVED":
        raise PlatformError("SCENE_ARCHIVED", "归档场景不能用于首页显示", status_code=409)
    robot = find_robot(db, payload.vehicle_id, auth)
    map_row = db.get(Map, version.map_id)
    if map_row is None or map_row.site_id != robot.site_id:
        raise PlatformError("SCENE_SITE_MISMATCH", "场景与车辆不属于同一站点", status_code=409)
    row = db.get(RobotConsoleScene, robot.id)
    before = row.map_version_id if row else None
    if row is None:
        row = RobotConsoleScene(robot_id=robot.id, map_version_id=scene_id)
        db.add(row)
    row.map_version_id = scene_id
    row.bound_by = auth.user.id
    row.bound_at = datetime.now(UTC)
    write_audit(
        db,
        action="SCENE_CONSOLE_BIND",
        resource_type="ROBOT",
        user_id=auth.user.id,
        resource_id=robot.id,
        robot_id=robot.id,
        before={"map_version_id": before},
        after={"map_version_id": scene_id, "status": version.status},
        **request_meta(request),
    )
    db.commit()
    return console_view(db, robot)


@router.delete("/console/{vehicle_id}/binding")
def unbind_console_scene(
    vehicle_id: str,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.edit")),
) -> dict:
    from app.modules.robots.router import find_robot

    robot = find_robot(db, vehicle_id, auth)
    row = db.get(RobotConsoleScene, robot.id)
    if row is not None:
        write_audit(
            db,
            action="SCENE_CONSOLE_UNBIND",
            resource_type="ROBOT",
            user_id=auth.user.id,
            resource_id=robot.id,
            robot_id=robot.id,
            before={"map_version_id": row.map_version_id},
            **request_meta(request),
        )
        db.delete(row)
        db.commit()
    return console_view(db, robot)


@router.get("/console/{vehicle_id}")
def console_scene(
    vehicle_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.read")),
) -> dict:
    from app.modules.robots.router import find_robot

    return console_view(db, find_robot(db, vehicle_id, auth))


def _ts(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def map_identity(latest: dict[str, Any], scene: dict[str, Any] | None) -> dict[str, Any]:
    """Vehicle-reported navigation map vs the scene's map. MATCH needs the registered checksum
    AND the vehicle's checksum to be equal; anything less is never shown as verified."""
    vehicle = {
        "map_code": latest.get("map_code"),
        "map_version": latest.get("map_version"),
        "map_checksum": latest.get("map_checksum"),
    }
    out: dict[str, Any] = {"vehicle": vehicle, "scene": None, "state": "UNKNOWN", "reason": None}
    if scene is None:
        out["reason"] = "NO_SCENE"
        return out
    nav = scene["nav_map"]
    out["scene"] = {
        "map_code": scene["map_code"],
        "map_version": scene["version"],
        "map_checksum": nav["map_checksum"],
    }
    if not vehicle["map_code"]:
        out["reason"] = "VEHICLE_MAP_UNKNOWN"
    elif (vehicle["map_code"], vehicle["map_version"]) != (scene["map_code"], scene["version"]):
        out.update(state="MISMATCH", reason="MAP_CODE_OR_VERSION_MISMATCH")
    elif not nav["map_checksum"]:
        out.update(state="UNVERIFIED", reason="SCENE_CHECKSUM_NOT_REGISTERED")
    elif not vehicle["map_checksum"]:
        out.update(state="UNVERIFIED", reason="VEHICLE_CHECKSUM_MISSING")
    elif vehicle["map_checksum"] != nav["map_checksum"]:
        out.update(state="MISMATCH", reason="MAP_CHECKSUM_MISMATCH")
    else:
        out["state"] = "MATCH"
    return out


def pose_view(
    robot: Robot,
    latest: dict[str, Any],
    identity: dict[str, Any],
    *,
    now: datetime,
    stale_s: float,
) -> dict[str, Any]:
    """LIVE | STALE | OFFLINE | UNKNOWN | HIDDEN. Coordinates only when they belong to this map."""
    observed = _ts(latest.get("pose_observed_at"))
    received = _ts(latest.get("pose_received_at"))
    base: dict[str, Any] = {
        "state": "UNKNOWN",
        "reasons": [],
        "x": None,
        "y": None,
        "theta": None,
        "observed_at": observed.isoformat() if observed else None,
        "received_at": received.isoformat() if received else None,
        "age_s": round((now - received).total_seconds(), 3) if received else None,
        "boot_id": latest.get("pose_boot_id"),
        "source": latest.get("pose_source"),
        "localization_status": latest.get("localization_status"),
    }
    if identity["state"] == "MISMATCH":
        base.update(state="HIDDEN", reasons=["MAP_MISMATCH"])
        return base
    if latest.get("x") is None or latest.get("y") is None or received is None:
        base["reasons"] = ["POSE_UNKNOWN"]
        return base
    if identity["state"] == "UNKNOWN":
        base.update(state="HIDDEN", reasons=["VEHICLE_MAP_UNKNOWN"])
        return base
    base.update(x=latest["x"], y=latest["y"], theta=latest.get("theta"))
    reasons: list[str] = []
    if robot.online_state != "ONLINE":
        reasons.append(f"ROBOT_{robot.online_state or 'UNKNOWN'}")
    age = (now - received).total_seconds()
    if age > stale_s:
        reasons.append("POSE_STALE")
    if age < -POSE_FUTURE_TOLERANCE_S or (
        observed is not None and (observed - now).total_seconds() > POSE_FUTURE_TOLERANCE_S
    ):
        reasons.append("POSE_FROM_FUTURE")
    if observed is None:
        reasons.append("POSE_OBSERVED_AT_MISSING")
    if robot.boot_id is None or latest.get("pose_boot_id") != robot.boot_id:
        reasons.append("POSE_BOOT_MISMATCH")
    if latest.get("localization_status") != "OK":
        reasons.append("LOCALIZATION_NOT_OK")
    if identity["state"] != "MATCH":
        reasons.append(f"MAP_{identity['state']}")
    if robot.online_state != "ONLINE":
        state = "OFFLINE"
    elif any(r != f"MAP_{identity['state']}" for r in reasons):
        state = "STALE"
    else:
        state = "LIVE"
    base.update(state=state, reasons=reasons)
    return base


def _legacy_map_id(db, robot: Robot) -> str | None:
    site = db.get(Site, robot.site_id)
    if site is None:
        return None
    map_row = db.scalar(
        select(Map)
        .where(Map.site_id == site.id)
        .order_by(Map.active_version_id.is_(None), Map.code)
    )
    if map_row is None or not map_row.active_version_id:
        return None
    version = db.get(MapVersion, map_row.active_version_id)
    return map_row.id if version is not None and version.storage_version == 1 else None


def console_view(db, robot: Robot, now: datetime | None = None) -> dict[str, Any]:
    from app.core.events import get_redis

    now = now or datetime.now(UTC)
    raw = get_redis().get(f"robot:{robot.vehicle_id}:latest")
    latest = json.loads(raw) if raw else {}
    version: MapVersion | None = None
    mode = "NONE"
    if robot.loaded_scene_version_id and robot.loaded_scene_boot_id == robot.boot_id:
        version = db.get(MapVersion, robot.loaded_scene_version_id)
        mode = "LOADED"
    binding = db.get(RobotConsoleScene, robot.id)
    if version is None and binding is not None:
        version = db.get(MapVersion, binding.map_version_id)
        if version is not None:
            mode = {
                "PUBLISHED": "BOUND_PUBLISHED",
                "DRAFT": "BOUND_DRAFT_PREVIEW",
            }.get(version.status, "BOUND_ARCHIVED")
    scene = None
    if version is not None:
        scene = scene_payload(db, version)
        scene["display_layers"] = display_layers(db, version.id)
    identity = map_identity(latest, scene)
    profile = db.get(RobotIntegrationProfile, robot.id)
    stale_s = float(profile.stale_seconds) if profile else POSE_STALE_DEFAULT_S
    legacy_id = _legacy_map_id(db, robot) if scene is None else None
    return {
        "vehicle_id": robot.vehicle_id,
        "environment": "SIM" if is_synthetic_namespace(robot.vehicle_id) else "REAL",
        "server_now": now.isoformat(),
        "mode": mode,
        "draft_preview": mode == "BOUND_DRAFT_PREVIEW",
        "binding": (
            {
                "map_version_id": binding.map_version_id,
                "bound_at": binding.bound_at.isoformat() if binding.bound_at else None,
            }
            if binding
            else None
        ),
        "scene": scene,
        "map_identity": identity,
        "pose": pose_view(robot, latest, identity, now=now, stale_s=stale_s),
        # the legacy site map may be shown only for a vehicle that is itself on that map; a
        # vehicle with a V2 scene binding or another map NEVER falls back to the demo map
        "legacy_map_allowed": bool(
            scene is None and legacy_id and robot.current_map_id == legacy_id
        ),
        "authority": {
            "is_load": mode == "LOADED",
            "admits_tasks": False,
            "authorises_motion": False,
        },
    }

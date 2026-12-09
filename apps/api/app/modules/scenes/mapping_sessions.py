"""R002 B1: MappingSession lifecycle, VehicleContext projection, and async validation fence.

Implements 01_IMPLEMENTATION_DESIGN §2.1–2.3 and 17_建图资产与首页工作流合同:
- Independent per-entry / per-job MappingSession with strict state machine:
  CREATED -> CAPTURING -> SEALED -> UPLOADING -> INGESTED -> VALIDATING -> VALIDATED
  Terminal states: REJECTED / ABORTED / CLOSED (never reopened).
- Deterministic lock order: Authz recheck -> Robot (FOR UPDATE) -> MappingSession.
- Two-layer idempotency:
  1. Actor authz checked FIRST (before any replay).
  2. (robot_id, entry_event_id) domain uniqueness with canonical request_digest:
     same event + same digest -> replay original record (is_current reflects live pointer,
     never reopens terminal session); same event + different digest -> 409 conflict.
- Stale expected_context_revision -> 409; unresolved active task -> 409.
- Boot change / old boot fence: stale boot_id rejected (D04).
- Display binding (RobotConsoleScene) is strictly separated from authoritative active
  navigation map_version_id (D05).
- Late async validation results for closed/superseded sessions record diagnostics only
  and NEVER activate or overwrite Robot.current_mapping_session_id (MAP-18, R6-02).
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit
from app.core.dependencies import (
    AuthContext,
    DbSession,
    recheck_authz_in_tx,
    request_meta,
    require_permission,
)
from app.core.errors import PlatformError
from app.core.scope import assert_robot_visible, robot_visible
from app.db.models import (
    Map,
    MapVersion,
    MappingSession,
    Robot,
    RobotBootSession,
    RobotConfigSnapshot,
    RobotConsoleScene,
    Site,
    Task,
)

router = APIRouter(prefix="/api/v1/robots", tags=["mapping-sessions"])

TERMINAL_SESSION_STATES = frozenset({"REJECTED", "ABORTED", "CLOSED"})
UNRESOLVED_TASK_STATES = frozenset(
    {"CREATED", "QUEUED", "DISPATCHED", "ACCEPTED", "RUNNING", "EXECUTING"}
)


def _canonical_digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _lock_robot_by_vehicle_id(db: Session, vehicle_id: str) -> Robot:
    stmt = select(Robot).where((Robot.vehicle_id == vehicle_id) | (Robot.id == vehicle_id))
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    robot = db.scalar(stmt)
    if not robot:
        raise PlatformError("RESOURCE_NOT_FOUND", "机器人不存在", status_code=404)
    return robot


def _assert_boot_trusted(db: Session, robot: Robot, boot_id: str) -> None:
    """D04: reject stale/ended boot_id; never allow an old boot to hijack current context."""
    if not boot_id or not boot_id.strip():
        raise PlatformError("BOOT_ID_REQUIRED", "必须提供有效的 boot_id", status_code=422)
    if robot.boot_id and boot_id != robot.boot_id:
        # Check if this boot_id is a known historical ended boot session
        ended = db.scalar(
            select(RobotBootSession).where(
                RobotBootSession.robot_id == robot.id,
                RobotBootSession.boot_id == boot_id,
                RobotBootSession.ended_at.is_not(None),
            )
        )
        if ended is not None:
            raise PlatformError(
                "STALE_BOOT_REJECTED",
                "拒绝使用历史已结束的 boot_id 创建或恢复建图会话",
                status_code=409,
                details={"boot_id": boot_id, "current_boot_id": robot.boot_id},
            )
        raise PlatformError(
            "BOOT_ID_MISMATCH",
            "boot_id 与车辆当前可信启动会话不一致",
            status_code=409,
            details={"boot_id": boot_id, "current_boot_id": robot.boot_id},
        )


def build_vehicle_context(db: Session, robot: Robot) -> dict[str, Any]:
    """Build authoritative VehicleContext (01 §2.1 & 17 §6).

    - MappingSession is valid ONLY if non-terminal AND matches current robot.id, robot.site_id,
      and non-empty robot.boot_id (Q03 / MAP-19 / D04).
    - map_version_id & navigation_eligible are ONLY set when robot has a confirmed
      loaded_scene_version_id matching current boot_id, MapVersion.status == PUBLISHED,
      Map belongs to robot.site_id (and robot.id if set), and if session-bound, the session is
      VALIDATED and matches current valid session (Q03 / MAP-25 / D05).
    - display_scene_id is projected separately from RobotConsoleScene and NEVER substitutes
      for authoritative navigation map_version_id (D05).
    """
    session: MappingSession | None = None
    if robot.current_mapping_session_id:
        candidate_session = db.get(MappingSession, robot.current_mapping_session_id)
        if (
            candidate_session is not None
            and candidate_session.status not in TERMINAL_SESSION_STATES
            and candidate_session.robot_id == robot.id
            and candidate_session.site_id == robot.site_id
            and bool(robot.boot_id)
            and candidate_session.boot_id == robot.boot_id
        ):
            session = candidate_session

    confirmed_map_version_id: str | None = None
    if (
        robot.loaded_scene_version_id
        and robot.loaded_scene_boot_id
        and robot.boot_id
        and robot.loaded_scene_boot_id == robot.boot_id
    ):
        mv = db.get(MapVersion, robot.loaded_scene_version_id)
        if mv and getattr(mv, "status", None) == "PUBLISHED":
            m = db.get(Map, mv.map_id)
            if (
                m is not None
                and getattr(m, "site_id", None) == robot.site_id
                and (getattr(m, "robot_id", None) is None or m.robot_id == robot.id)
            ):
                map_sess_id = getattr(m, "mapping_session_id", None)
                if map_sess_id:
                    if (
                        session is not None
                        and session.status == "VALIDATED"
                        and map_sess_id == session.id
                    ):
                        confirmed_map_version_id = mv.id
                elif session is None:
                    confirmed_map_version_id = mv.id

    console_binding = db.get(RobotConsoleScene, robot.id)
    display_scene_id = console_binding.map_version_id if console_binding else None

    return {
        "robot_id": robot.id,
        "vehicle_id": robot.vehicle_id,
        "site_id": robot.site_id,
        "boot_id": robot.boot_id,
        "mapping_session_id": session.id if session else None,
        "frame_instance_id": session.frame_instance_id if session else None,
        "map_version_id": confirmed_map_version_id,
        "display_scene_id": display_scene_id,
        "navigation_eligible": confirmed_map_version_id is not None,
        "context_revision": int(robot.context_revision or 0),
    }


def _session_payload(
    db: Session,
    robot: Robot,
    session: MappingSession,
    *,
    replayed: bool = False,
) -> dict[str, Any]:
    is_current = (
        robot.current_mapping_session_id == session.id
        and session.status not in TERMINAL_SESSION_STATES
    )
    map_row = db.scalar(select(Map).where(Map.mapping_session_id == session.id))
    return {
        "id": session.id,
        "session_id": session.id,
        "robot_id": session.robot_id,
        "vehicle_id": robot.vehicle_id,
        "site_id": session.site_id,
        "boot_id": session.boot_id,
        "entry_event_id": session.entry_event_id,
        "frame_instance_id": session.frame_instance_id,
        "config_snapshot_id": session.config_snapshot_id,
        "status": session.status,
        "session_revision": int(session.session_revision or 1),
        "manifest_sha256": session.manifest_sha256,
        "manifest_json": session.manifest_json or {},
        "map_id": map_row.id if map_row else None,
        "internal_map_code": map_row.code if map_row else None,
        "source_map_code": map_row.source_map_code if map_row else None,
        "is_current": is_current,
        "replayed": replayed,
        "current_context_revision": int(robot.context_revision or 0),
        "context": build_vehicle_context(db, robot),
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "sealed_at": session.sealed_at.isoformat() if session.sealed_at else None,
        "validated_at": session.validated_at.isoformat() if session.validated_at else None,
        "closed_at": session.closed_at.isoformat() if session.closed_at else None,
        "close_reason": session.close_reason,
    }


class CreateMappingSessionInput(BaseModel):
    entry_event_id: str = Field(min_length=1, max_length=128)
    expected_context_revision: int = Field(ge=0)
    site_id: str = Field(min_length=1, max_length=36)
    boot_id: str = Field(min_length=1, max_length=64)
    config_snapshot_id: str | None = Field(default=None, max_length=36)
    config_json: dict[str, Any] = Field(default_factory=dict)
    vehicle_template_version: str = Field(default="firebot_ros1_standard_v1", max_length=64)


class SealMappingSessionInput(BaseModel):
    expected_session_revision: int = Field(ge=1)
    expected_context_revision: int = Field(ge=0)
    manifest_sha256: str = Field(min_length=16, max_length=64)
    manifest: dict[str, Any] = Field(default_factory=dict)


class CloseMappingSessionInput(BaseModel):
    expected_session_revision: int = Field(ge=1)
    expected_context_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=255)


@router.post("/{vehicle_id}/mapping-sessions", status_code=201)
def create_mapping_session(
    vehicle_id: str,
    payload: CreateMappingSessionInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.asset.upload")),
) -> dict[str, Any]:
    # 1. Re-verify actor authz FIRST (before any idempotency replay!)
    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.asset.upload")

    # 2. Lock Robot (deterministic lock order: Authz -> Robot -> Session)
    robot = _lock_robot_by_vehicle_id(db, vehicle_id)
    assert_robot_visible(db, actor_ctx, robot)

    # 3. Validate site & boot
    site = db.get(Site, payload.site_id)
    if not site:
        raise PlatformError("SITE_NOT_FOUND", "站点不存在", status_code=422)
    if robot.site_id != payload.site_id:
        raise PlatformError(
            "ROBOT_SITE_MISMATCH",
            "站点与车辆当前归属不一致",
            status_code=409,
            details={"robot_site_id": robot.site_id, "requested_site_id": payload.site_id},
        )

    canonical_body = {
        "robot_id": robot.id,
        "site_id": payload.site_id,
        "boot_id": payload.boot_id,
        "entry_event_id": payload.entry_event_id,
        "config_snapshot_id": payload.config_snapshot_id,
        "vehicle_template_version": payload.vehicle_template_version,
        "config_json": payload.config_json,
    }
    digest = _canonical_digest(canonical_body)

    # 4. Domain idempotency check by (robot_id, entry_event_id) BEFORE expected_context_revision
    prior = db.scalar(
        select(MappingSession).where(
            MappingSession.robot_id == robot.id,
            MappingSession.entry_event_id == payload.entry_event_id,
        )
    )
    if prior is not None:
        if prior.request_digest and prior.request_digest != digest:
            raise PlatformError(
                "ENTRY_EVENT_CONFLICT",
                "相同 entry_event_id 对应不同的业务参数",
                status_code=409,
                details={"entry_event_id": payload.entry_event_id},
            )
        # Never reopen terminal session; return original record with current pointer status
        return _session_payload(db, robot, prior, replayed=True)

    # 5. Boot trust & CAS context_revision check
    _assert_boot_trusted(db, robot, payload.boot_id)
    current_rev = int(robot.context_revision or 0)
    if payload.expected_context_revision != current_rev:
        raise PlatformError(
            "CONTEXT_REVISION_CONFLICT",
            "车辆上下文版本已变更，请刷新后重试",
            status_code=409,
            details={"expected": payload.expected_context_revision, "current": current_rev},
        )

    # 6. Reject new session activation if unresolved active task exists (SIM safety guard)
    active_task = db.scalar(
        select(Task.id).where(
            Task.robot_id == robot.id,
            Task.status.in_(UNRESOLVED_TASK_STATES),
        )
    )
    if active_task is not None:
        raise PlatformError(
            "ACTIVE_TASK_UNRESOLVED",
            "车辆存在未收敛的活动任务，拒绝激活新建图会话",
            status_code=409,
            details={"task_id": active_task},
        )

    # 7. Close any previous non-terminal MappingSession and clear current eligibility
    now = datetime.now(UTC)
    prev_sessions = db.scalars(
        select(MappingSession).where(
            MappingSession.robot_id == robot.id,
            MappingSession.status.notin_(TERMINAL_SESSION_STATES),
        )
    ).all()
    for prev in prev_sessions:
        prev.status = "CLOSED"
        prev.closed_at = now
        prev.close_reason = f"SUPERSEDED_BY_ENTRY:{payload.entry_event_id}"
        prev.session_revision = int(prev.session_revision or 1) + 1
    db.flush()

    # Clear active navigation/map pointers so old map is NEVER reused
    robot.loaded_scene_version_id = None
    robot.loaded_scene_digest = None
    robot.loaded_scene_boot_id = None
    robot.current_map_id = None
    robot.current_map_version = None

    # 8. Resolve or create immutable RobotConfigSnapshot
    snapshot_id = payload.config_snapshot_id
    if snapshot_id:
        snap = db.get(RobotConfigSnapshot, snapshot_id)
        if not snap or snap.robot_id != robot.id:
            raise PlatformError("CONFIG_SNAPSHOT_NOT_FOUND", "配置快照不存在或不属于该车辆", status_code=422)
    else:
        cfg_sha = _canonical_digest(payload.config_json)
        snap = RobotConfigSnapshot(
            robot_id=robot.id,
            vehicle_template_version=payload.vehicle_template_version,
            config_sha256=cfg_sha,
            config_json=payload.config_json,
            created_by=actor_ctx.user.id,
        )
        db.add(snap)
        db.flush()
        snapshot_id = snap.id

    # 9. Create new MappingSession and atomically advance pointer + context_revision
    session = MappingSession(
        robot_id=robot.id,
        site_id=payload.site_id,
        boot_id=payload.boot_id,
        entry_event_id=payload.entry_event_id,
        frame_instance_id=f"frame-{uuid4().hex[:16]}",
        config_snapshot_id=snapshot_id,
        status="CAPTURING",
        session_revision=1,
        request_digest=digest,
        created_by=actor_ctx.user.id,
    )
    db.add(session)
    db.flush()

    robot.current_mapping_session_id = session.id
    robot.context_revision = current_rev + 1
    if not robot.boot_id:
        robot.boot_id = payload.boot_id

    write_audit(
        db,
        action="MAPPING_SESSION_CREATE",
        resource_type="MAPPING_SESSION",
        user_id=actor_ctx.user.id,
        robot_id=robot.id,
        resource_id=session.id,
        after={
            "entry_event_id": session.entry_event_id,
            "frame_instance_id": session.frame_instance_id,
            "boot_id": session.boot_id,
            "context_revision": robot.context_revision,
        },
        **request_meta(request),
    )
    db.commit()
    return _session_payload(db, robot, session, replayed=False)


@router.get("/{vehicle_id}/mapping-sessions/{session_id}")
def get_mapping_session(
    vehicle_id: str,
    session_id: str,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.read")),
) -> dict[str, Any]:
    robot = db.scalar(select(Robot).where((Robot.vehicle_id == vehicle_id) | (Robot.id == vehicle_id)))
    if not robot or not robot_visible(db, auth, robot):
        raise PlatformError("RESOURCE_NOT_FOUND", "机器人不存在", status_code=404)
    session = db.get(MappingSession, session_id)
    if not session or session.robot_id != robot.id:
        raise PlatformError("RESOURCE_NOT_FOUND", "建图会话不存在", status_code=404)
    is_current = (
        robot.current_mapping_session_id == session.id
        and session.status not in TERMINAL_SESSION_STATES
    )
    if not is_current and "map.history.read" not in auth.permissions:
        raise PlatformError("PERMISSION_DENIED", "查看历史建图会话需要 map.history.read 权限", status_code=403)
    return _session_payload(db, robot, session, replayed=False)


@router.post("/{vehicle_id}/mapping-sessions/{session_id}/seal")
def seal_mapping_session(
    vehicle_id: str,
    session_id: str,
    payload: SealMappingSessionInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.asset.upload")),
) -> dict[str, Any]:
    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.asset.upload")
    robot = _lock_robot_by_vehicle_id(db, vehicle_id)
    assert_robot_visible(db, actor_ctx, robot)

    stmt = select(MappingSession).where(
        MappingSession.id == session_id, MappingSession.robot_id == robot.id
    )
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    session = db.scalar(stmt)
    if not session:
        raise PlatformError("RESOURCE_NOT_FOUND", "建图会话不存在", status_code=404)

    # Idempotent retry if already SEALED with exact same manifest_sha256
    if session.status == "SEALED" and session.manifest_sha256 == payload.manifest_sha256:
        return _session_payload(db, robot, session, replayed=True)

    if session.status in TERMINAL_SESSION_STATES:
        raise PlatformError("SESSION_TERMINAL", "已终态建图会话不可封存或重新开启", status_code=409)
    if session.status != "CAPTURING":
        raise PlatformError(
            "INVALID_SESSION_STATE",
            f"当前状态 {session.status} 不允许封存",
            status_code=409,
        )
    if robot.current_mapping_session_id != session.id:
        raise PlatformError("SESSION_NOT_CURRENT", "建图会话已非当前活动会话", status_code=409)
    if int(session.session_revision or 1) != payload.expected_session_revision:
        raise PlatformError("SESSION_REVISION_CONFLICT", "建图会话版本冲突", status_code=409)
    if int(robot.context_revision or 0) != payload.expected_context_revision:
        raise PlatformError("CONTEXT_REVISION_CONFLICT", "车辆上下文版本冲突", status_code=409)

    session.status = "SEALED"
    session.manifest_sha256 = payload.manifest_sha256
    session.manifest_json = payload.manifest
    session.sealed_at = datetime.now(UTC)
    session.session_revision = int(session.session_revision or 1) + 1

    write_audit(
        db,
        action="MAPPING_SESSION_SEAL",
        resource_type="MAPPING_SESSION",
        user_id=actor_ctx.user.id,
        robot_id=robot.id,
        resource_id=session.id,
        after={"manifest_sha256": session.manifest_sha256, "session_revision": session.session_revision},
        **request_meta(request),
    )
    db.commit()
    return _session_payload(db, robot, session, replayed=False)


@router.post("/{vehicle_id}/mapping-sessions/{session_id}/close")
def close_mapping_session(
    vehicle_id: str,
    session_id: str,
    payload: CloseMappingSessionInput,
    request: Request,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("map.asset.upload")),
) -> dict[str, Any]:
    actor_ctx = recheck_authz_in_tx(db, auth, required_permission="map.asset.upload")
    robot = _lock_robot_by_vehicle_id(db, vehicle_id)
    assert_robot_visible(db, actor_ctx, robot)

    stmt = select(MappingSession).where(
        MappingSession.id == session_id, MappingSession.robot_id == robot.id
    )
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    session = db.scalar(stmt)
    if not session:
        raise PlatformError("RESOURCE_NOT_FOUND", "建图会话不存在", status_code=404)

    # Idempotent repeat close
    if session.status == "CLOSED":
        return _session_payload(db, robot, session, replayed=True)
    if session.status in TERMINAL_SESSION_STATES:
        raise PlatformError("SESSION_TERMINAL", f"会话已处于终态 {session.status}", status_code=409)

    if int(session.session_revision or 1) != payload.expected_session_revision:
        raise PlatformError("SESSION_REVISION_CONFLICT", "建图会话版本冲突", status_code=409)
    if int(robot.context_revision or 0) != payload.expected_context_revision:
        raise PlatformError("CONTEXT_REVISION_CONFLICT", "车辆上下文版本冲突", status_code=409)

    session.status = "CLOSED"
    session.closed_at = datetime.now(UTC)
    session.close_reason = payload.reason
    session.session_revision = int(session.session_revision or 1) + 1

    if robot.current_mapping_session_id == session.id:
        robot.current_mapping_session_id = None
        robot.loaded_scene_version_id = None
        robot.loaded_scene_digest = None
        robot.loaded_scene_boot_id = None
        robot.current_map_id = None
        robot.current_map_version = None
        robot.context_revision = int(robot.context_revision or 0) + 1

    write_audit(
        db,
        action="MAPPING_SESSION_CLOSE",
        resource_type="MAPPING_SESSION",
        user_id=actor_ctx.user.id,
        robot_id=robot.id,
        resource_id=session.id,
        after={"reason": payload.reason, "context_revision": robot.context_revision},
        **request_meta(request),
    )
    db.commit()
    return _session_payload(db, robot, session, replayed=False)


def apply_validation_result(
    db: Session,
    *,
    robot_id: str,
    session_id: str,
    frame_instance_id: str,
    expected_session_revision: int,
    expected_context_revision: int,
    manifest_sha256: str,
    passed: bool,
    diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Internal service/worker callback for async map validation (MAP-18, R6-02).

    Verifies full identity (robot_id, session_id, frame_instance_id, session_revision,
    context_revision, manifest_sha256) under Robot->Session lock. If stale, closed, or
    superseded, records a historical diagnostic entry ONLY and NEVER activates the session
    or modifies Robot.current_mapping_session_id.
    """
    stmt = select(Robot).where(Robot.id == robot_id)
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    robot = db.scalar(stmt)
    if not robot:
        return {"applied": False, "reason": "ROBOT_NOT_FOUND"}

    s_stmt = select(MappingSession).where(
        MappingSession.id == session_id, MappingSession.robot_id == robot.id
    )
    if db.get_bind().dialect.name == "postgresql":
        s_stmt = s_stmt.with_for_update()
    session = db.scalar(s_stmt)
    if not session:
        return {"applied": False, "reason": "SESSION_NOT_FOUND"}

    entry = {
        "observed_at": datetime.now(UTC).isoformat(),
        "frame_instance_id": frame_instance_id,
        "expected_session_revision": expected_session_revision,
        "expected_context_revision": expected_context_revision,
        "manifest_sha256": manifest_sha256,
        "passed": passed,
        "diagnostic": diagnostic or {},
    }

    stale_reason: str | None = None
    if session.status in TERMINAL_SESSION_STATES:
        stale_reason = "SESSION_ALREADY_TERMINAL"
    elif robot.current_mapping_session_id != session.id:
        stale_reason = "SESSION_SUPERSEDED"
    elif not robot.boot_id or session.boot_id != robot.boot_id:
        stale_reason = "BOOT_ID_MISMATCH"
    elif session.frame_instance_id != frame_instance_id:
        stale_reason = "FRAME_INSTANCE_MISMATCH"
    elif int(session.session_revision or 1) != expected_session_revision:
        stale_reason = "SESSION_REVISION_STALE"
    elif int(robot.context_revision or 0) != expected_context_revision:
        stale_reason = "CONTEXT_REVISION_STALE"
    elif not manifest_sha256 or not session.manifest_sha256 or session.manifest_sha256 != manifest_sha256:
        stale_reason = "MANIFEST_DIGEST_MISMATCH"
    elif session.status not in ("INGESTED", "VALIDATING"):
        stale_reason = f"INVALID_STATE:{session.status}"

    if stale_reason:
        entry["applied"] = False
        entry["reason"] = stale_reason
        history = list(session.validation_diagnostics_json or [])
        history.append(entry)
        session.validation_diagnostics_json = history
        db.flush()
        return {"applied": False, "reason": stale_reason, "status": session.status}

    entry["applied"] = True
    history = list(session.validation_diagnostics_json or [])
    history.append(entry)
    session.validation_diagnostics_json = history
    session.session_revision = int(session.session_revision or 1) + 1
    if passed:
        session.status = "VALIDATED"
        session.validated_at = datetime.now(UTC)
    else:
        session.status = "REJECTED"
        session.closed_at = datetime.now(UTC)
        session.close_reason = "VALIDATION_FAILED"
        if robot.current_mapping_session_id == session.id:
            robot.current_mapping_session_id = None
            robot.loaded_scene_version_id = None
            robot.loaded_scene_digest = None
            robot.loaded_scene_boot_id = None
            robot.current_map_id = None
            robot.current_map_version = None
            robot.context_revision = int(robot.context_revision or 0) + 1
    db.flush()
    return {"applied": True, "status": session.status, "session_revision": session.session_revision}

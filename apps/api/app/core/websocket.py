from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.core.audit import write_audit
from app.core.config import get_settings
from app.core.errors import PlatformError
from app.core.events import EVENT_STREAM, decode_stream_event, get_redis
from app.core.metrics import ws_connection_total, ws_resync_total
from app.core.scope import allowed_site_ids
from app.db.models import (
    Command,
    Enterprise,
    ManualControlSession,
    Map,
    MapVersion,
    ParkingSlot,
    Robot,
    User,
)
from app.db.session import SessionLocal
from app.modules.commands.service import build_command_payload, enqueue_safety_command

STREAM_BLOCK_MS = 1_000
# WEB-R1-MIN：已建立的 WS 连接按此间隔复核账号状态与 token_version；
# 账号停用 / 角色变更 / 重置密码后旧 WS 最迟在该间隔内被关闭（4401）。
SESSION_RECHECK_SECONDS = 2.0


EXEMPT_CONTROL_EVENTS = frozenset({"heartbeat", "resync_required", "session_revoked"})

# R002 B2 + RC1-FIX Q01 (AUTH-23..26): explicit event_type -> required functional permission registry.
# Exhaustively aligned with all real producers in services/mqtt-ingress, services/vehicle_agent_ingress,
# and apps/api/app/modules/*. Any unknown event_type is denied fail-closed.
EVENT_REQUIRED_PERMISSION: dict[str, str] = {
    # Location / pose
    "vehicle.location": "robot.location.read",
    "vehicle.odom": "robot.location.read",
    "robot.pose": "robot.location.read",
    "robot.location": "robot.location.read",
    "location.updated": "robot.location.read",
    # Telemetry / sensors / channels
    "vehicle.sensor": "robot.telemetry.read",
    "vehicle.battery": "robot.telemetry.read",
    "vehicle.smoke": "robot.telemetry.read",
    "vehicle.infrared": "robot.telemetry.read",
    "vehicle.top_ir": "robot.telemetry.read",
    "vehicle.bottom_ir": "robot.telemetry.read",
    "vehicle.gas": "robot.telemetry.read",
    "vehicle.water": "robot.telemetry.read",
    "vehicle.temperature": "robot.telemetry.read",
    "vehicle.telemetry": "robot.telemetry.read",
    "telemetry.updated": "robot.telemetry.read",
    "robot.telemetry": "robot.telemetry.read",
    "sensor.updated": "robot.telemetry.read",
    # Vehicle / robot status & lifecycle
    "vehicle.status": "robot.read",
    "vehicle.capabilities": "robot.read",
    "vehicle.online": "robot.read",
    "vehicle.offline": "robot.read",
    "vehicle.stale": "robot.read",
    "vehicle.degraded": "robot.read",
    "vehicle.rebooted": "robot.read",
    "vehicle.agent_state": "robot.read",
    "vehicle.agent_event": "robot.read",
    "robot.status": "robot.read",
    "robot.availability": "robot.read",
    "robot.updated": "robot.read",
    # Alarms
    "alarm.created": "alarm.read",
    "alarm.updated": "alarm.read",
    "fire.alarm": "alarm.read",
    # Tasks, commands & stop operations
    "task.created": "task.read",
    "task.updated": "task.read",
    "command.updated": "task.read",
    "command.ack": "task.read",
    "operation.stop.updated": "task.read",
    # Maps / scenes / mapping sessions
    "map.version.published": "map.read",
    "scene.updated": "map.read",
    "scene.published": "map.read",
    "scene.loaded": "map.read",
    "mapping_session.updated": "map.read",
    # System-wide runtime switches
    "system.cloud_link": "robot.read",
}

HISTORICAL_SCOPED_EVENTS = frozenset(
    {"task.created", "task.updated", "alarm.created", "alarm.updated", "fire.alarm"}
)

LOCATION_FIELDS = frozenset(
    {"position", "x", "y", "theta", "yaw", "pose", "pose_observed_at", "pose_received_at"}
)
TELEMETRY_FIELDS = frozenset(
    {"battery", "smoke", "infrared", "top_ir", "bottom_ir", "gas", "temperature", "sensor"}
)


class WsScope:
    """单个 WS 连接的权威权限 + 数据范围过滤（GLOBAL 仍逐事件校验功能权限与资源身份）。"""

    def __init__(
        self,
        robot_ids: set[str] | None,
        slot_ids: set[str] | None,
        *,
        permissions: set[str] | None = None,
        robot_to_vehicle: dict[str, str] | None = None,
        site_ids: set[str] | None = None,
        direct_robot_ids: set[str] | None = None,
    ) -> None:
        self.robot_ids = robot_ids
        self.slot_ids = slot_ids
        self.permissions: set[str] = set(permissions or ())
        self.robot_to_vehicle: dict[str, str] = dict(robot_to_vehicle or {})
        self.vehicle_to_robot: dict[str, str] = {v: k for k, v in self.robot_to_vehicle.items()}
        self.vehicle_ids: set[str] = set(self.robot_to_vehicle.values())
        self.site_ids: set[str] | None = set(site_ids) if site_ids is not None else (
            None if robot_ids is None else set()
        )
        self.direct_robot_ids: set[str] = set(direct_robot_ids or ())

    def _resolve_robot_id(self, robot_id: object, vehicle_id: object) -> str | None:
        if robot_id:
            rid = str(robot_id)
            if self.robot_to_vehicle:
                if rid in self.robot_to_vehicle:
                    return rid
                if rid in self.vehicle_to_robot:
                    return self.vehicle_to_robot[rid]
                return None
            return rid
        if vehicle_id:
            vid = str(vehicle_id)
            if self.robot_to_vehicle:
                return self.vehicle_to_robot.get(vid)
            return vid
        return None

    def allows(self, event: dict) -> bool:
        event_type = str(event.get("event_type") or "").strip()
        if event_type in EXEMPT_CONTROL_EVENTS:
            return True
        required_perm = EVENT_REQUIRED_PERMISSION.get(event_type)
        if not required_perm:
            return False  # AUTH-24: unknown event_type denied fail-closed
        if required_perm not in self.permissions:
            return False  # AUTH-23 & AUTH-25: functional permission checked even for GLOBAL
        data = event.get("data")
        if not isinstance(data, dict):
            return False
        robot_id = data.get("robot_id")
        vehicle_id = data.get("vehicle_id") or data.get("robot_vehicle_id")
        slot_id = data.get("parking_slot_id")
        site_id_snapshot = data.get("site_id_snapshot")
        site_id = data.get("site_id")
        if not robot_id and not vehicle_id and not slot_id and not site_id_snapshot and not site_id:
            return False  # AUTH-24: missing resource identity denied fail-closed

        # Authoritative resource identity & multi-ID consistency check (AUTH-24, even for GLOBAL)
        if self.robot_to_vehicle and (robot_id or vehicle_id):
            if robot_id:
                rid_s = str(robot_id)
                if rid_s not in self.robot_to_vehicle and rid_s not in self.vehicle_to_robot:
                    return False  # Unknown robot_id rejected even for GLOBAL
            if vehicle_id:
                vid_s = str(vehicle_id)
                if vid_s not in self.vehicle_to_robot:
                    return False  # Unknown vehicle_id rejected even for GLOBAL
            if robot_id and vehicle_id:
                expected_vid = self.robot_to_vehicle.get(str(robot_id))
                if expected_vid is not None and expected_vid != str(vehicle_id):
                    return False
                expected_rid = self.vehicle_to_robot.get(str(vehicle_id))
                if expected_rid is not None and expected_rid != str(robot_id):
                    return False

        if self.robot_ids is None:
            return True  # GLOBAL after permission + known-resource checks

        resolved_rid = self._resolve_robot_id(robot_id, vehicle_id)

        # AUTH-24/28/31: Historical Task/Alarm events use frozen site_id_snapshot (not current robot site)
        if event_type in HISTORICAL_SCOPED_EVENTS:
            if resolved_rid and resolved_rid in self.direct_robot_ids:
                return True
            if site_id_snapshot is not None:
                return bool(self.site_ids and str(site_id_snapshot) in self.site_ids)
            attribution_state = data.get("attribution_state")
            if attribution_state in ("FROZEN", "LEGACY_UNRESOLVED"):
                return False
            if slot_id and self.slot_ids is not None:
                return str(slot_id) in self.slot_ids

        if robot_id:
            if str(robot_id) not in self.robot_ids and str(robot_id) not in self.vehicle_ids:
                return False
        if vehicle_id:
            if str(vehicle_id) not in self.vehicle_ids:
                return False
        if slot_id and self.slot_ids is not None:
            if str(slot_id) not in self.slot_ids:
                return False
        if not robot_id and not vehicle_id and not slot_id and site_id:
            if not self.site_ids or str(site_id) not in self.site_ids:
                return False
        return True

    def project(self, event: dict) -> dict:
        """Strip fields requiring permissions the user does not hold (AUTH-25)."""
        data = event.get("data")
        if not isinstance(data, dict):
            return event
        event_type = str(event.get("event_type") or "").strip()
        if event_type in EXEMPT_CONTROL_EVENTS:
            return event
        need_strip_loc = "robot.location.read" not in self.permissions
        need_strip_tel = "robot.telemetry.read" not in self.permissions
        if not need_strip_loc and not need_strip_tel:
            return event
        projected = dict(data)
        if need_strip_loc:
            for k in LOCATION_FIELDS:
                projected.pop(k, None)
        if need_strip_tel:
            for k in TELEMETRY_FIELDS:
                projected.pop(k, None)
        return {**event, "data": projected}


def session_identity_valid(user_id: str, token_version: int) -> tuple[bool, WsScope | None]:
    """复核账号仍 ACTIVE、未改密码/权限；返回最新权限与资源范围。"""
    from app.core.dependencies import build_auth_context
    from app.core.scope import allowed_direct_robot_ids, scoped_robot_ids

    with SessionLocal() as db:
        user = db.get(User, user_id)
        if (
            not user
            or user.status != "ACTIVE"
            or int(user.token_version or 0) != int(token_version)
            or user.must_change_password
        ):
            return False, None
        if getattr(user, "enterprise_id", None):
            ent = db.get(Enterprise, user.enterprise_id)
            if not ent or ent.status != "ACTIVE":
                return False, None
        ctx = build_auth_context(db, user)
        if "robot.read" not in ctx.permissions and "alarm.read" not in ctx.permissions:
            return False, None
        all_robots = db.execute(select(Robot.id, Robot.vehicle_id)).all()
        all_r2v = {str(r.id): str(r.vehicle_id) for r in all_robots}
        if ctx.scope_mode == "GLOBAL":
            return True, WsScope(
                None, None, permissions=ctx.permissions, robot_to_vehicle=all_r2v
            )
        visible_robots = scoped_robot_ids(db, ctx) or set()
        r2v = {rid: all_r2v[rid] for rid in visible_robots if rid in all_r2v}
        sites = allowed_site_ids(db, ctx) or set()
        direct_robots = allowed_direct_robot_ids(ctx)
        slot_ids = set()
        if sites:
            slot_ids = set(
                db.scalars(
                    select(ParkingSlot.id)
                    .join(MapVersion, MapVersion.id == ParkingSlot.map_version_id)
                    .join(Map, Map.id == MapVersion.map_id)
                    .where(Map.site_id.in_(sites))
                ).all()
            )
        elif direct_robots and ctx.enterprise_id:
            r_maps = set(
                m
                for m in db.scalars(
                    select(Robot.current_map_id).where(Robot.id.in_(direct_robots))
                ).all()
                if m
            )
            if r_maps:
                slot_ids = set(
                    db.scalars(
                        select(ParkingSlot.id)
                        .join(MapVersion, MapVersion.id == ParkingSlot.map_version_id)
                        .where(MapVersion.map_id.in_(r_maps))
                    ).all()
                )
        scope = WsScope(
            set(r2v.keys()),
            slot_ids,
            permissions=ctx.permissions,
            robot_to_vehicle=r2v,
            site_ids=sites,
            direct_robot_ids=direct_robots,
        )
        return True, scope


def stream_tuple(value: str) -> tuple[int, int]:
    left, right = value.split("-", 1)
    return int(left), int(right)


def release_user_leases(user_id: str, reason: str) -> None:
    redis = get_redis()
    with SessionLocal.begin() as db:
        for key in redis.scan_iter("manual:lease:*"):
            raw = redis.get(key)
            if not raw:
                continue
            lease = json.loads(raw)
            if lease.get("user_id") != user_id:
                continue
            redis.delete(key)
            session = db.scalar(
                select(ManualControlSession).where(
                    ManualControlSession.lease_id == lease["lease_id"]
                )
            )
            if session and session.state == "HELD":
                session.state = "FORCE_RELEASED"
                session.ended_at = datetime.now(UTC)
                session.end_reason = reason
            robot = db.get(Robot, lease["robot_id"])
            if robot:
                payload = build_command_payload(
                    robot=robot,
                    operator_id=user_id,
                    cmd="stop_motion",
                    params={"reason": reason},
                    ttl_ms=5_000,
                    priority=90,
                )
                command = Command(
                    command_id=payload["command_id"],
                    correlation_id=payload["correlation_id"],
                    robot_id=robot.id,
                    cmd="stop_motion",
                    priority=90,
                    payload_json=payload,
                    lifecycle_status="CREATED",
                    issued_by=user_id,
                    issued_at=datetime.fromisoformat(payload["issued_at"]),
                    expires_at=datetime.fromisoformat(payload["expires_at"]),
                )
                db.add(command)
                db.flush()
                if robot.online_state in {"STALE", "OFFLINE"}:
                    command.lifecycle_status = "PUBLISHED_UNCONFIRMED"
                    command.ack_reason = "OFFLINE_NOT_DELIVERED"
                else:
                    enqueue_safety_command(payload)
                write_audit(
                    db,
                    action="STOP_MOTION_ON_WS_DISCONNECT",
                    resource_type="COMMAND",
                    user_id=user_id,
                    robot_id=robot.id,
                    resource_id=command.command_id,
                    after={"reason": reason, "lifecycle_status": command.lifecycle_status},
                    actor_type="SYSTEM",
                )


async def monitor_socket(websocket: WebSocket, ticket: str, after: str = "0-0") -> None:
    settings = get_settings()
    origin = websocket.headers.get("origin")
    if origin and origin not in settings.origins:
        await websocket.close(code=4403)
        return
    raw_ticket = get_redis().getdel(f"ws-ticket:{ticket}")
    if not raw_ticket:
        await websocket.close(code=4401)
        return
    identity = json.loads(raw_ticket)
    token_version = int(identity.get("token_version", 0))
    valid, scope = await asyncio.to_thread(
        session_identity_valid, identity["user_id"], token_version
    )
    if not valid or scope is None:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    ws_connection_total.inc()
    redis = get_redis()
    first = redis.xrange(EVENT_STREAM, count=1)
    if after != "0-0" and first and stream_tuple(after) < stream_tuple(str(first[0][0])):
        ws_resync_total.inc()
        await websocket.send_json(
            {"event_type": "resync_required", "reason": "REPLAY_WINDOW_EXPIRED"}
        )
        await websocket.close(code=4009)
        ws_connection_total.dec()
        return
    cursor = after
    loop = asyncio.get_running_loop()
    last_check = loop.time()
    try:
        while True:
            if loop.time() - last_check >= SESSION_RECHECK_SECONDS:
                last_check = loop.time()
                valid, refreshed = await asyncio.to_thread(
                    session_identity_valid, identity["user_id"], token_version
                )
                if not valid or refreshed is None:
                    await websocket.send_json(
                        {"event_type": "session_revoked", "reason": "SESSION_INVALIDATED"}
                    )
                    await websocket.close(code=4401)
                    break
                scope = refreshed
            # The shared Redis client has a two-second socket timeout. Keep the
            # blocking read below that limit so an idle event stream emits a
            # heartbeat instead of looking like a broken WebSocket.
            rows = await asyncio.to_thread(
                redis.xread, {EVENT_STREAM: cursor}, 100, STREAM_BLOCK_MS
            )
            if not rows:
                await websocket.send_json({"event_type": "heartbeat", "stream_id": cursor})
                continue
            # R002 B2: recheck authz generation before flushing every batch
            valid, refreshed = await asyncio.to_thread(
                session_identity_valid, identity["user_id"], token_version
            )
            if not valid or refreshed is None:
                await websocket.send_json(
                    {"event_type": "session_revoked", "reason": "SESSION_INVALIDATED"}
                )
                await websocket.close(code=4401)
                break
            scope = refreshed
            last_check = loop.time()
            for _, events in rows:
                for stream_id, fields in events:
                    sid = str(stream_id)
                    event = decode_stream_event(sid, fields)
                    cursor = sid
                    if not scope.allows(event):
                        continue
                    await websocket.send_json(scope.project(event))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        ws_connection_total.dec()
        await asyncio.to_thread(release_user_leases, identity["user_id"], "WEBSOCKET_DISCONNECT")

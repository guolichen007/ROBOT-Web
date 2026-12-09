"""Firebot R002 R2 — MediaMTX v1.18.2 Durable Per-Session Registry & Revocation Reconciler.

Verified against bluenviron/mediamtx v1.18.2 source:
- HTTP auth callback JSON supplies `id` (*uuid.UUID) and `protocol` ("webrtc" for WHEP).
- Control API endpoints (private internal network ONLY, never exposed to browser):
  - GET  /v3/webrtcsessions/list
  - GET  /v3/webrtcsessions/get/{id}
  - POST /v3/webrtcsessions/kick/{id}

Handles M01–M08:
- Persists every admitted read session BEFORE returning 2xx to MediaMTX.
- Re-evaluates active sessions via authoritative DB AuthContext; unaffected users/streams continue.
- Handshake race (M03): 404 on kick within grace window keeps REVOKE_PENDING for bounded retry.
- Control API outage (M06): marks session UNKNOWN & sets instance HOLD (blocks new restricted reads).
- Unattributed live read sessions after restart: kicks ONLY those unknown read sessions.
"""

from __future__ import annotations

import logging
import os
import urllib.error
import urllib.request
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.dependencies import build_auth_context
from app.core.errors import PlatformError
from app.core.scope import robot_visible
from app.db.models import MediaReadSession, Robot, User

logger = logging.getLogger("media-session-mgr")

HANDSHAKE_GRACE_SECONDS = 15.0
MAX_REVOKE_RETRIES = 12
OPEN_SESSION_STATES = frozenset({"PENDING", "ACTIVE", "REVOKE_PENDING", "UNKNOWN"})


class MediaControlAPIError(RuntimeError):
    """Raised when MediaMTX v1.18.2 Control API is unreachable or returns 5xx."""


class MediaControlClient(Protocol):
    def list_webrtc_sessions(self) -> list[dict[str, Any]]: ...
    def get_webrtc_session(self, session_id: str) -> dict[str, Any] | None: ...
    def kick_webrtc_session(self, session_id: str) -> bool: ...


@dataclass
class HttpMediaMTXClient:
    """Real HTTP client for MediaMTX v1.18.2 Control API (:9997)."""

    base_url: str
    timeout_s: float = 2.5

    def _request(self, method: str, path: str) -> tuple[int, dict[str, Any]]:
        url = f"{self.base_url.rstrip('/')}{path}"
        req = urllib.request.Request(url, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8")
                return int(resp.status), (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return 404, {}
            raise MediaControlAPIError(f"MediaMTX Control API HTTP {exc.code} on {method} {path}") from exc
        except Exception as exc:
            raise MediaControlAPIError(f"MediaMTX Control API unreachable: {exc}") from exc

    def list_webrtc_sessions(self) -> list[dict[str, Any]]:
        """Paginate MediaMTX v1.18.2 /v3/webrtcsessions/list so >100 sessions are never missed (Q10)."""
        all_items: list[dict[str, Any]] = []
        page = 0
        items_per_page = 100
        while True:
            status, body = self._request(
                "GET", f"/v3/webrtcsessions/list?page={page}&itemsPerPage={items_per_page}"
            )
            if status != 200:
                raise MediaControlAPIError(f"Unexpected status {status} from /v3/webrtcsessions/list")
            items = body.get("items")
            if isinstance(items, list):
                all_items.extend(items)
            page_count = int(body.get("pageCount") or 1)
            page += 1
            if page >= page_count or not items:
                break
        return all_items

    def get_webrtc_session(self, session_id: str) -> dict[str, Any] | None:
        status, body = self._request("GET", f"/v3/webrtcsessions/get/{session_id}")
        if status == 404:
            return None
        if status != 200:
            raise MediaControlAPIError(f"Unexpected status {status} from get/{session_id}")
        return body

    def kick_webrtc_session(self, session_id: str) -> bool:
        """Returns True if kicked (200), False if not found (404)."""
        status, _ = self._request("POST", f"/v3/webrtcsessions/kick/{session_id}")
        if status == 404:
            return False
        if status not in (200, 204):
            raise MediaControlAPIError(f"Unexpected status {status} from kick/{session_id}")
        return True


# Per-instance Control API health state (M06 fail-closed HOLD on outage)
_INSTANCE_DEGRADED: dict[str, str | None] = {}


def default_media_instance_id() -> str:
    return os.environ.get("MEDIAMTX_INSTANCE_ID", "mediamtx-v1-18-2-default").strip() or "mediamtx-v1-18-2-default"


def default_control_client() -> HttpMediaMTXClient | None:
    url = os.environ.get("MEDIAMTX_CONTROL_API_URL", "").strip()
    if not url:
        return None
    return HttpMediaMTXClient(base_url=url)


def set_instance_degraded(instance_id: str, reason: str | None) -> None:
    if reason is None:
        _INSTANCE_DEGRADED.pop(instance_id, None)
    else:
        _INSTANCE_DEGRADED[instance_id] = reason


def instance_degraded_reason(instance_id: str, db: Session | None = None) -> str | None:
    """Q04/Q10: Persistent + aggregated per-instance HOLD check.

    Survives API process restarts by inspecting DB for any unresolved UNKNOWN sessions on
    this media_instance_id, in addition to live Control API outage flags.
    """
    mem_reason = _INSTANCE_DEGRADED.get(instance_id)
    if mem_reason:
        return mem_reason
    if db is not None:
        has_unknown = db.scalar(
            select(MediaReadSession.id)
            .where(
                MediaReadSession.media_instance_id == instance_id,
                MediaReadSession.state == "UNKNOWN",
            )
            .limit(1)
        )
        if has_unknown is not None:
            return "UNRESOLVED_UNKNOWN_SESSIONS"
    return None


def parse_valid_uuid(raw_id: str | None) -> str:
    val = (raw_id or "").strip()
    if not val:
        raise PlatformError(
            "MEDIA_SESSION_ID_REQUIRED",
            "MediaMTX 回调缺少有效 UUID 会话标识 id",
            status_code=403,
        )
    try:
        parsed = UUID(val)
    except ValueError as exc:
        raise PlatformError(
            "MEDIA_SESSION_ID_INVALID",
            "MediaMTX 回调会话标识 id 不是合法 UUID",
            status_code=403,
        ) from exc
    return str(parsed)


def register_read_session(
    db: Session,
    *,
    media_instance_id: str,
    session_id: str,
    protocol: str,
    user_id: str,
    authz_revision: int,
    robot_id: str,
    stream_id: str,
    camera: str,
    ticket_jti: str,
    now: datetime | None = None,
) -> MediaReadSession:
    """Persistently record an admitted MediaMTX v1.18.2 WebRTC read session BEFORE returning 2xx."""
    now = now or datetime.now(UTC)
    degraded = instance_degraded_reason(media_instance_id, db=db)
    if degraded:
        raise PlatformError(
            "MEDIA_CONTROL_API_HOLD",
            f"媒体控制面异常（{degraded}），已暂停新的受限播放准入",
            status_code=503,
        )
    proto = (protocol or "").strip().lower()
    if proto != "webrtc":
        raise PlatformError(
            "MEDIA_PROTOCOL_FORBIDDEN",
            f"受限媒体读通道仅允许 webrtc 协议，拒绝 {proto or 'empty'}",
            status_code=403,
        )
    canonical_sid = parse_valid_uuid(session_id)

    existing = db.scalar(
        select(MediaReadSession).where(
            MediaReadSession.media_instance_id == media_instance_id,
            MediaReadSession.session_id == canonical_sid,
        )
    )
    if existing is not None:
        # Idempotent retry for exact same identity; reject conflicting identity (M04)
        if (
            existing.user_id == user_id
            and existing.stream_id == stream_id
            and existing.camera == camera
            and existing.ticket_jti == ticket_jti
            and existing.state in ("PENDING", "ACTIVE")
        ):
            existing.last_checked_at = now
            db.flush()
            return existing
        raise PlatformError(
            "MEDIA_SESSION_CONFLICT",
            "媒体会话 UUID 冲突或已撤销",
            status_code=403,
        )

    row = MediaReadSession(
        media_instance_id=media_instance_id,
        session_id=canonical_sid,
        protocol=proto,
        user_id=user_id,
        authz_revision=authz_revision,
        robot_id=robot_id,
        stream_id=stream_id,
        camera=camera,
        ticket_jti=ticket_jti,
        state="ACTIVE",
        authorized_at=now,
        last_checked_at=now,
    )
    db.add(row)
    db.flush()
    return row


def _camera_permission(camera_type: str | None) -> str:
    cam = (camera_type or "").upper()
    if "THERMAL" in cam or "IR" in cam:
        return "media.thermal.read"
    return "media.live.read"


def session_still_authorized(db: Session, row: MediaReadSession) -> tuple[bool, str | None]:
    """Authoritatively re-verify whether an admitted MediaReadSession may continue playing."""
    user = db.get(User, row.user_id)
    if not user or user.status != "ACTIVE":
        return False, "USER_INACTIVE"
    if user.must_change_password:
        return False, "MUST_CHANGE_PASSWORD"
    if int(user.token_version or 0) != int(row.authz_revision):
        return False, "AUTHZ_REVISION_CHANGED"
    ctx = build_auth_context(db, user)
    if "robot.read" not in ctx.permissions:
        return False, "MISSING_ROBOT_READ"
    needed = _camera_permission(row.camera)
    if needed not in ctx.permissions:
        return False, f"MISSING_{needed.upper()}"
    robot = db.get(Robot, row.robot_id)
    if not robot or not robot_visible(db, ctx, robot):
        return False, "ROBOT_OUT_OF_SCOPE"
    return True, None


def _attempt_kick_session(
    row: MediaReadSession,
    client: MediaControlClient,
    *,
    now: datetime,
    grace_seconds: float = HANDSHAKE_GRACE_SECONDS,
) -> str:
    """Kick a single session by exact UUID on MediaMTX v1.18.2.

    Q04 fixes:
    - Handshake race (M03): while `age < grace_seconds`, 404 ALWAYS keeps REVOKE_PENDING_HANDSHAKE_RACE
      regardless of kick_attempts (retry count NEVER substitutes for elapsed handshake grace window).
    - Per-instance HOLD: NEVER clears _INSTANCE_DEGRADED inside a single-session kick! Clearing HOLD
      happens ONLY in reconcile_media_sessions after verifying zero UNKNOWN sessions remain on that instance.
    - Exhausted retries on a still-listed session escalate to UNKNOWN + instance HOLD (never silently CLOSED).
    """
    row.last_checked_at = now
    row.kick_attempts = int(row.kick_attempts or 0) + 1
    try:
        kicked = client.kick_webrtc_session(row.session_id)
        if kicked:
            still_there = client.get_webrtc_session(row.session_id)
            if still_there is None:
                row.state = "CLOSED"
                row.revoked_at = row.revoked_at or now
                return "CLOSED_KICKED"
            if row.kick_attempts >= MAX_REVOKE_RETRIES:
                row.state = "UNKNOWN"
                row.reason = f"{row.reason or 'REVOKED'}|STILL_LISTED_AFTER_RETRIES"[:255]
                set_instance_degraded(row.media_instance_id, "STILL_LISTED_AFTER_RETRIES")
                return "UNKNOWN_HOLD"
            row.state = "REVOKE_PENDING"
            return "REVOKE_PENDING_STILL_LISTED"
        # kick returned 404: distinguish late-handshake race (M03) vs natural close (M05)
        age = (now - row.authorized_at).total_seconds()
        if age < grace_seconds:
            row.state = "REVOKE_PENDING"
            return "REVOKE_PENDING_HANDSHAKE_RACE"
        row.state = "CLOSED"
        row.revoked_at = row.revoked_at or now
        return "CLOSED_ABSENT_AFTER_GRACE"
    except MediaControlAPIError as exc:
        row.state = "UNKNOWN"
        row.reason = f"{row.reason or 'REVOKED'}|CONTROL_API_ERROR:{exc}"[:255]
        set_instance_degraded(row.media_instance_id, str(exc)[:200])
        return "UNKNOWN_HOLD"


def reconcile_media_sessions(
    db: Session,
    *,
    control_client: MediaControlClient | None = None,
    user_id: str | None = None,
    media_instance_id: str | None = None,
    kick_unattributed_readers: bool = False,
    now: datetime | None = None,
    grace_seconds: float = HANDSHAKE_GRACE_SECONDS,
) -> dict[str, Any]:
    """Reconcile DB MediaReadSessions against live MediaMTX v1.18.2 sessions.

    - Re-checks authorization for all open sessions (optionally filtered by user_id).
    - Kicks ONLY revoked/unauthorized sessions by exact UUID (never kicks unaffected users!).
    - Optionally detects & kicks unattributed live read sessions (state='read') not in DB.
    """
    now = now or datetime.now(UTC)
    instance_id = media_instance_id or default_media_instance_id()
    client = control_client if control_client is not None else default_control_client()

    query = select(MediaReadSession).where(
        MediaReadSession.media_instance_id == instance_id,
        MediaReadSession.state.in_(OPEN_SESSION_STATES),
    )
    if user_id:
        query = query.where(MediaReadSession.user_id == user_id)
    rows = db.scalars(query).all()

    summary: dict[str, Any] = {
        "instance_id": instance_id,
        "checked": len(rows),
        "kept_active": [],
        "kicked_closed": [],
        "revoke_pending": [],
        "unknown_hold": [],
        "unattributed_kicked": [],
        "control_api_degraded": False,
    }

    for row in rows:
        still_ok, deny_reason = session_still_authorized(db, row)
        if still_ok and row.state == "ACTIVE":
            row.last_checked_at = now
            summary["kept_active"].append(row.session_id)
            continue

        row.state = "REVOKE_PENDING"
        row.reason = deny_reason or row.reason or "REVOKED"
        row.revoked_at = row.revoked_at or now
        if client is None:
            # No live Control API configured in this process -> keep REVOKE_PENDING for worker
            summary["revoke_pending"].append(row.session_id)
            continue
        outcome = _attempt_kick_session(row, client, now=now, grace_seconds=grace_seconds)
        if outcome.startswith("CLOSED"):
            summary["kicked_closed"].append(row.session_id)
        elif outcome.startswith("REVOKE_PENDING"):
            summary["revoke_pending"].append(row.session_id)
        else:
            summary["unknown_hold"].append(row.session_id)
            summary["control_api_degraded"] = True

    if kick_unattributed_readers and client is not None:
        try:
            live = client.list_webrtc_sessions()
            known_active = set(
                db.scalars(
                    select(MediaReadSession.session_id).where(
                        MediaReadSession.media_instance_id == instance_id,
                        MediaReadSession.state == "ACTIVE",
                    )
                ).all()
            )
            for item in live:
                sid = str(item.get("id") or "")
                state = str(item.get("state") or "").lower()
                # Never kick publishers; only kick unattributed readers
                if state == "read" and sid and sid not in known_active:
                    if client.kick_webrtc_session(sid):
                        summary["unattributed_kicked"].append(sid)
        except MediaControlAPIError as exc:
            set_instance_degraded(instance_id, str(exc)[:200])
            summary["control_api_degraded"] = True

    db.flush()
    # Q04/Q10: Aggregate instance health ONLY across ALL sessions of this instance.
    # Clear _INSTANCE_DEGRADED only if Control API succeeded in this sweep AND zero UNKNOWN rows remain.
    remaining_unknown = db.scalar(
        select(MediaReadSession.id)
        .where(
            MediaReadSession.media_instance_id == instance_id,
            MediaReadSession.state == "UNKNOWN",
        )
        .limit(1)
    )
    if remaining_unknown is not None:
        summary["control_api_degraded"] = True
        if not _INSTANCE_DEGRADED.get(instance_id):
            set_instance_degraded(instance_id, "UNRESOLVED_UNKNOWN_SESSIONS")
    elif not summary["control_api_degraded"] and client is not None:
        set_instance_degraded(instance_id, None)
    return summary


async def media_reconciler_loop(stop_event) -> None:
    """Q10: Periodic durable media reconciler worker running in FastAPI lifespan.

    External Control API HTTP I/O runs outside any admin/user write lock. On startup, performs
    an immediate sweep including unattributed reader cleanup (restart recovery M07/M08).
    """
    import asyncio
    from app.db.session import SessionLocal

    interval_s = float(os.environ.get("MEDIA_RECONCILE_INTERVAL_SECONDS", "5.0") or "5.0")
    first_sweep = True
    while not stop_event.is_set():
        if default_control_client() is not None:
            def _run_once(sweep_unattributed: bool) -> None:
                try:
                    with SessionLocal.begin() as db:
                        reconcile_media_sessions(
                            db, kick_unattributed_readers=sweep_unattributed
                        )
                except Exception:
                    logger.exception("periodic media reconciliation failed")

            await asyncio.to_thread(_run_once, first_sweep)
            first_sweep = False
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=max(0.5, interval_s))
        except TimeoutError:
            continue

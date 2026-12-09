"""Firebot R002 RC1-FIX (FIX-B): Durable Media Revocation & HOLD regression tests (Q04, Q10).

Covers:
- Q04-1 (repro.py Case 9): 404 within 15s handshake grace window stays REVOKE_PENDING_HANDSHAKE_RACE
  even when kick_attempts >= MAX_REVOKE_RETRIES (attempt count never substitutes for elapsed grace).
- Q04-2 (repro.py Case 10): Successful kick of one session NEVER clears per-instance HOLD while
  another session on that instance remains UNKNOWN.
- Q10-1: Persistent DB HOLD survives API restart (in-memory _INSTANCE_DEGRADED cleared) and blocks
  new restricted admissions with 503 MEDIA_CONTROL_API_HOLD until reconciled.
- Q10-2: Control API /v3/webrtcsessions/list pagination across multiple pages.
- Q10-3: Once all UNKNOWN sessions are resolved by reconcile_media_sessions, HOLD clears cleanly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from app.core.errors import PlatformError
from app.core.security import hash_password
from app.db.models import MediaReadSession, Robot, Role, Site, User, UserSiteScope, user_roles
from app.db.session import SessionLocal
from app.modules.media.session_manager import (
    HttpMediaMTXClient,
    MediaControlAPIError,
    _INSTANCE_DEGRADED,
    _attempt_kick_session,
    instance_degraded_reason,
    reconcile_media_sessions,
    register_read_session,
    set_instance_degraded,
)
from sqlalchemy import select


class _FakeControl:
    def __init__(self, *, active_ids: set[str] | None = None, fail_ids: set[str] | None = None) -> None:
        self.active_ids: set[str] = set(active_ids or ())
        self.fail_ids: set[str] = set(fail_ids or ())
        self.kicked: list[str] = []

    def list_webrtc_sessions(self) -> list[dict[str, Any]]:
        return [{"id": sid, "state": "read"} for sid in self.active_ids]

    def get_webrtc_session(self, session_id: str) -> dict[str, Any] | None:
        if session_id in self.fail_ids:
            raise MediaControlAPIError("simulated control api error")
        return {"id": session_id, "state": "read"} if session_id in self.active_ids else None

    def kick_webrtc_session(self, session_id: str) -> bool:
        if session_id in self.fail_ids:
            raise MediaControlAPIError("simulated control api error")
        if session_id in self.active_ids:
            self.active_ids.remove(session_id)
            self.kicked.append(session_id)
            return True
        return False


def test_q04_handshake_race_retry_cap_and_aggregated_instance_hold() -> None:
    """Q04: Direct regression of both repro.py media counterexamples."""
    now = datetime.now(UTC)
    inst = f"mtx-fixb-{uuid4().hex[:8]}"
    _INSTANCE_DEGRADED.pop(inst, None)

    # Counterexample 9: authorized 2s ago (< 15s grace), kick_attempts already 11 -> MUST stay REVOKE_PENDING
    row = MediaReadSession(
        media_instance_id=inst,
        session_id=str(uuid4()),
        protocol="webrtc",
        user_id="u-race",
        authz_revision=0,
        robot_id="r-race",
        stream_id="s-race",
        camera="RGB",
        ticket_jti="jti-race",
        state="REVOKE_PENDING",
        authorized_at=now - timedelta(seconds=2),
        kick_attempts=11,
    )
    absent = _FakeControl()
    res = _attempt_kick_session(row, absent, now=now)
    assert res == "REVOKE_PENDING_HANDSHAKE_RACE"
    assert row.state == "REVOKE_PENDING"

    # Only after grace window elapses (16s > 15s) does 404 close as absent
    res_after = _attempt_kick_session(row, absent, now=now + timedelta(seconds=16))
    assert res_after == "CLOSED_ABSENT_AFTER_GRACE"
    assert row.state == "CLOSED"

    # Counterexample 10: instance is on HOLD due to another unresolved session;
    # kicking an unrelated session MUST NOT clear instance HOLD!
    set_instance_degraded(inst, "unresolved other session")
    sid_other = str(uuid4())
    row2 = MediaReadSession(
        media_instance_id=inst,
        session_id=sid_other,
        protocol="webrtc",
        user_id="u-other",
        authz_revision=0,
        robot_id="r-other",
        stream_id="s-other",
        camera="RGB",
        ticket_jti="jti-other",
        state="REVOKE_PENDING",
        authorized_at=now - timedelta(seconds=3),
        kick_attempts=0,
    )
    ctrl = _FakeControl(active_ids={sid_other})
    assert _attempt_kick_session(row2, ctrl, now=now) == "CLOSED_KICKED"
    assert instance_degraded_reason(inst) == "unresolved other session"
    _INSTANCE_DEGRADED.pop(inst, None)


def test_q10_persistent_db_hold_across_restart_and_recovery() -> None:
    """Q10: UNKNOWN session in DB keeps instance on HOLD even after memory wipe (API restart),
    blocking new admissions (503) until reconcile resolves all UNKNOWN sessions."""
    now = datetime.now(UTC)
    inst = f"mtx-persist-{uuid4().hex[:8]}"
    sid_bad = str(uuid4())
    sid_good = str(uuid4())

    with SessionLocal.begin() as db:
        site = Site(code=f"FIXB_S_{uuid4().hex[:6]}", name="FixB Site", active=True)
        db.add(site)
        db.flush()
        robot = Robot(
            vehicle_id=f"sim-fixb-{uuid4().hex[:6]}",
            name="FixB Bot",
            site_id=site.id,
            boot_id="boot-fixb",
            enabled=True,
        )
        db.add(robot)
        db.flush()
        user_revoked = User(
            username=f"fixb_rev_{uuid4().hex[:8]}",
            display_name="Revoked",
            password_hash=hash_password("StrongPass123!@#"),
            status="DISABLED",
            scope_mode="ASSIGNED",
            token_version=1,
        )
        user_ok = User(
            username=f"fixb_ok_{uuid4().hex[:8]}",
            display_name="OK",
            password_hash=hash_password("StrongPass123!@#"),
            status="ACTIVE",
            scope_mode="ASSIGNED",
            token_version=0,
        )
        db.add_all([user_revoked, user_ok])
        db.flush()
        role = db.scalar(select(Role).where(Role.code == "operator"))
        assert role is not None
        db.execute(user_roles.insert().values(user_id=user_ok.id, role_id=role.id))
        db.add(UserSiteScope(user_id=user_ok.id, site_id=site.id))
        db.flush()

        # Persist an ACTIVE session for user_revoked, then fail Control API on kick -> UNKNOWN
        db.add(
            MediaReadSession(
                media_instance_id=inst,
                session_id=sid_bad,
                protocol="webrtc",
                user_id=user_revoked.id,
                authz_revision=0,
                robot_id=robot.id,
                stream_id="cam-rgb",
                camera="RGB",
                ticket_jti="jti-bad",
                state="ACTIVE",
                authorized_at=now - timedelta(seconds=5),
            )
        )
        db.flush()
        outage_ctrl = _FakeControl(active_ids={sid_bad}, fail_ids={sid_bad})
        summary = reconcile_media_sessions(db, control_client=outage_ctrl, media_instance_id=inst, now=now)
        assert sid_bad in summary["unknown_hold"]
        assert summary["control_api_degraded"] is True

        # Simulate API process restart by clearing in-memory _INSTANCE_DEGRADED
        _INSTANCE_DEGRADED.pop(inst, None)
        assert instance_degraded_reason(inst, db=db) == "UNRESOLVED_UNKNOWN_SESSIONS"

        # New admission MUST be blocked with 503 MEDIA_CONTROL_API_HOLD even after memory wipe!
        with pytest.raises(PlatformError) as exc_info:
            register_read_session(
                db,
                media_instance_id=inst,
                session_id=sid_good,
                protocol="webrtc",
                user_id=user_ok.id,
                authz_revision=0,
                robot_id=robot.id,
                stream_id="cam-rgb",
                camera="RGB",
                ticket_jti="jti-good",
                now=now,
            )
        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "MEDIA_CONTROL_API_HOLD"

        # Now Control API recovers -> reconcile kicks sid_bad -> HOLD clears -> admission succeeds
        recovered_ctrl = _FakeControl(active_ids={sid_bad})
        rec_summary = reconcile_media_sessions(
            db, control_client=recovered_ctrl, media_instance_id=inst, kick_unattributed_readers=True, now=now
        )
        assert sid_bad in rec_summary["kicked_closed"]
        assert rec_summary["control_api_degraded"] is False
        assert instance_degraded_reason(inst, db=db) is None

        admitted = register_read_session(
            db,
            media_instance_id=inst,
            session_id=sid_good,
            protocol="webrtc",
            user_id=user_ok.id,
            authz_revision=0,
            robot_id=robot.id,
            stream_id="cam-rgb",
            camera="RGB",
            ticket_jti="jti-good",
            now=now,
        )
        assert admitted.state == "ACTIVE"


def test_q10_control_client_list_pagination(monkeypatch) -> None:
    """Q10: HttpMediaMTXClient.list_webrtc_sessions paginates across pageCount > 1."""
    client = HttpMediaMTXClient(base_url="http://127.0.0.1:9997")
    calls: list[str] = []

    def _fake_req(method: str, path: str) -> tuple[int, dict[str, Any]]:
        calls.append(path)
        if "page=0" in path:
            return 200, {"pageCount": 2, "items": [{"id": "s1", "state": "read"}]}
        return 200, {"pageCount": 2, "items": [{"id": "s2", "state": "read"}]}

    monkeypatch.setattr(client, "_request", _fake_req)
    items = client.list_webrtc_sessions()
    assert [i["id"] for i in items] == ["s1", "s2"]
    assert len(calls) == 2

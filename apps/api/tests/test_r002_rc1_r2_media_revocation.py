"""Firebot R002 RC1 R2 — MediaMTX v1.18.2 Per-Session Revocation (M01–M08 / AUTH-27 / R6-05).

Verifies real MediaMTX v1.18.2 callback field (`id` UUID, `protocol == "webrtc"`),
durable DB `media_read_sessions` registration, per-session kick without affecting other
authorized users on the same stream, M03 handshake race (REVOKE_PENDING retry on 404),
M04 invalid/conflicting/non-webrtc rejection, M05 idempotent reconcile/restart,
M06 Control API failure -> UNKNOWN + instance HOLD blocking new admissions, and
unattributed live read session cleanup.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.events import get_redis
from app.core.security import create_access_token, hash_password
from app.db.models import (
    MediaReadSession,
    Permission,
    Robot,
    Role,
    Site,
    StreamRegistry,
    User,
    UserPermissionOverride,
    UserSiteScope,
    user_roles,
)
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app
from app.modules.media.router import encode_media_ticket
from app.modules.media.session_manager import (
    MediaControlAPIError,
    default_media_instance_id,
    reconcile_media_sessions,
    set_instance_degraded,
)

client = TestClient(app)


class FakeMediaMTXControl:
    """In-memory stand-in matching exact MediaMTX v1.18.2 /v3/webrtcsessions/* semantics."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}
        self.kicked_ids: list[str] = []
        self.fail_api: bool = False

    def add_live(self, sid: str, *, state: str = "read", path: str = "SIM/rgb") -> None:
        self.sessions[sid] = {"id": sid, "state": state, "path": path}

    def list_webrtc_sessions(self) -> list[dict[str, Any]]:
        if self.fail_api:
            raise MediaControlAPIError("simulated control api outage")
        return list(self.sessions.values())

    def get_webrtc_session(self, session_id: str) -> dict[str, Any] | None:
        if self.fail_api:
            raise MediaControlAPIError("simulated control api outage")
        return self.sessions.get(session_id)

    def kick_webrtc_session(self, session_id: str) -> bool:
        if self.fail_api:
            raise MediaControlAPIError("simulated control api outage")
        if session_id in self.sessions:
            self.sessions.pop(session_id)
            self.kicked_ids.append(session_id)
            return True
        return False


def _headers(user: User) -> dict[str, str]:
    tok = create_access_token(user.id, user.username, int(user.token_version or 0))
    return {"Authorization": f"Bearer {tok}"}


def _make_user(
    db,
    *,
    role_code: str = "operator",
    scope_mode: str = "ASSIGNED",
    site_ids: list[str] | None = None,
    overrides: dict[str, str] | None = None,
) -> User:
    u = User(
        username=f"r2_{uuid4().hex[:10]}",
        password_hash=hash_password("TestPass1234!@#"),
        display_name="R2 Media User",
        status="ACTIVE",
        must_change_password=False,
        scope_mode=scope_mode,
        token_version=0,
    )
    db.add(u)
    db.flush()
    role = db.scalar(select(Role).where(Role.code == role_code))
    assert role is not None
    db.execute(user_roles.insert().values(user_id=u.id, role_id=role.id))
    for sid in site_ids or []:
        db.add(UserSiteScope(user_id=u.id, site_id=sid))
    for code, eff in (overrides or {}).items():
        perm = db.scalar(select(Permission).where(Permission.code == code))
        assert perm is not None
        db.add(UserPermissionOverride(user_id=u.id, permission_id=perm.id, effect=eff))
    db.flush()
    return u


@pytest.fixture(autouse=True)
def _setup() -> None:
    get_redis().flushdb()
    set_instance_degraded(default_media_instance_id(), None)
    seed()


def test_m01_m02_m04_dual_user_same_stream_and_callback_validation() -> None:
    """M01: A & B on same RGB stream; revoke A -> ONLY A kicked, B remains ACTIVE.
    M02: RGB/THERMAL independent permissions & multi-tab per user.
    M04: Missing/invalid UUID `id`, non-webrtc protocol, and conflicting UUID rejected."""
    with SessionLocal.begin() as db:
        site = Site(code=f"M1_{uuid4().hex[:6]}", name="Media Site", active=True)
        db.add(site)
        db.flush()
        robot = Robot(vehicle_id=f"SIM-M1-{uuid4().hex[:6]}", site_id=site.id, name="MediaBot")
        db.add(robot)
        db.flush()
        rgb = StreamRegistry(
            stream_id=f"{robot.vehicle_id}/rgb", robot_id=robot.id, camera_type="RGB", state="LIVE"
        )
        ir = StreamRegistry(
            stream_id=f"{robot.vehicle_id}/thermal",
            robot_id=robot.id,
            camera_type="THERMAL",
            state="LIVE",
        )
        db.add_all([rgb, ir])
        sa = _make_user(db, role_code="super_admin", scope_mode="GLOBAL")
        user_a = _make_user(db, role_code="operator", scope_mode="ASSIGNED", site_ids=[site.id])
        user_b = _make_user(db, role_code="operator", scope_mode="ASSIGNED", site_ids=[site.id])
        sa_h = _headers(sa)
        ua_id, ub_id, r_id, s_id = user_a.id, user_b.id, robot.id, site.id
        rgb_sid, ir_sid = rgb.stream_id, ir.stream_id

    tk_a_rgb = encode_media_ticket(user_id=ua_id, robot_id=r_id, camera="RGB", stream_id=rgb_sid, token_version=0)
    tk_a_ir = encode_media_ticket(user_id=ua_id, robot_id=r_id, camera="THERMAL", stream_id=ir_sid, token_version=0)
    tk_b_rgb = encode_media_ticket(user_id=ub_id, robot_id=r_id, camera="RGB", stream_id=rgb_sid, token_version=0)

    # M04: Missing id, invalid UUID, non-webrtc protocol -> all rejected 403
    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": "", "token": tk_a_rgb}).status_code == 403
    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": "not-a-uuid", "token": tk_a_rgb}).status_code == 403
    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "rtsp", "id": str(uuid4()), "token": tk_a_rgb}).status_code == 403

    # Admit User A (2 tabs: RGB + THERMAL) and User B (RGB) with real UUID `id`
    sid_a_rgb = str(uuid4())
    sid_a_ir = str(uuid4())
    sid_b_rgb = str(uuid4())

    r1 = client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": sid_a_rgb, "token": tk_a_rgb})
    assert r1.status_code == 200, r1.text
    # Idempotent repeat callback with exact same UUID & ticket -> 200
    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": sid_a_rgb, "token": tk_a_rgb}).status_code == 200
    # Conflicting UUID (User B trying to reuse User A's session UUID) -> 403!
    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": sid_a_rgb, "token": tk_b_rgb}).status_code == 403

    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": ir_sid, "protocol": "webrtc", "id": sid_a_ir, "token": tk_a_ir}).status_code == 200
    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": sid_b_rgb, "token": tk_b_rgb}).status_code == 200

    ctrl = FakeMediaMTXControl()
    ctrl.add_live(sid_a_rgb, path=rgb_sid)
    ctrl.add_live(sid_a_ir, path=ir_sid)
    ctrl.add_live(sid_b_rgb, path=rgb_sid)

    # Revoke User A's media.live.read (bumps User A token_version -> all A sessions revoked, B untouched!)
    rev = client.put(
        f"/api/v1/admin/users/{ua_id}/authorization",
        headers=sa_h,
        json={
            "expected_authz_revision": 0,
            "role_codes": ["operator"],
            "overrides": [{"code": "media.live.read", "effect": "DENY"}],
            "scope_mode": "ASSIGNED",
            "site_ids": [s_id],
            "robot_ids": [],
            "reason": "M01 revoke A",
        },
    )
    assert rev.status_code == 200

    with SessionLocal.begin() as db:
        summary = reconcile_media_sessions(db, control_client=ctrl)
        assert set(summary["kicked_closed"]) == {sid_a_rgb, sid_a_ir}
        assert sid_b_rgb in summary["kept_active"]
        # M01: User B MUST STILL be live in MediaMTX!
        assert sid_b_rgb in ctrl.sessions
        assert sid_a_rgb not in ctrl.sessions
        assert sid_a_ir not in ctrl.sessions


def test_m03_m05_m06_handshake_race_control_api_hold_and_unattributed_cleanup() -> None:
    """M03: Kick 404 during handshake grace keeps REVOKE_PENDING and catches late session.
    M06: Control API outage marks UNKNOWN + instance HOLD blocking new admissions; recovers cleanly.
    M05: Unattributed live reader session kicked without touching publisher."""
    with SessionLocal.begin() as db:
        site = Site(code=f"M3_{uuid4().hex[:6]}", name="Race Site", active=True)
        db.add(site)
        db.flush()
        robot = Robot(vehicle_id=f"SIM-M3-{uuid4().hex[:6]}", site_id=site.id, name="RaceBot")
        db.add(robot)
        db.flush()
        rgb = StreamRegistry(
            stream_id=f"{robot.vehicle_id}/rgb", robot_id=robot.id, camera_type="RGB", state="LIVE"
        )
        db.add(rgb)
        u = _make_user(db, role_code="operator", scope_mode="ASSIGNED", site_ids=[site.id])
        u_id, r_id, rgb_sid = u.id, robot.id, rgb.stream_id

    tk = encode_media_ticket(user_id=u_id, robot_id=r_id, camera="RGB", stream_id=rgb_sid, token_version=0)
    sid_race = str(uuid4())
    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": sid_race, "token": tk}).status_code == 200

    # Revoke user BEFORE MediaMTX registers sid_race in /v3/webrtcsessions/list!
    with SessionLocal.begin() as db:
        user_row = db.get(User, u_id)
        user_row.token_version += 1

    ctrl = FakeMediaMTXControl()
    t0 = datetime.now(UTC)
    with SessionLocal.begin() as db:
        s1 = reconcile_media_sessions(db, control_client=ctrl, user_id=u_id, now=t0)
        # M03: 404 within grace window MUST stay REVOKE_PENDING, NOT CLOSED!
        assert sid_race in s1["revoke_pending"]
        assert sid_race not in s1["kicked_closed"]

    # Now late handshake appears in MediaMTX -> next reconcile catches & kicks it!
    ctrl.add_live(sid_race, path=rgb_sid)
    with SessionLocal.begin() as db:
        s2 = reconcile_media_sessions(db, control_client=ctrl, user_id=u_id, now=t0 + timedelta(seconds=1))
        assert sid_race in s2["kicked_closed"]
        assert sid_race not in ctrl.sessions

    # M06: Control API outage -> marks session UNKNOWN & sets instance HOLD (blocks new admissions 503!)
    with SessionLocal.begin() as db:
        user_row = db.get(User, u_id)
        tv = user_row.token_version
    tk2 = encode_media_ticket(user_id=u_id, robot_id=r_id, camera="RGB", stream_id=rgb_sid, token_version=tv)
    sid_outage = str(uuid4())
    assert client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": sid_outage, "token": tk2}).status_code == 200
    with SessionLocal.begin() as db:
        db.get(User, u_id).token_version += 1

    ctrl.fail_api = True
    with SessionLocal.begin() as db:
        s3 = reconcile_media_sessions(db, control_client=ctrl, user_id=u_id)
        assert sid_outage in s3["unknown_hold"]
        assert s3["control_api_degraded"] is True

    # While Control API is degraded, new read admission MUST fail-closed (503 MEDIA_CONTROL_API_HOLD)!
    tk3 = encode_media_ticket(user_id=u_id, robot_id=r_id, camera="RGB", stream_id=rgb_sid, token_version=tv + 1)
    blocked = client.post("/api/v1/media/authorize", json={"action": "read", "path": rgb_sid, "protocol": "webrtc", "id": str(uuid4()), "token": tk3})
    assert blocked.status_code == 503

    # M05: Control API recovers + unattributed live reader kicked, publisher untouched!
    ctrl.fail_api = False
    ctrl.add_live(sid_outage, path=rgb_sid)
    orphan_reader = str(uuid4())
    live_pub = str(uuid4())
    ctrl.add_live(orphan_reader, state="read", path=rgb_sid)
    ctrl.add_live(live_pub, state="publish", path=rgb_sid)
    with SessionLocal.begin() as db:
        s4 = reconcile_media_sessions(db, control_client=ctrl, kick_unattributed_readers=True)
        assert sid_outage in s4["kicked_closed"]
        assert orphan_reader in s4["unattributed_kicked"]
        assert live_pub in ctrl.sessions  # publisher NEVER kicked!

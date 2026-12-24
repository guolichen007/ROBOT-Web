from __future__ import annotations

import asyncio
import hmac
import json
import logging
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import or_, select

from app.core.config import get_settings
from app.core.dependencies import (
    AuthContext,
    DbSession,
    build_auth_context,
    require_permission,
)
from app.core.errors import PlatformError
from app.core.scope import robot_visible, scoped_robot_ids
from app.core.serialization import serialize_model
from app.db.models import Robot, StreamRegistry, User
from app.modules.commands.service import create_durable_command
from app.modules.media.session_manager import (
    default_media_instance_id,
    register_read_session,
)

router = APIRouter(prefix="/api/v1/media", tags=["media"])
logger = logging.getLogger("media-auth")

# 合成测试流登记标记（StreamRegistry.source_ref）。只有显式登记为该值、且所属机器人是显式
# 配置的合成资产的流，才允许用按流派生的合成 token 发布；真实车辆流一律要求车辆绑定身份。
SYNTHETIC_TEST_SOURCE = "SYNTHETIC_TEST"


class TicketRequest(BaseModel):
    stream_id: str


class StreamDemandRequest(BaseModel):
    enabled: bool
    ttl_s: int = 300
    keepalive: bool = False
    view: str | None = None


ON_DEMAND_CAMERA_TYPES = frozenset({"depth_lidar", "depth_lidar_rear", "roof_thermal"})


class MediaAuthRequest(BaseModel):
    user: str = ""
    password: str = ""
    token: str = ""
    ip: str = ""
    action: str
    path: str = ""
    protocol: str = ""
    id: str = ""
    query: str = ""
    userAgent: str = ""


def vehicle_srt_publish_token(vehicle_id: str) -> str:
    """per-vehicle SRT 发布 token：HMAC-SHA256(master, "vehicle-srt:"+vehicle_id)。

    确定性派生（不存库、不读运行时目录）；车辆 token 泄露无法推出他车 token；
    校验使用 hmac.compare_digest。
    """
    import hashlib
    import hmac as hmac_mod

    master = get_settings().effective_media_publish_token
    return hmac_mod.new(
        master.encode("utf-8"),
        f"vehicle-srt:{vehicle_id}".encode(),
        hashlib.sha256,
    ).hexdigest()


def synthetic_media_publish_token(stream_id: str) -> str:
    """合成测试流发布 token：HMAC-SHA256(master, "synthetic-media:"+stream_id)。

    G3：全局媒体主密钥本身永不作为发布凭据——它不离开 API/密钥存储，也就不会出现在
    发布进程（ffmpeg）参数中；合成源只拿到按流派生、只对该合成流有效的 token。
    """
    import hashlib
    import hmac as hmac_mod

    master = get_settings().effective_media_publish_token
    return hmac_mod.new(
        master.encode("utf-8"), f"synthetic-media:{stream_id}".encode(), hashlib.sha256
    ).hexdigest()


def encode_media_ticket(
    *, user_id: str, robot_id: str, camera: str, stream_id: str, token_version: int = 0
) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "type": "media",
            "sub": user_id,
            "robot_id": robot_id,
            "camera": camera,
            "stream_id": stream_id,
            "tv": int(token_version),
            "iat": now,
            "exp": now + timedelta(seconds=settings.media_ticket_seconds),
            "jti": str(uuid4()),
        },
        settings.effective_jwt_secret,
        algorithm="HS256",
    )


def decode_media_ticket(token: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            get_settings().effective_jwt_secret,
            algorithms=["HS256"],
            options={"require": ["exp", "iat", "sub", "robot_id", "camera", "stream_id"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise PlatformError("AUTH_REQUIRED", "媒体票据已过期", status_code=401) from exc
    except jwt.InvalidTokenError as exc:
        raise PlatformError("AUTH_REQUIRED", "媒体票据无效", status_code=401) from exc
    if payload.get("type") != "media":
        raise PlatformError("AUTH_REQUIRED", "媒体票据类型无效", status_code=401)
    return payload


def _camera_permission(camera_type: str | None) -> str:
    cam = (camera_type or "").upper()
    if "THERMAL" in cam or "IR" in cam:
        return "media.thermal.read"
    return "media.live.read"


def _has_camera_permission(permissions: set[str], camera_type: str | None) -> bool:
    return _camera_permission(camera_type) in permissions


@router.get("/streams")
def streams(
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
    robot_id: str | None = None,
) -> list[dict]:
    query = select(StreamRegistry).order_by(StreamRegistry.camera_type)
    visible = scoped_robot_ids(db, auth)
    if visible is not None:
        query = query.where(StreamRegistry.robot_id.in_(visible or {""}))
    if robot_id:
        robot = db.scalar(
            select(Robot).where(or_(Robot.id == robot_id, Robot.vehicle_id == robot_id))
        )
        if not robot or not robot_visible(db, auth, robot):
            raise PlatformError("RESOURCE_NOT_FOUND", "机器人不存在", status_code=404)
        query = query.where(StreamRegistry.robot_id == robot.id)
    return [
        serialize_model(x)
        for x in db.scalars(query).all()
        if _has_camera_permission(auth.permissions, x.camera_type)
    ]


@router.post("/tickets")
def media_ticket(
    payload: TicketRequest,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    stream = db.scalar(select(StreamRegistry).where(StreamRegistry.stream_id == payload.stream_id))
    owner = db.get(Robot, stream.robot_id) if stream else None
    if not stream or not owner or not robot_visible(db, auth, owner):
        raise PlatformError("RESOURCE_NOT_FOUND", "媒体流不存在", status_code=404)
    needed = _camera_permission(stream.camera_type)
    if needed not in auth.permissions:
        raise PlatformError(
            "PERMISSION_DENIED",
            f"查看该类型视频需要 {needed} 权限",
            status_code=403,
            details={"permission": needed, "camera": stream.camera_type},
        )
    token = encode_media_ticket(
        user_id=auth.user.id,
        robot_id=stream.robot_id,
        camera=stream.camera_type,
        stream_id=stream.stream_id,
        token_version=int(auth.user.token_version or 0),
    )
    return {
        "ticket": token,
        "expires_in": get_settings().media_ticket_seconds,
        "stream_id": stream.stream_id,
        "robot_id": stream.robot_id,
        "camera": stream.camera_type,
        "playback_url": f"/media/{stream.stream_id}/whep",
        "authorization_scheme": "Bearer",
    }


@router.post("/streams/{stream_id}/demand")
def stream_demand(
    stream_id: str,
    payload: StreamDemandRequest,
    db: DbSession,
    auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    """按需视频流控制（depth_lidar / roof_thermal）：手动开启、90s 保活续期、手动关闭及 300s 无观看自动停流。"""
    stream = db.scalar(select(StreamRegistry).where(StreamRegistry.stream_id == stream_id))
    owner = db.get(Robot, stream.robot_id) if stream else None
    if not stream or not owner or not robot_visible(db, auth, owner):
        raise PlatformError("RESOURCE_NOT_FOUND", "媒体流不存在", status_code=404)
    needed = _camera_permission(stream.camera_type)
    if needed not in auth.permissions:
        raise PlatformError(
            "PERMISSION_DENIED",
            f"查看该类型视频需要 {needed} 权限",
            status_code=403,
            details={"permission": needed, "camera": stream.camera_type},
        )
    if stream.camera_type not in ON_DEMAND_CAMERA_TYPES:
        return {
            "stream_id": stream.stream_id,
            "camera": stream.camera_type,
            "enabled": payload.enabled,
            "on_demand": False,
            "queued": False,
            "ttl_s": 0,
        }
    ttl_s = max(30, min(600, int(payload.ttl_s or 300))) if payload.enabled else 0
    view_norm = payload.view.strip().lower() if isinstance(payload.view, str) else None
    if view_norm not in {"front", "rear"}:
        view_norm = "rear" if stream.camera_type == "depth_lidar_rear" else None
    cmd_params: dict = {
        "camera": stream.camera_type,
        "enabled": bool(payload.enabled),
        "ttl_s": ttl_s if payload.enabled else 300,
        "keepalive": bool(payload.keepalive),
    }
    if view_norm and stream.camera_type == "depth_lidar":
        cmd_params["view"] = view_norm
    try:
        cmd = create_durable_command(
            db,
            robot=owner,
            operator_id=auth.user.id,
            cmd="media_stream_control",
            params=cmd_params,
            ttl_ms=15_000,
            priority=40,
        )
        db.commit()
    except PlatformError as exc:
        db.rollback()
        if exc.code in {
            "ROBOT_OFFLINE",
            "ROBOT_STALE",
            "ROBOT_DISABLED",
            "ROBOT_BOOT_SESSION_UNKNOWN",
            "ROBOT_CAPABILITY_UNSUPPORTED",
            "CLOUD_LINK_DISABLED",
            "CONTROL_CONTRACT_NOT_VERIFIED",
            "INTEGRATION_PROFILE_MISSING",
            "CAPABILITY_DECLARATION_MISSING",
        }:
            return {
                "stream_id": stream.stream_id,
                "camera": stream.camera_type,
                "enabled": payload.enabled,
                "on_demand": True,
                "queued": False,
                "reason": exc.code,
                "ttl_s": ttl_s,
            }
        raise
    return {
        "stream_id": stream.stream_id,
        "camera": stream.camera_type,
        "enabled": payload.enabled,
        "on_demand": True,
        "queued": True,
        "ttl_s": ttl_s,
        "command_id": cmd.command_id,
    }


def _call_asr_service(url: str, wav_bytes: bytes, timeout_s: float) -> dict:
    req = urllib.request.Request(
        url,
        data=wav_bytes,
        headers={"Content-Type": "audio/wav"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


@router.post("/voice/transcribe")
async def transcribe_voice(
    request: Request,
    _auth: AuthContext = Depends(require_permission("robot.read")),
) -> dict:
    wav_bytes = await request.body()
    if len(wav_bytes) < 44:
        raise PlatformError("INVALID_AUDIO", "音频内容过短，请按住麦克风说话后再松开", status_code=400)
    if len(wav_bytes) > 2_500_000:
        raise PlatformError("AUDIO_TOO_LARGE", "单次语音录制过长，请控制在 30 秒以内", status_code=413)
    if wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise PlatformError("INVALID_AUDIO", "仅支持 16kHz WAV 音频格式", status_code=400)

    settings = get_settings()
    asr_base = (settings.asr_service_url or "").strip().rstrip("/")
    if not asr_base:
        raise PlatformError("ASR_UNAVAILABLE", "云端语音识别服务未配置", status_code=503)

    try:
        result = await asyncio.to_thread(
            _call_asr_service,
            f"{asr_base}/transcribe",
            wav_bytes,
            float(settings.asr_timeout_seconds),
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.warning("Cloud ASR request failed: %s", exc)
        raise PlatformError(
            "ASR_UNAVAILABLE",
            "云端语音识别服务暂不可用，可直接输入文字播报",
            status_code=503,
        ) from exc

    text = str(result.get("text") or "").strip()
    latency_ms = int(result.get("latency_ms") or 0)
    return {
        "text": text,
        "engine": "cloud_asr",
        "latency_ms": latency_ms,
    }


@router.post("/authorize", include_in_schema=False)
def authorize_media(payload: MediaAuthRequest, db: DbSession) -> dict:
    if payload.action == "publish":
        return authorize_publish(payload, db)
    if payload.action not in {"read", "playback"}:
        raise PlatformError("PERMISSION_DENIED", "媒体动作未授权", status_code=403)
    # Browser playback tickets are accepted only through the Authorization
    # header propagated by MediaMTX. URL query tokens leak through history,
    # reverse-proxy access logs and referrers and are intentionally unsupported.
    claims = decode_media_ticket(payload.token)
    user = db.get(User, claims["sub"])
    if not user or user.status != "ACTIVE" or user.must_change_password:
        raise PlatformError("PERMISSION_DENIED", "媒体票据所属用户已无查看权限", status_code=403)
    user_ctx = build_auth_context(db, user)
    if (
        "robot.read" not in user_ctx.permissions
        or int(claims.get("tv", 0)) != int(user.token_version or 0)
    ):
        raise PlatformError("PERMISSION_DENIED", "媒体票据所属用户已无查看权限", status_code=403)
    if claims["stream_id"] != payload.path:
        raise PlatformError("PERMISSION_DENIED", "媒体票据与流路径不匹配", status_code=403)
    stream = db.scalar(select(StreamRegistry).where(StreamRegistry.stream_id == payload.path))
    if (
        not stream
        or stream.robot_id != claims["robot_id"]
        or stream.camera_type != claims["camera"]
    ):
        raise PlatformError("PERMISSION_DENIED", "媒体票据绑定对象不匹配", status_code=403)
    owner = db.get(Robot, stream.robot_id)
    if not owner or not robot_visible(db, user_ctx, owner):
        raise PlatformError("PERMISSION_DENIED", "媒体流不在账号站点范围内", status_code=403)
    if not _has_camera_permission(user_ctx.permissions, stream.camera_type):
        raise PlatformError("PERMISSION_DENIED", "账号无权查看该类型视频", status_code=403)
    # R002 R2 (MediaMTX v1.18.2): Persist MediaReadSession bound to real callback UUID `id`
    # and protocol=='webrtc' BEFORE returning 2xx. Never stores raw JWT token.
    session_row = register_read_session(
        db,
        media_instance_id=default_media_instance_id(),
        session_id=payload.id,
        protocol=payload.protocol,
        user_id=user.id,
        authz_revision=int(user.token_version or 0),
        robot_id=stream.robot_id,
        stream_id=stream.stream_id,
        camera=stream.camera_type,
        ticket_jti=str(claims.get("jti") or ""),
    )
    db.commit()
    return {
        "authorized": True,
        "action": payload.action,
        "stream_id": stream.stream_id,
        "session_id": session_row.session_id,
    }


def _deny_publish(stream_id: str, reason: str, status_code: int = 401) -> PlatformError:
    # 只记录流路径与原因；绝不记录 user/password/token/query（可能含 SRT token、passphrase）
    logger.warning("media publish denied", extra={"stream_id": stream_id[:96], "reason": reason})
    message = "媒体发布凭据无效" if status_code == 401 else "媒体发布未授权"
    code = "AUTH_REQUIRED" if status_code == 401 else "PERMISSION_DENIED"
    return PlatformError(code, message, status_code=status_code)


def authorize_publish(payload: MediaAuthRequest, db) -> dict:
    """发布鉴权（G3 收紧）：

    - 流必须已登记；
    - 合成测试流（source_ref=SYNTHETIC_TEST 且所属机器人在 SYNTHETIC_MEDIA_VEHICLE_IDS 中、
      非真实车辆）：只接受按流派生的合成 token（token 字段，或 user 为空时的 password）；
      原始全局主密钥与任何车辆凭证均拒绝；
    - 真实车辆流：只接受车辆绑定身份——user == 流所属 vehicle_id 且 password == 该车 HMAC
      派生口令（SRT streamid / RTSP basic 均映射到 user/password）；全局 token 一律拒绝。
    """
    stream = db.scalar(select(StreamRegistry).where(StreamRegistry.stream_id == payload.path))
    if not stream:
        raise _deny_publish(payload.path, "unregistered_path", 403)
    robot = db.get(Robot, stream.robot_id)
    synthetic_asset = bool(robot) and get_settings().is_synthetic_media_vehicle(robot.vehicle_id)
    if stream.source_ref == SYNTHETIC_TEST_SOURCE and not synthetic_asset:
        # 误标：流标为合成但所属机器人不是合成命名空间内的白名单资产 → 按真实流处理
        # （合成 token 一律拒绝；只认该车自己的车辆身份），并留审计。
        logger.warning(
            "media synthetic label ignored for non-synthetic asset",
            extra={"stream_id": stream.stream_id[:96]},
        )
    if stream.source_ref == SYNTHETIC_TEST_SOURCE and synthetic_asset:
        # 合成发布双重条件：流登记为合成 + 所属机器人为合成命名空间内的显式白名单资产
        if payload.user:
            raise _deny_publish(stream.stream_id, "vehicle_identity_on_synthetic_stream", 403)
        presented = payload.token or payload.password
        expected = synthetic_media_publish_token(stream.stream_id)
        if not presented or not hmac.compare_digest(presented.encode(), expected.encode()):
            raise _deny_publish(stream.stream_id, "invalid_synthetic_token")
        return {"authorized": True, "action": payload.action, "stream_id": stream.stream_id}
    if not robot or not payload.user or payload.user != robot.vehicle_id:
        raise _deny_publish(stream.stream_id, "vehicle_identity_required")
    if not payload.password or not hmac.compare_digest(
        payload.password.encode(), vehicle_srt_publish_token(robot.vehicle_id).encode()
    ):
        raise _deny_publish(stream.stream_id, "invalid_vehicle_credential")
    return {"authorized": True, "action": payload.action, "stream_id": stream.stream_id}

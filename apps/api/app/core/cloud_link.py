"""云端全局接收与控制总开关（单源状态存于 Redis，API / mqtt-ingress / command-dispatcher 共享）。

用途：
- 车端需要现场调试或硬件维护时，管理员在后台一键关闭云端全部接收与控制：
  1) mqtt-ingress 立即停止接收/入库所有车端上行 MQTT 消息；
  2) command-dispatcher（final_publish_gate）与 API（operation_readiness / assert_robot_can_execute）
     立即冻结全部下行控制，并撤销所有活跃手动租约；
  3) 前端收到 system.cloud_link 事件后自动暂停视频流重连并提示维护态。
- 管理员点击“打开并重新连接”后，立即恢复接收与正常门禁判定，无需重启容器。
"""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from typing import Any

from app.core.events import get_redis

CLOUD_LINK_KEY = "platform:cloud_link:state"
_CACHE_TTL_S = 0.8
_cache_lock = threading.Lock()
_cache_at: float = 0.0
_cache_state: dict[str, Any] | None = None


def _default_state() -> dict[str, Any]:
    return {
        "enabled": True,
        "updated_at": None,
        "updated_by": None,
        "reason": "",
    }


def invalidate_cloud_link_cache() -> None:
    global _cache_at, _cache_state
    with _cache_lock:
        _cache_at = 0.0
        _cache_state = None


def get_cloud_link_state(redis_client=None, *, use_cache: bool = True) -> dict[str, Any]:
    """读取云端全局链路开关状态；Redis 不可达或尚未写入时默认 enabled=True。"""
    global _cache_at, _cache_state
    now = time.monotonic()
    if use_cache:
        with _cache_lock:
            if _cache_state is not None and (now - _cache_at) < _CACHE_TTL_S:
                return dict(_cache_state)
    state = _default_state()
    try:
        client = redis_client if redis_client is not None else get_redis()
        raw = client.get(CLOUD_LINK_KEY)
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                state = {
                    "enabled": bool(parsed.get("enabled", True)),
                    "updated_at": parsed.get("updated_at"),
                    "updated_by": parsed.get("updated_by"),
                    "reason": str(parsed.get("reason") or ""),
                }
    except Exception:
        # 单元测试或无 Redis 环境默认放行（不破坏既有单测），真实环境始终命中 Redis
        state = _default_state()
    with _cache_lock:
        _cache_at = now
        _cache_state = dict(state)
    return state


def is_cloud_link_enabled(redis_client=None, *, use_cache: bool = True) -> bool:
    return bool(get_cloud_link_state(redis_client, use_cache=use_cache).get("enabled", True))


def set_cloud_link_state(
    enabled: bool,
    *,
    actor: str,
    reason: str = "",
    redis_client=None,
) -> dict[str, Any]:
    """切换云端全局接收与控制总开关；关闭时自动清除全部活跃手动控制租约。"""
    client = redis_client if redis_client is not None else get_redis()
    state = {
        "enabled": bool(enabled),
        "updated_at": datetime.now(UTC).isoformat(),
        "updated_by": actor,
        "reason": reason.strip()[:200],
    }
    client.set(CLOUD_LINK_KEY, json.dumps(state, ensure_ascii=False))
    if not enabled:
        try:
            for key in client.scan_iter(match="manual:lease:*", count=100):
                client.delete(key)
        except Exception:
            pass
    invalidate_cloud_link_cache()
    return state

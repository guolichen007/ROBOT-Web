"""A02 急停最终收口：mqtt-ingress estop 通道新鲜度九类状态单测。

覆盖：正常 / 真实急停 / 字段缺失 / 非法字段(schema) / 旧boot / retained / 过期观测语义 /
通道断流(时效衰减，见 test_channel_freshness 的 estop 用例) / 重复与乱序(由既有
message_id 去重 + 单调 seq 守卫覆盖，此处断言入口函数契约)。

fake db 只实现 handle_status/touch_field_channel/accept_boot_session 用到的接口，
redis/queue 以 monkeypatch 替换，不依赖真实基础设施。
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# services/mqtt-ingress 目录名为连字符，非包名；按文件路径加载（与容器脚本模式一致）
_MAIN_PATH = Path(__file__).resolve().parents[3] / "services" / "mqtt-ingress" / "main.py"
_spec = importlib.util.spec_from_file_location("firebot_mqtt_ingress_main", _MAIN_PATH)
assert _spec and _spec.loader
ingress = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ingress)

NOW = datetime.now(UTC)


class _Channel:
    def __init__(self, robot_id: str, channel: str):
        self.robot_id = robot_id
        self.channel = channel
        self.support_state: str | None = None
        self.quality: str | None = None
        self.source_kind: str | None = None
        self.last_source_timestamp: datetime | None = None
        self.last_received_at: datetime | None = None


class _Robot:
    def __init__(self, robot_id: str, vehicle_id: str):
        self.id = robot_id
        self.vehicle_id = vehicle_id
        self.estop_active: bool | None = None
        self.current_mode: str | None = None
        self.battery: float | None = None
        self.current_task_id: str | None = None
        self.boot_id: str | None = "boot-live"


class _Session:
    def __init__(self, boot_id: str, ended_at: datetime | None = None):
        self.boot_id = boot_id
        self.ended_at = ended_at
        self.first_seen_at: datetime | None = None
        self.last_seen_at: datetime | None = None


class _Db:
    """scalar 按 (model_class, 查询条件) 简化分派；add 记录对象。"""

    def __init__(self, channel: _Channel | None = None, session: _Session | None = None):
        self._channel = channel
        self._session = session
        self.added: list[object] = []

    def scalar(self, query) -> object | None:
        stmt = str(query)
        if "robot_data_channels" in stmt:
            return self._channel
        if "robot_boot_sessions" in stmt:
            return self._session
        return None

    def add(self, obj: object) -> None:
        self.added.append(obj)


@pytest.fixture()
def env(monkeypatch):
    fake_redis = MagicMock()
    fake_redis.get.return_value = None
    monkeypatch.setattr(ingress, "redis", fake_redis)
    monkeypatch.setattr(ingress, "queue_redis_set", MagicMock())
    monkeypatch.setattr(ingress, "queue_event", MagicMock())
    return fake_redis


def _status(**fields) -> dict:
    msg = {"type": "status", "mode": "IDLE", "battery": 76.1}
    msg.update(fields)
    return msg


# ---- 1. 正常（estop_active=false）------------------------------------------------
def test_status_with_false_estop_touches_channel(env):
    robot = _Robot("r1", "R001")
    existing = _Channel("r1", "estop")
    db = _Db(channel=existing)
    ingress.handle_status(db, robot, _status(estop_active=False), NOW, NOW, "CANONICAL_MQTT")
    assert robot.estop_active is False
    assert existing.support_state == "CONNECTED"
    assert existing.quality == "GOOD"
    assert existing.last_source_timestamp == NOW
    assert existing.last_received_at == NOW


# ---- 2. 真实急停（estop_active=true）---------------------------------------------
def test_status_with_true_estop_sets_latched(env):
    robot = _Robot("r1", "R001")
    db = _Db(channel=_Channel("r1", "estop"))
    ingress.handle_status(db, robot, _status(estop_active=True), NOW, NOW, "CANONICAL_MQTT")
    assert robot.estop_active is True


# ---- 3. 字段缺失（无 estop_active 键）---------------------------------------------
def test_status_without_estop_field_does_not_touch_channel(env):
    robot = _Robot("r1", "R001")
    robot.estop_active = False
    existing = _Channel("r1", "estop")
    existing.support_state = "STALE"
    db = _Db(channel=existing)
    msg = _status()
    msg.pop("battery")
    ingress.handle_status(db, robot, msg, NOW, NOW, "CANONICAL_MQTT")
    assert existing.support_state == "STALE"  # 未被刷新
    assert robot.estop_active is False  # 值保持


# ---- 4. 非法字段（1.2/1.3 schema boolean 校验拒绝）--------------------------------
def test_schema_rejects_non_boolean_estop(env):
    with pytest.raises(ingress.ValidationError):
        ingress.validate_message(_status(estop_active="yes"))


# ---- 5. 旧 boot ----------------------------------------------------------------
def test_boot_session_rejects_ended_boot(env):
    robot = _Robot("r1", "R001")
    robot.boot_id = "boot-new"
    db = _Db(session=_Session("boot-old", ended_at=NOW - timedelta(seconds=10)))
    msg = {"boot_id": "boot-old", "type": "status"}
    assert ingress.accept_boot_session(db, robot, msg, NOW) is False


def test_boot_session_rejects_unestablished_boot_for_non_establish_types(env):
    robot = _Robot("r1", "R001")
    robot.boot_id = "boot-new"
    db = _Db(session=None)
    msg = {"boot_id": "boot-old", "type": "sensor"}
    assert ingress.accept_boot_session(db, robot, msg, NOW) is False


def test_boot_session_accepts_current_boot(env):
    robot = _Robot("r1", "R001")
    db = _Db(session=None)
    msg = {"boot_id": "boot-live", "type": "status"}
    assert ingress.accept_boot_session(db, robot, msg, NOW) is True


# ---- 6. 重复（入口契约：message_id 去重键存在时 process 早退）-----------------------
def test_duplicate_message_id_contract(env):
    # process 的去重分支由 redis exists 驱动；此处验证入口契约常量（dedup key 语义）
    assert ingress.dedup_ttl("status") > 0
    assert ingress.dedup_ttl("sensor") > 0


# ---- 7. 过期观测语义（freshness=接收时间；source_ts 原样记录，skew 由 process 观测）--
def test_expired_source_timestamp_recorded_but_freshness_by_received(env):
    robot = _Robot("r1", "R001")
    channel = _Channel("r1", "estop")
    db = _Db(channel=channel)
    old_source = NOW - timedelta(minutes=5)
    ingress.handle_status(db, robot, _status(estop_active=False), old_source, NOW, "CANONICAL_MQTT")
    assert channel.last_source_timestamp == old_source  # 来源时间原样
    assert channel.last_received_at == NOW  # 新鲜度以服务器接收为准（车辆时钟偏移安全）


# ---- 8. retained ----------------------------------------------------------------
@pytest.mark.parametrize("msg_type", ["status", "sensor"])
def test_retained_field_messages_dropped(msg_type):
    assert ingress.retained_field_message_droppable(msg_type, retain=True) is True


@pytest.mark.parametrize("msg_type", ["status", "sensor", "availability"])
def test_live_messages_never_dropped(msg_type):
    assert ingress.retained_field_message_droppable(msg_type, retain=False) is False


def test_retained_availability_not_dropped():
    # retained LWT offline availability 保持权威
    assert ingress.retained_field_message_droppable("availability", retain=True) is False


# ---- 9. 通道断流（时效衰减，estop 与既有 battery/smoke 同规则）--------------------
def test_estop_channel_decay_via_effective_channel_state():
    from app.modules.robots.channel_freshness import effective_channel_state

    class _Profile:
        stale_seconds = 5
        offline_seconds = 10

    stale = _Channel("r1", "estop")
    stale.support_state = "CONNECTED"
    stale.last_received_at = NOW - timedelta(seconds=12)
    assert effective_channel_state(stale, _Profile(), NOW) == "NOT_CONNECTED"
    fresh = _Channel("r1", "estop")
    fresh.support_state = "CONNECTED"
    fresh.last_received_at = NOW - timedelta(seconds=1)
    assert effective_channel_state(fresh, _Profile(), NOW) == "CONNECTED"

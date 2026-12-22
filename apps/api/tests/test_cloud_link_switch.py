from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.core import cloud_link
from app.core.errors import PlatformError
from app.modules.commands.operation_readiness import freeze_state
from app.modules.commands.service import assert_robot_can_execute

from services.dispatch_gate import GateDenied, final_publish_gate


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.deleted: list[str] = []

    def get(self, key: str):
        return self.kv.get(key)

    def set(self, key: str, value: str, nx: bool = False, px: int | None = None):
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    def incr(self, key: str):
        val = int(self.kv.get(key, "0")) + 1
        self.kv[key] = str(val)
        return val

    def delete(self, key: str):
        self.deleted.append(key)
        self.kv.pop(key, None)

    def scan_iter(self, match: str = "*", count: int = 100):
        prefix = match.rstrip("*")
        return [k for k in list(self.kv.keys()) if k.startswith(prefix)]


def test_cloud_link_master_switch_blocks_and_restores(monkeypatch) -> None:
    fake_redis = _FakeRedis()
    fake_redis.set("manual:lease:r2", '{"lease_id":"L1"}')
    monkeypatch.setattr(cloud_link, "get_redis", lambda: fake_redis)
    cloud_link.invalidate_cloud_link_cache()

    assert cloud_link.is_cloud_link_enabled(fake_redis, use_cache=False) is True

    # Turn OFF -> revokes manual lease, freezes readiness, blocks service & dispatch gate
    st_off = cloud_link.set_cloud_link_state(
        False, actor="admin", reason="车端硬件调整", redis_client=fake_redis
    )
    assert st_off["enabled"] is False
    assert "manual:lease:r2" in fake_redis.deleted
    assert cloud_link.is_cloud_link_enabled(fake_redis, use_cache=False) is False

    robot = SimpleNamespace(
        id="r2",
        vehicle_id="firebot-vehicle-02",
        agent_protocol="CANONICAL_MQTT",
        enabled=True,
        online_state="ONLINE",
        boot_id=str(uuid4()),
        estop_active=False,
    )
    settings = SimpleNamespace(
        firebot_deployment_env="REAL",
        downlink_frozen=False,
        sim_downlink_enabled=False,
        canonical_downlink_allowlist_set={"firebot-vehicle-02"},
        mqtt_host="mosquitto",
        mqtt_username="platform",
    )

    frozen, reasons, _ = freeze_state(robot, settings)
    assert frozen is True
    assert "CLOUD_LINK_DISABLED" in reasons

    with pytest.raises(PlatformError) as exc_info:
        assert_robot_can_execute(None, robot, "start_vehicle")  # type: ignore[arg-type]
    assert exc_info.value.code == "CLOUD_LINK_DISABLED"

    now = datetime.now(UTC)
    payload = {
        "vehicle_id": "firebot-vehicle-02",
        "target_boot_id": robot.boot_id,
        "command_id": "cmd-1",
        "cmd": "start_vehicle",
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=30)).isoformat(),
    }
    with pytest.raises(GateDenied) as gate_err:
        final_publish_gate(
            payload,
            robot,
            db=None,
            redis=fake_redis,
            settings=settings,
            now=now,
            path="outbox",
            destination="robot/firebot-vehicle-02/command",
        )
    assert gate_err.value.code == "FG_CLOUD_LINK_DISABLED"

    # Turn ON -> unfreezes immediately
    st_on = cloud_link.set_cloud_link_state(True, actor="admin", reason="恢复测试", redis_client=fake_redis)
    assert st_on["enabled"] is True
    assert cloud_link.is_cloud_link_enabled(fake_redis, use_cache=False) is True
    frozen2, reasons2, _ = freeze_state(robot, settings)
    assert frozen2 is False
    assert reasons2 == []

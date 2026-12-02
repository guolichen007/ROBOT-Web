"""A4 三态 readiness（application / control-plane / vehicle-control）——OWNER 安全策略冻结语义。

DOWNLINK_FROZEN=true（默认）：
- 应用业务依赖健康 → application ready（/health/ready 200）；
- 控制平面显式 FROZEN（dispatcher 心跳不参与判定）；
- 车辆控制显式 DISABLED（adapter 不参与判定）；
- 健康检查绝不要求/拉起 dispatcher。
未冻结：dispatcher 心跳恢复为 required（fail-closed 503）。
"""

from datetime import UTC, datetime

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.main import app
from app.modules.system import router as sys_router
from fastapi.testclient import TestClient


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as value:
        yield value


def _seed_heartbeats() -> None:
    redis = get_redis()
    redis.set("service:mqtt-ingress:heartbeat", "1")
    redis.set("service:task-worker:heartbeat", "1")


def _probe_all_ok(monkeypatch) -> None:
    # 网络探测与 CI 服务命名解耦（CI 的 postgres/redis 经 localhost 端口映射）：
    # 探测层恒 OK，把断言集中在三态 readiness 语义本身。
    monkeypatch.setattr(sys_router, "bounded_tcp_probe", lambda host, port: (True, ""))


def test_frozen_control_plane_allows_application_ready(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "downlink_frozen", True)
    _probe_all_ok(monkeypatch)
    _seed_heartbeats()
    resp = client.get("/health/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["readiness"]["application"]["ok"] is True
    assert body["readiness"]["control_plane"]["state"] == "FROZEN"
    assert body["readiness"]["control_plane"]["frozen"] is True
    assert body["readiness"]["vehicle_control"]["state"] == "DISABLED"
    assert body["readiness"]["vehicle_control"]["downlink_enabled"] is False
    assert body["checks"]["command_dispatcher"]["frozen"] is True
    assert body["checks"]["command_dispatcher"]["required"] is False


def test_unfrozen_missing_dispatcher_degrades(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "downlink_frozen", False)
    _probe_all_ok(monkeypatch)
    _seed_heartbeats()
    resp = client.get("/health/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["ok"] is False
    assert body["readiness"]["control_plane"]["state"] == "DEGRADED"
    assert body["checks"]["command_dispatcher"]["required"] is True
    assert body["checks"]["command_dispatcher"]["frozen"] is False


def test_vehicle_control_ready_semantics_when_unfrozen(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "downlink_frozen", False)
    monkeypatch.setattr(get_settings(), "vehicle_agent_v1_downlink_enabled", True)
    _probe_all_ok(monkeypatch)
    _seed_heartbeats()
    get_redis().set("service:vehicle-agent-adapter:heartbeat", datetime.now(UTC).isoformat())
    resp = client.get("/health/ready")
    body = resp.json()
    assert body["readiness"]["vehicle_control"]["state"] == "READY"
    assert body["readiness"]["vehicle_control"]["downlink_enabled"] is True
    # dispatcher 未冻结且无心跳 → 整体仍 degraded（控制平面 fail-closed）
    assert resp.status_code == 503


def test_frozen_overrides_enabled_downlink_to_disabled(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "downlink_frozen", True)
    monkeypatch.setattr(get_settings(), "vehicle_agent_v1_downlink_enabled", True)
    _probe_all_ok(monkeypatch)
    _seed_heartbeats()
    get_redis().set("service:vehicle-agent-adapter:heartbeat", datetime.now(UTC).isoformat())
    resp = client.get("/health/ready")
    body = resp.json()
    assert body["readiness"]["vehicle_control"]["state"] == "DISABLED"
    assert body["readiness"]["vehicle_control"]["downlink_enabled"] is False
    assert body["checks"]["vehicle_agent_adapter"]["required"] is False
    assert body["checks"]["command_dispatcher"]["frozen"] is True
    assert resp.status_code == 200

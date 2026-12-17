from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def _load_mqtt_ingress():
    root = Path(__file__).resolve().parents[3]
    mod_path = root / "services" / "mqtt-ingress" / "main.py"
    spec = importlib.util.spec_from_file_location("mqtt_ingress_main_test_obs", mod_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def get(self, key: str):
        return self.store.get(key)

    def set(self, key: str, value: str, **_kwargs):
        self.store[key] = value
        return True


def test_handle_sensor_merges_robot_status_and_clears_obstacle_distance(monkeypatch: pytest.MonkeyPatch) -> None:
    ingress = _load_mqtt_ingress()
    fake_redis = _FakeRedis()
    monkeypatch.setattr(ingress, "redis", fake_redis)
    monkeypatch.setattr(ingress, "touch_field_channel", lambda *_a, **_kw: {"support_state": "CONNECTED"})
    monkeypatch.setattr(ingress, "touch_sample_channel", lambda *_a, **_kw: {"support_state": "CONNECTED"})

    queued_events: list[tuple[str, dict]] = []

    def _queue_redis_set(_db, key: str, value: str, **_kw):
        fake_redis.set(key, value)

    def _queue_event(_db, event_type: str, payload: dict):
        queued_events.append((event_type, payload))

    monkeypatch.setattr(ingress, "queue_redis_set", _queue_redis_set)
    monkeypatch.setattr(ingress, "queue_event", _queue_event)

    db = MagicMock()
    robot = SimpleNamespace(id="r-002", vehicle_id="firebot-vehicle-02")
    now = datetime.now(UTC)

    # 1) sensor_uplink.py publishes 5G signal + voltage + smog
    ingress.handle_sensor(
        db,
        robot,
        {
            "boot_id": "boot-1",
            "seq": 1001,
            "smoke": 0.0,
            "smog_status": {"raw_value": 12, "percentage": 0.12, "alarm": False},
            "cellular": {"signal_percent": 58, "cellular_rat": "5G"},
            "robot_status": {"battery_voltage": 52.4, "charge_state": "DISCHARGING"},
        },
        now,
        now,
        "CANONICAL_MQTT",
    )

    # 2) r002_ros_cloud_agent.py publishes obstacle distance + path_stop_state
    ingress.handle_sensor(
        db,
        robot,
        {
            "boot_id": "boot-1",
            "seq": 1002,
            "top_ir_max": 38.5,
            "thermal": {"value": 38.5, "max_temp": 38.5},
            "robot_status": {
                "path_obstacle_distance": 1.85,
                "path_stop_state": True,
                "obstacle_takeover": False,
                "thermal_max_temp": 38.5,
            },
        },
        now,
        now,
        "CANONICAL_MQTT",
    )

    latest = json.loads(fake_redis.get("robot:firebot-vehicle-02:latest") or "{}")
    rs = latest["robot_status"]
    # Previous sensor_uplink fields MUST survive while obstacle fields are merged in
    assert rs["signal_percent"] == 58
    assert rs["cellular_rat"] == "5G"
    assert rs["battery_voltage"] == 52.4
    assert rs["path_obstacle_distance"] == 1.85
    assert rs["path_stop_state"] is True
    assert latest["top_ir_max"] == 38.5
    assert queued_events[-1][0] == "vehicle.sensor"
    assert queued_events[-1][1]["robot_status"]["path_obstacle_distance"] == 1.85

    # 3) Obstacle clears: explicit None MUST clear path_obstacle_distance without erasing signal_percent
    ingress.handle_sensor(
        db,
        robot,
        {
            "boot_id": "boot-1",
            "seq": 1003,
            "robot_status": {
                "path_obstacle_distance": None,
                "path_stop_state": False,
                "obstacle_takeover": False,
            },
        },
        now,
        now,
        "CANONICAL_MQTT",
    )
    latest_after = json.loads(fake_redis.get("robot:firebot-vehicle-02:latest") or "{}")
    assert latest_after["robot_status"]["path_obstacle_distance"] is None
    assert latest_after["robot_status"]["path_stop_state"] is False
    assert latest_after["robot_status"]["signal_percent"] == 58

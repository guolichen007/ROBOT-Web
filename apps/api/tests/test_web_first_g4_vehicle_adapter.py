"""WEB-FIRST G4：Vehicle Adapter 合同测试（真实 PostgreSQL；所有 REAL 动作零下行副作用）。

正常状态 / 断线 / 重连 / 重启 boot_id 改变 / 迟到消息 / 重复消息 / 重复命令 / 命令过期 / 错车 /
错 boot / ACK 超时 / 执行状态缺失 / 地图身份不一致 / 急停未知 / 互锁不满足 /
能力未声明 / 能力未验证。

注意：这些是合同与 Mock 测试，不是真实车辆通过证明（REAL_CONTROL=NO-GO）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.core.config import get_settings
from app.core.events import get_redis
from app.core.security import hash_password
from app.db.models import (
    Command,
    OutboxEvent,
    Robot,
    RobotCapability,
    RobotIntegrationProfile,
    RobotSensorProfile,
    SceneLoadRequest,
    Task,
    User,
)
from app.db.session import SessionLocal
from app.main import app
from app.modules import vehicle_adapter as va
from app.modules.vehicle_capabilities import MECHANISM_CONTRACT_FIELDS, vehicle_capabilities
from fastapi.testclient import TestClient
from sqlalchemy import func, select

NOW = datetime(2026, 12, 3, 8, 0, 0, tzinfo=UTC)


def robot(**over):
    base = dict(
        id=str(uuid4()),
        vehicle_id="R002",
        agent_protocol="CANONICAL_MQTT",
        online_state="ONLINE",
        last_seen_at=NOW,
        boot_id="boot-a",
        estop_active=False,
        current_map_id=None,
        current_map_version=None,
        loaded_scene_version_id=None,
        loaded_scene_digest=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


def side_effects() -> dict[str, int]:
    with SessionLocal() as db:
        return {
            "commands": db.scalar(select(func.count()).select_from(Command)) or 0,
            "outbox": db.scalar(select(func.count()).select_from(OutboxEvent)) or 0,
            "tasks": db.scalar(select(func.count()).select_from(Task)) or 0,
            "scene_loads": db.scalar(select(func.count()).select_from(SceneLoadRequest)) or 0,
        }


class TestRealAdapterNeverDownlinks:
    @pytest.mark.parametrize(
        "vehicle_id", ["R001", "R002", "firebot-vehicle-01", "firebot-vehicle-02"]
    )
    def test_real_vehicles_always_get_the_placeholder(self, vehicle_id):
        assert isinstance(va.adapter_for(robot(vehicle_id=vehicle_id)), va.RealVehicleAdapter)

    def test_every_real_write_is_refused_with_zero_side_effects(self, monkeypatch):
        published: list = []
        import paho.mqtt.client as mqtt_client

        monkeypatch.setattr(
            mqtt_client.Client, "publish", lambda *a, **k: published.append(a), raising=False
        )
        before = side_effects()
        a = va.adapter_for(robot())
        results = [
            a.request_scene_load("scene", request_id="r1"),
            a.submit_mission({"mission_kind": "PATROL"}, request_id="r2"),
            a.cancel_mission("m1", request_id="r3"),
            *[
                a.send_device_operation(dev, op, request_id=f"d-{dev}-{op}")
                for dev, op in [
                    ("fire_shield", "open"),
                    ("mast", "extend"),
                    ("water_valve", "open"),
                    ("front_lift", "up"),
                    ("rear_lift", "down"),
                    ("curtain", "expand"),
                ]
            ],
        ]
        for r in results:
            assert r.accepted is False
            assert r.execution_state == "REJECTED"
            assert r.reason_code == "REAL_CONTROL_NOT_AUTHORIZED"
            assert r.detail["command_created"] is False
            assert r.detail["outbox_written"] is False
            assert r.detail["mqtt_published"] is False
            assert r.detail["ros_called"] is False
            assert r.adapter_name == "REAL_VEHICLE_PLACEHOLDER"
        assert published == []
        assert side_effects() == before

    def test_result_structure_has_every_unified_field(self):
        r = va.adapter_for(robot()).submit_mission({}, request_id="req-1").to_dict()
        for key in (
            "request_id",
            "correlation_id",
            "vehicle_id",
            "boot_id",
            "protocol_version",
            "adapter_name",
            "accepted",
            "execution_state",
            "reason_code",
            "source_timestamp",
            "received_at",
        ):
            assert key in r, key
        assert r["request_id"] == "req-1" and r["vehicle_id"] == "R002" and r["boot_id"] == "boot-a"

    def test_synthetic_vehicle_writes_route_to_existing_pipeline_only(self):
        a = va.adapter_for(robot(vehicle_id="firebot-sim-r002"))
        assert isinstance(a, va.ProtocolReadAdapter)
        r = a.submit_mission({}, request_id="x")
        assert r.accepted is False and r.reason_code == "ROUTED_TO_EXISTING_PIPELINE_ONLY"
        assert r.detail["command_created"] is False


class TestFreshnessAndStatus:
    def test_normal_fresh(self):
        assert va.freshness(NOW - timedelta(seconds=1), "ONLINE", NOW) == "FRESH"

    def test_stale_is_never_shown_as_normal_online(self):
        assert va.freshness(NOW - timedelta(seconds=5), "ONLINE", NOW) == "STALE"
        assert va.freshness(NOW - timedelta(seconds=60), "ONLINE", NOW) == "STALE"

    def test_disconnect_and_unknown(self):
        assert va.freshness(NOW, "OFFLINE", NOW) == "OFFLINE"
        assert va.freshness(None, "ONLINE", NOW) == "UNKNOWN"
        assert va.freshness(NOW - timedelta(seconds=60), "UNKNOWN", NOW) == "OFFLINE"

    def test_future_timestamp_is_untrusted(self):
        assert va.freshness(NOW + timedelta(seconds=30), "ONLINE", NOW) == "UNKNOWN"

    def test_estop_null_is_unknown_not_false(self):
        assert va.estop_display(None) == "UNKNOWN"
        assert va.estop_display(False) == "RELEASED"
        assert va.estop_display(True) == "ACTIVE"
        status = va.adapter_for(robot(estop_active=None)).get_status()
        assert status.detail["estop"] == "UNKNOWN"

    def test_status_carries_map_identity_and_boot(self):
        s = va.adapter_for(
            robot(loaded_scene_version_id="sv1", loaded_scene_digest="d" * 64)
        ).get_status()
        assert s.detail["map_identity"]["loaded_scene_digest"] == "d" * 64
        assert s.detail["boot_id"] == "boot-a"

    def test_readiness_absent_is_unknown_not_allowed(self):
        r = va.adapter_for(robot()).get_operation_readiness()
        assert r.accepted is False and r.reason_code == "READINESS_NOT_EVALUATED"


def msg(**over):
    base = {
        "vehicle_id": "R002",
        "boot_id": "boot-a",
        "seq": 11,
        "source_timestamp": (NOW - timedelta(seconds=1)).isoformat(),
        "kind": "TELEMETRY",
    }
    base.update(over)
    return base


class TestUplinkAdmission:
    def check(self, m, last_seq=10, boot="boot-a"):
        return va.message_admissible(
            expected_vehicle_id="R002", current_boot_id=boot, last_seq=last_seq, message=m, now=NOW
        )

    def test_normal(self):
        assert self.check(msg()) == (True, None)

    def test_wrong_vehicle(self):
        assert self.check(msg(vehicle_id="R001")) == (False, "WRONG_VEHICLE")

    def test_reboot_boot_id_change_needs_boot_session(self):
        assert self.check(msg(boot_id="boot-b")) == (False, "BOOT_ID_MISMATCH")
        assert self.check(msg(boot_id="boot-b", kind="BOOT_SESSION")) == (True, None)

    def test_reconnect_after_disconnect_same_boot_continues_seq(self):
        assert self.check(msg(seq=12), last_seq=11) == (True, None)

    def test_late_and_duplicate(self):
        assert self.check(msg(seq=10)) == (False, "DUPLICATE_OR_LATE_SEQ")
        assert self.check(msg(seq=9)) == (False, "DUPLICATE_OR_LATE_SEQ")

    def test_expired_and_future(self):
        old = (NOW - timedelta(seconds=30)).isoformat()
        assert self.check(msg(source_timestamp=old)) == (False, "MESSAGE_EXPIRED")
        future = (NOW + timedelta(seconds=30)).isoformat()
        assert self.check(msg(source_timestamp=future)) == (False, "SOURCE_TIMESTAMP_IN_FUTURE")

    def test_missing_fields(self):
        assert self.check(msg(boot_id=None)) == (False, "BOOT_ID_MISSING")
        assert self.check(msg(seq=None)) == (False, "SEQ_MISSING")
        assert self.check(msg(source_timestamp=None)) == (False, "SOURCE_TIMESTAMP_MISSING")


def cmd(**over):
    base = {
        "request_id": "req",
        "command_id": "cmd",
        "correlation_id": "corr",
        "idempotency_key": "idem",
        "vehicle_id": "R002",
        "target_boot_id": "boot-a",
        "expires_at": (NOW + timedelta(seconds=30)).isoformat(),
    }
    base.update(over)
    return base


class TestCommandContract:
    def check(self, c, boot="boot-a"):
        return va.command_admissible(c, vehicle_id="R002", boot_id=boot, now=NOW)

    def test_valid(self):
        assert self.check(cmd()) == (True, None)

    def test_wrong_vehicle_and_boot(self):
        assert self.check(cmd(vehicle_id="R001")) == (False, "WRONG_VEHICLE")
        assert self.check(cmd(target_boot_id="boot-old")) == (False, "TARGET_BOOT_ID_MISMATCH")
        assert self.check(cmd(), boot=None) == (False, "TARGET_BOOT_ID_MISMATCH")

    def test_expired(self):
        past = (NOW - timedelta(seconds=1)).isoformat()
        assert self.check(cmd(expires_at=past)) == (False, "COMMAND_EXPIRED")

    def test_missing_ids_and_idempotency(self):
        for key in ("request_id", "command_id", "correlation_id", "idempotency_key"):
            assert self.check(cmd(**{key: ""})) == (False, f"{key.upper()}_MISSING")

    def test_ack_timeout_and_unknown_outcome_require_reconciliation(self):
        for status in ("TIMEOUT", "PUBLISHED_UNCONFIRMED", "NEEDS_REVIEW"):
            assert va.retry_decision(status, "navigate") == "RECONCILE_FIRST"
            assert va.lifecycle_to_execution_state(status) == "UNKNOWN"
        assert va.retry_decision("PUBLISHED", "navigate") == "IN_FLIGHT_DO_NOT_RESEND"
        assert va.retry_decision("SUCCEEDED", "navigate") == "NEW_INTENT_REQUIRED"

    def test_publish_is_not_execution(self):
        assert va.lifecycle_to_execution_state("PUBLISHED") == "SERVER_ACCEPTED"
        assert va.lifecycle_to_execution_state("ACK_ACCEPTED") == "VEHICLE_ACK"
        assert va.lifecycle_to_execution_state("EXECUTING") == "VEHICLE_EXECUTING"
        assert va.lifecycle_to_execution_state("") == "UNKNOWN"  # 执行状态缺失

    def test_lifecycle_and_stop_semantics_are_distinct(self):
        assert {"TIMEOUT", "PUBLISHED_UNCONFIRMED", "NEEDS_REVIEW"} <= set(va.COMMAND_LIFECYCLE)
        assert len(va.STOP_SEMANTICS) == 5
        assert "HARDWARE_ESTOP" in va.STOP_SEMANTICS


@pytest.fixture
def r002():
    with SessionLocal() as db:
        return db.scalar(select(Robot).where(Robot.vehicle_id == "R002")).id


class TestCapabilityLevels:
    def _snapshot(self, robot_id):
        with SessionLocal() as db:
            cap = db.get(RobotCapability, robot_id)
            integ = db.scalar(
                select(RobotIntegrationProfile).where(RobotIntegrationProfile.robot_id == robot_id)
            )
            return (
                (list(cap.sensors_json), list(cap.media_json), list(cap.supported_commands_json))
                if cap
                else None,
                integ.control_contract_verified if integ else None,
            )

    def test_undeclared_is_unknown_and_declared_never_auto_verified(self, r002):
        saved = self._snapshot(r002)
        try:
            with SessionLocal.begin() as db:
                cap = db.get(RobotCapability, r002)
                if cap is None:
                    cap = RobotCapability(
                        robot_id=r002, supported_commands_json=[], sensors_json=[], media_json=[]
                    )
                    db.add(cap)
                cap.sensors_json = ["imu", "roof_thermal"]
                cap.media_json = []
                cap.supported_commands_json = ["navigate"]
            with SessionLocal() as db:
                robot_row = db.get(Robot, r002)
                matrix = vehicle_capabilities(db, robot_row)
            levels = {i["key"]: i["level"] for i in matrix["items"]}
            assert levels["sensor.imu"] == "DECLARED"
            assert levels["sensor.roof_thermal"] == "DECLARED"
            assert levels["sensor.rear_lidar"] == "UNKNOWN"  # 能力未声明
            assert levels["navigation.navigate"] in ("DECLARED", "CONTRACT_VERIFIED")
            assert all(i["level"] != "FIELD_VERIFIED" for i in matrix["items"])
            for m in matrix["mechanisms"]:
                assert m["controllable"] is False  # 互锁/反馈合同未验证 → 不可控
                assert set(m["contract"]) == set(MECHANISM_CONTRACT_FIELDS)
                assert set(m["contract"].values()) == {"NOT_VERIFIED"}
            shield = next(m for m in matrix["mechanisms"] if m["key"] == "fire_shield")
            assert shield["control_state"] == "DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED"
        finally:
            with SessionLocal.begin() as db:
                cap = db.get(RobotCapability, r002)
                if saved[0] is None:
                    if cap is not None:
                        db.delete(cap)
                else:
                    cap.sensors_json, cap.media_json, cap.supported_commands_json = saved[0]

    def test_field_verified_requires_declaration_and_field_evidence(self, r002):
        with SessionLocal() as db:
            robot_row = db.get(Robot, r002)
            profile = RobotSensorProfile(robot_id=r002, channel="rear_lidar", verified_at=NOW)
            db.add(profile)
            db.flush()
            matrix = vehicle_capabilities(db, robot_row)
            db.rollback()
        levels = {i["key"]: i["level"] for i in matrix["items"]}
        # 有现场记录但车端未声明 → 仍不可升级（证据链必须从声明开始）
        assert levels["sensor.rear_lidar"] == "UNKNOWN"

    def test_mock_source_contract_flags_never_upgrade(self, r002):
        """种子/模拟代理写入的 *_contract_verified 不是独立合同证据：MOCK 源恒不升级。"""
        with SessionLocal() as db:
            robot_row = db.get(Robot, r002)
            integ = db.scalar(
                select(RobotIntegrationProfile).where(RobotIntegrationProfile.robot_id == r002)
            )
            assert integ is not None
            integ.source_kind = "MOCK"
            integ.control_contract_verified = True
            db.flush()
            mock_matrix = vehicle_capabilities(db, robot_row)
            integ.source_kind = "CANONICAL_MQTT"
            db.flush()
            real_matrix = vehicle_capabilities(db, robot_row)
            db.rollback()
        mock_levels = {i["key"]: i for i in mock_matrix["items"]}
        assert all(i["level"] != "CONTRACT_VERIFIED" for i in mock_matrix["items"])
        nav = mock_levels["navigation.navigate"]
        if nav["level"] == "DECLARED":
            assert any("MOCK_SOURCE_IGNORED" in e for e in nav["evidence"])
            # 非 MOCK 源 + 平台侧合同登记 → 才允许 CONTRACT_VERIFIED
            real_levels = {i["key"]: i["level"] for i in real_matrix["items"]}
            assert real_levels["navigation.navigate"] == "CONTRACT_VERIFIED"


@pytest.fixture
def client():
    get_redis().flushdb()
    with SessionLocal.begin() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        admin.password_hash = hash_password(get_settings().effective_admin_password)
        admin.must_change_password = False
        admin.status = "ACTIVE"
    with TestClient(app) as c:
        token = c.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": get_settings().effective_admin_password},
        ).json()["access_token"]
        c.headers["Authorization"] = f"Bearer {token}"
        yield c


class TestReadEndpoints:
    def test_capabilities_and_adapter_status_are_read_only(self, client):
        before = side_effects()
        caps = client.get("/api/v1/robots/R002/vehicle-capabilities")
        assert caps.status_code == 200
        assert caps.json()["levels"] == list(
            ("UNKNOWN", "DECLARED", "CONTRACT_VERIFIED", "FIELD_VERIFIED")
        )
        st = client.get("/api/v1/robots/R002/adapter-status")
        assert st.status_code == 200
        body = st.json()
        assert body["adapter_name"] == "REAL_VEHICLE_PLACEHOLDER"
        assert body["real_control"] == "NO-GO"
        assert body["status"]["detail"]["estop"] in ("UNKNOWN", "ACTIVE", "RELEASED")
        assert body["operation_readiness"]["source"] == "SERVER_OPERATION_READINESS"
        assert side_effects() == before

    def test_unknown_vehicle_404(self, client):
        assert client.get("/api/v1/robots/NOPE/adapter-status").status_code == 404


class TestSchemaGoldenFixtures:
    """JSON Schema + golden fixtures: positives validate, negatives are rejected, and live
    adapter results produced by the code validate against the same schema."""

    ROOT = __import__("pathlib").Path(__file__).resolve().parents[3] / (
        "packages/protocol-schemas/vehicle-adapter"
    )

    def _validator(self):
        import json

        from jsonschema import Draft202012Validator

        schema = json.loads((self.ROOT / "vehicle-adapter.schema.json").read_text("utf-8"))
        Draft202012Validator.check_schema(schema)
        return Draft202012Validator(schema)

    def test_examples(self):
        import json

        v = self._validator()
        files = sorted((self.ROOT / "examples").glob("*.json"))
        assert len(files) >= 6
        for f in files:
            doc = json.loads(f.read_text("utf-8"))
            errors = list(v.iter_errors(doc))
            if f.name.endswith(".invalid.json"):
                assert errors, f"{f.name} must be rejected"
            else:
                assert not errors, (f.name, [e.message for e in errors])

    def test_live_results_validate(self):
        import json

        v = self._validator()
        a = va.adapter_for(robot(estop_active=None))
        docs = [
            a.get_status().to_dict(),
            a.submit_mission({"mission_kind": "PATROL"}, request_id="x").to_dict(),
            a.send_device_operation("curtain", "expand", request_id="y").to_dict(),
            va.adapter_for(robot(vehicle_id="firebot-sim-x"))
            .cancel_mission("m", request_id="z")
            .to_dict(),
        ]
        for d in docs:
            assert not list(v.iter_errors(json.loads(json.dumps(d)))), d

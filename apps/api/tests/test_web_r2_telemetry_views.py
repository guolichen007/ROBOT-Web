"""REPAIR-SIMULATION-R1 Phase 3｜R1-TEL-01 battery/smoke 单一数据源归一化投影。

Ingress 对 battery/smoke 每 channel 维护一条权威 view：
- typed 新鲜时优先（主值与详情同一条样本，legacy 绝不混入）；
- typed 缺 percentage → value=None，不回退旧 legacy 数值；
- typed 过期（view 年龄 > TYPED_VIEW_PRIORITY_MAX_AGE_S）后 legacy 才接管，旧 detail 一并清除；
- legacy-only 路径保持兼容；location/status 的 legacy battery 同样进入视图。
"""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.core.events import get_redis
from app.db.models import Robot
from app.db.session import SessionLocal
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[3]


def _ingress():
    spec = importlib.util.spec_from_file_location(
        "firebot_r2_telemetry_views_ingress", ROOT / "services/mqtt-ingress/main.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


INGRESS = _ingress()


def _latest() -> dict:
    return json.loads(get_redis().get("robot:R002:latest") or "{}")


def _robot() -> Robot:
    with SessionLocal() as db:
        return db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))


def _typed_battery(percentage: float | None = 73.0, received: datetime | None = None) -> dict:
    return {
        "battery_percentage": percentage,
        "battery_voltage": 48.2,
        "battery_current": -2.1,
        "battery_temperature": 31.0,
        "battery_capacity": 18.4,
        "battery_charge_state": 2,
        "battery_cycle_count": 112,
        "source_stamp": None,
        "received_at": (received or datetime.now(UTC)).isoformat(),
    }


def _typed_smog(received: datetime | None = None) -> dict:
    return {
        "raw_value": 42,
        "percentage": 0.42,
        "alarm": False,
        "source_stamp": None,
        "received_at": (received or datetime.now(UTC)).isoformat(),
    }


def _status(boot: str, battery: float) -> dict:
    return {"message_id": str(uuid4()), "boot_id": boot, "seq": 5, "battery": battery}


def _sensor(boot: str, **over) -> dict:
    msg = {"message_id": str(uuid4()), "boot_id": boot, "seq": 6}
    msg.update(over)
    return msg


def _location(boot: str, battery: float | None, received: datetime) -> dict:
    return {
        "message_id": str(uuid4()),
        "position": {"x": 1.0, "y": 2.0, "theta": 0.1},
        "site_code": "DEMO_PARKING",
        "map_code": "corp",
        "map_version": "r2-1",
        "map_checksum": "corp-checksum",
        "frame_id": "map",
        "localization_status": "OK",
        "boot_id": boot,
        "seq": 9,
        "battery": battery,
        "timestamp": received.isoformat(),
    }


def test_legacy_battery_view_then_typed_wins_no_mixing() -> None:
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    t0 = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_status(
            db, robot, _status(boot, 91.0), t0 - timedelta(seconds=1), t0, "CANONICAL_MQTT"
        )
    view = _latest()["battery_view"]
    assert view["value"] == 91.0 and view["source"] == "legacy" and view["detail"] is None
    # typed 73 到达 → typed 优先
    t1 = t0 + timedelta(seconds=2)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_sensor(
            db,
            robot,
            _sensor(boot, battery_info=_typed_battery(73.0, t1)),
            t1 - timedelta(seconds=1),
            t1,
            "CANONICAL_MQTT",
        )
    view = _latest()["battery_view"]
    assert view["value"] == 73.0 and view["source"] == "typed"
    assert view["detail"]["battery_voltage"] == 48.2
    # typed 仍新鲜时 legacy 92 到达 → 绝不覆盖（主值/详情绝不混样）
    t2 = t1 + timedelta(seconds=5)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_status(
            db, robot, _status(boot, 92.0), t2 - timedelta(seconds=1), t2, "CANONICAL_MQTT"
        )
    view = _latest()["battery_view"]
    assert view["value"] == 73.0 and view["source"] == "typed", view
    assert view["detail"]["battery_voltage"] == 48.2


def test_typed_battery_missing_percentage_no_fallback() -> None:
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    t0 = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_status(
            db, robot, _status(boot, 91.0), t0 - timedelta(seconds=1), t0, "CANONICAL_MQTT"
        )
        INGRESS.handle_sensor(
            db,
            robot,
            _sensor(boot, battery_info=_typed_battery(None, t0)),
            t0 - timedelta(seconds=1),
            t0,
            "CANONICAL_MQTT",
        )
    view = _latest()["battery_view"]
    assert view["source"] == "typed"
    assert view["value"] is None  # 当前有效样本没有 percentage → 未知，不回退 91


def test_typed_view_expires_then_legacy_takes_over_detail_cleared() -> None:
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    t0 = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_sensor(
            db,
            robot,
            _sensor(boot, battery_info=_typed_battery(73.0, t0)),
            t0 - timedelta(seconds=1),
            t0,
            "CANONICAL_MQTT",
        )
    assert _latest()["battery_view"]["source"] == "typed"
    # 31s 后 legacy 到达 → typed 过期，legacy 接管且旧 detail 清除
    t1 = t0 + timedelta(seconds=31)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_status(
            db, robot, _status(boot, 91.0), t1 - timedelta(seconds=1), t1, "CANONICAL_MQTT"
        )
    view = _latest()["battery_view"]
    assert view["value"] == 91.0 and view["source"] == "legacy" and view["detail"] is None, view


def test_smoke_view_matrix_typed_legacy_switch() -> None:
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    t0 = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        # legacy smoke=88 → legacy 视图
        INGRESS.handle_sensor(
            db, robot, _sensor(boot, smoke=88), t0 - timedelta(seconds=1), t0, "CANONICAL_MQTT"
        )
    view = _latest()["smoke_view"]
    assert view["value"] == 88 and view["source"] == "legacy" and view["detail"] is None
    # typed 0.42/42/False → typed 优先
    t1 = t0 + timedelta(seconds=2)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_sensor(
            db,
            robot,
            _sensor(boot, smog_status=_typed_smog(t1)),
            t1 - timedelta(seconds=1),
            t1,
            "CANONICAL_MQTT",
        )
    view = _latest()["smoke_view"]
    assert view["value"] == 0.42 and view["source"] == "typed"
    assert view["detail"]["raw_value"] == 42 and view["detail"]["alarm"] is False
    # typed 新鲜时 legacy 99 到达 → 不覆盖
    t2 = t1 + timedelta(seconds=5)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_sensor(
            db, robot, _sensor(boot, smoke=99), t2 - timedelta(seconds=1), t2, "CANONICAL_MQTT"
        )
    view = _latest()["smoke_view"]
    assert view["value"] == 0.42 and view["source"] == "typed", view
    # typed 过期后 legacy 接管（detail 清除）
    t3 = t1 + timedelta(seconds=31)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_sensor(
            db, robot, _sensor(boot, smoke=88), t3 - timedelta(seconds=1), t3, "CANONICAL_MQTT"
        )
    view = _latest()["smoke_view"]
    assert view["value"] == 88 and view["source"] == "legacy" and view["detail"] is None, view


def test_location_legacy_battery_enters_view() -> None:
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    t0 = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_location(
            db, robot, _location(boot, 77.0, t0), t0, t0, source_kind="CANONICAL"
        )
    view = _latest()["battery_view"]
    assert view["value"] == 77.0 and view["source"] == "legacy"


def test_boot_switch_clears_old_boot_telemetry_views_then_new_boot_legacy_enters() -> None:
    """R002-R11 A1 规则7：boot 切换后旧 boot 的归一化视图立即失效；
    新 boot 尚无 typed 样本时不得继续显示旧 boot 数值；新 boot 的 legacy 样本可正常进入视图。"""
    get_redis().delete("robot:R002:latest")
    boot1 = str(uuid4())
    boot2 = str(uuid4())
    t0 = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        # 先建立 boot1 会话，避免 DB 中 robot.boot_id 为空导致 cleanup 分支被跳过
        assert INGRESS.accept_boot_session(db, robot, {"boot_id": boot1, "type": "heartbeat"}, t0)
        INGRESS.handle_sensor(
            db,
            robot,
            _sensor(boot1, battery_info=_typed_battery(73.0, t0), smog_status=_typed_smog(t0)),
            t0 - timedelta(seconds=1),
            t0,
            "CANONICAL_MQTT",
        )
    assert _latest()["battery_view"]["value"] == 73.0
    assert _latest()["smoke_view"]["value"] == 0.42
    # boot2 建立 → 旧 boot 视图与 legacy raw 立即清除
    t1 = t0 + timedelta(seconds=2)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        assert INGRESS.accept_boot_session(db, robot, {"boot_id": boot2, "type": "heartbeat"}, t1)
        assert robot.battery is None
    latest = _latest()
    assert "battery_view" not in latest, latest
    assert "smoke_view" not in latest, latest
    assert "battery" not in latest, latest  # legacy raw 同步失效（否则被 location/status 复活）
    # 新 boot 的 legacy 样本正常进入视图（不复活旧值）
    t2 = t1 + timedelta(seconds=2)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        INGRESS.handle_status(
            db, robot, _status(boot2, 91.0), t2 - timedelta(seconds=1), t2, "CANONICAL_MQTT"
        )
    view = _latest()["battery_view"]
    assert view["value"] == 91.0 and view["source"] == "legacy", view


def test_boot_switch_clear_survives_update_online_in_same_tx() -> None:
    """R002-R11 A1：boot 切换清除后，同一事务内的 update_online 重读 latest 再写回
    时不得复活旧 boot 视图（生产消息流 accept_boot_session → update_online）。"""
    get_redis().delete("robot:R002:latest")
    boot1 = str(uuid4())
    boot2 = str(uuid4())
    t0 = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        assert INGRESS.accept_boot_session(db, robot, {"boot_id": boot1, "type": "heartbeat"}, t0)
        INGRESS.handle_sensor(
            db,
            robot,
            _sensor(boot1, battery_info=_typed_battery(73.0, t0), smog_status=_typed_smog(t0)),
            t0 - timedelta(seconds=1),
            t0,
            "CANONICAL_MQTT",
        )
    assert _latest()["battery_view"]["value"] == 73.0
    t1 = t0 + timedelta(seconds=2)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        assert INGRESS.accept_boot_session(
            db, robot, {"boot_id": boot2, "type": "availability"}, t1
        )
        # 同一事务内后续处理器：update_online 重读并写回 latest
        INGRESS.update_online(db, robot, "ONLINE", {"boot_id": boot2}, "test")
    latest = _latest()
    assert "battery_view" not in latest, latest
    assert "smoke_view" not in latest, latest
    assert "battery" not in latest, latest

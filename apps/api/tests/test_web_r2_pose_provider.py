"""WEB-HARDWARE-READY-02 Phase 1｜后端 pose provenance 与 Provider 规则（P-05/P-06/P-19）。

- edge 显式携带 ros_observed_at / bridge_received_at：pose_observed_at 采用 ROS 观测时间，
  envelope timestamp 绝不冒充 ROS stamp；显式携带但非法 → fail-closed 丢弃可信 pose 投影。
- 旧 edge 无 ros_observed_at：保持 envelope 回退（兼容）。
- pose_quality：cartographer 无独立 quality source 封顶 UNVERIFIED；AMCL DEGRADED → STALE；
  无 pose_provider 的历史数据规则不变。
"""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from app.core.events import get_redis
from app.db.models import Robot
from app.db.session import SessionLocal
from app.modules.scenes.pose_quality import pose_quality
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[3]


def _ingress():
    spec = importlib.util.spec_from_file_location(
        "firebot_r2_pose_provider_ingress", ROOT / "services/mqtt-ingress/main.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _location(boot: str, **over) -> dict:
    msg = {
        "message_id": str(uuid4()),
        "position": {"x": 28.854, "y": -0.197483, "theta": -0.0451},
        "site_code": "DEMO_PARKING",
        "map_code": "corp",
        "map_version": "r2-1",
        "map_checksum": "corp-checksum",
        "frame_id": "map",
        "localization_status": "OK",
        "boot_id": boot,
        "seq": 7,
    }
    msg.update(over)
    return msg


def _latest() -> dict:
    return json.loads(get_redis().get("robot:R002:latest") or "{}")


def _robot(boot: str) -> Robot:
    with SessionLocal() as db:
        return db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))


def test_ros_observed_at_used_not_envelope() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    envelope = datetime.now(UTC) - timedelta(seconds=20)  # 老 envelope 不得冒充观测时间
    ros_obs = datetime.now(UTC) - timedelta(seconds=1)
    bridge_recv = datetime.now(UTC) - timedelta(seconds=2)
    received = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_location(
            db,
            robot,
            _location(
                boot,
                provider="amcl_pose",
                ros_observed_at=ros_obs.isoformat(),
                bridge_received_at=bridge_recv.isoformat(),
            ),
            envelope,
            received,
            source_kind="CANONICAL",
        )
    latest = _latest()
    assert latest["pose_observed_at"] == ros_obs.isoformat()
    assert latest["pose_bridge_received_at"] == bridge_recv.isoformat()
    assert latest["pose_received_at"] == received.isoformat()
    assert latest["pose_provider"] == "amcl_pose"
    assert latest["pose_source"] == "CANONICAL:amcl_pose"


def test_invalid_explicit_ros_observed_fail_closed() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    now = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_location(
            db,
            robot,
            _location(boot, provider="amcl_pose", ros_observed_at="not-a-time"),
            now,
            now,
            source_kind="CANONICAL",
        )
    latest = _latest()
    for key in (
        "x",
        "y",
        "theta",
        "position",
        "pose_received_at",
        "pose_observed_at",
        "pose_boot_id",
        "pose_provider",
    ):
        assert key not in latest, key


def test_legacy_no_ros_observed_keeps_envelope_fallback() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    envelope = datetime.now(UTC) - timedelta(seconds=1)
    received = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_location(db, robot, _location(boot), envelope, received, source_kind="MOCK")
    latest = _latest()
    assert latest["pose_observed_at"] == envelope.isoformat()
    assert latest["pose_source"] == "MOCK:location"
    assert "pose_provider" not in latest


# ---- pose_quality：Provider 规则（P-19/P-11）----


def _latest_for_pose(
    boot: str, provider: str | None = None, localization_status: str = "OK", age_s: float = 1.0
) -> dict:
    now = datetime.now(UTC)
    stamp = (now - timedelta(seconds=age_s)).isoformat()
    return {
        "pose_observed_at": stamp,
        "pose_received_at": stamp,
        "pose_boot_id": boot,
        "pose_provider": provider,
        "pose_source": f"X:{provider}" if provider else "X:location",
        "x": 1.0,
        "y": 2.0,
        "theta": 0.1,
        "frame_id": "map",
        "localization_status": localization_status,
    }


def _pose_robot(boot: str) -> SimpleNamespace:
    return SimpleNamespace(online_state="ONLINE", boot_id=boot)


def test_cartographer_capped_unverified() -> None:
    boot = str(uuid4())
    latest = _latest_for_pose(boot, provider="cartographer_tracked_pose")
    out = pose_quality(_pose_robot(boot), latest, "MATCH", now=datetime.now(UTC), stale_s=3.0)
    assert out["state"] == "UNVERIFIED", out
    assert "CARTOGRAPHER_NO_INDEPENDENT_QUALITY" in out["reasons"]


def test_amcl_fresh_match_live() -> None:
    boot = str(uuid4())
    latest = _latest_for_pose(boot, provider="amcl_pose")
    out = pose_quality(_pose_robot(boot), latest, "MATCH", now=datetime.now(UTC), stale_s=3.0)
    assert out["state"] == "LIVE", out


def test_amcl_degraded_not_live() -> None:
    boot = str(uuid4())
    latest = _latest_for_pose(boot, provider="amcl_pose", localization_status="DEGRADED")
    out = pose_quality(_pose_robot(boot), latest, "MATCH", now=datetime.now(UTC), stale_s=3.0)
    assert out["state"] == "STALE", out
    assert "LOCALIZATION_NOT_OK" in out["reasons"]


def test_no_provider_legacy_unchanged() -> None:
    # 兼容：无 pose_provider 的历史数据仍按原规则判 LIVE
    boot = str(uuid4())
    latest = _latest_for_pose(boot)
    out = pose_quality(_pose_robot(boot), latest, "MATCH", now=datetime.now(UTC), stale_s=3.0)
    assert out["state"] == "LIVE", out


# ---- R1-POSE-01：provider key 存在 → 新合同（fail-closed 矩阵）----

CLEARED_KEYS = (
    "x",
    "y",
    "theta",
    "position",
    "pose_received_at",
    "pose_observed_at",
    "pose_boot_id",
    "pose_provider",
    "pose_source",
    "motion_samples",
)


def _assert_trusted_cleared(latest: dict) -> None:
    for key in CLEARED_KEYS:
        assert key not in latest, key


def _call_location(ingress, msg: dict) -> dict:
    boot = msg["boot_id"]
    now = datetime.now(UTC)
    with SessionLocal.begin() as db:
        robot = db.scalar(select(Robot).where(Robot.vehicle_id == "R002"))
        ingress.handle_location(db, robot, msg, now, now, source_kind="CANONICAL")
    return _latest()


def test_cartographer_valid_stamp_trusted() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    ros_obs = datetime.now(UTC) - timedelta(seconds=1)
    latest = _call_location(
        ingress,
        _location(
            str(uuid4()),
            provider="cartographer_tracked_pose",
            ros_observed_at=ros_obs.isoformat(),
        ),
    )
    assert latest["pose_observed_at"] == ros_obs.isoformat()
    assert latest["pose_provider"] == "cartographer_tracked_pose"
    assert latest["pose_source"] == "CANONICAL:cartographer_tracked_pose"
    assert latest["x"] == 28.854
    assert "pose_reject_reason" not in latest


def test_provider_present_missing_stamp_fail_closed() -> None:
    # R1-POSE-01 缺陷反例：provider 存在但 ros_observed_at 缺失 ——
    # 不得回退 envelope(source_ts)，必须清除可信投影。
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    latest = _call_location(ingress, _location(str(uuid4()), provider="amcl_pose"))
    _assert_trusted_cleared(latest)
    assert latest["pose_reject_reason"] == "POSE_ROS_STAMP_MISSING"
    assert "diagnostic_pose" in latest


def test_provider_none_fail_closed() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    latest = _call_location(
        ingress,
        _location(
            str(uuid4()),
            provider="none",
            ros_observed_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        ),
    )
    _assert_trusted_cleared(latest)
    assert latest["pose_reject_reason"] == "POSE_PROVIDER_UNSUPPORTED"


def test_provider_null_fail_closed() -> None:
    # provider=null 不是 legacy 消息：key 存在即进入新合同 → 拒绝
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    latest = _call_location(ingress, _location(str(uuid4()), provider=None))
    _assert_trusted_cleared(latest)
    assert latest["pose_reject_reason"] == "POSE_PROVIDER_UNSUPPORTED"


def test_provider_empty_string_fail_closed() -> None:
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    latest = _call_location(ingress, _location(str(uuid4()), provider=""))
    _assert_trusted_cleared(latest)
    assert latest["pose_reject_reason"] == "POSE_PROVIDER_UNSUPPORTED"


def test_unknown_provider_fail_closed() -> None:
    # 未知 Provider 即使带合法 stamp 也不得产生可信 canonical pose
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    latest = _call_location(
        ingress,
        _location(
            str(uuid4()),
            provider="gps_fix",
            ros_observed_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        ),
    )
    _assert_trusted_cleared(latest)
    assert latest["pose_reject_reason"] == "POSE_PROVIDER_UNSUPPORTED"


def test_valid_then_missing_stamp_not_live() -> None:
    # R1-POSE-01 核心断言：有效 pose LIVE 之后接 provider 缺 stamp 的消息，
    # 旧 pose 不得继续 LIVE（provenance/motion window 一并清除）。
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    now = datetime.now(UTC)
    first = _call_location(
        ingress,
        _location(
            boot,
            provider="amcl_pose",
            ros_observed_at=(now - timedelta(seconds=1)).isoformat(),
        ),
    )
    assert first["x"] == 28.854
    quality = pose_quality(
        _pose_robot(boot), first, "MATCH", now=now, stale_s=30.0
    )
    assert quality["state"] == "LIVE", quality
    assert quality["observed_at"] == first["pose_observed_at"]
    second = _call_location(ingress, _location(boot, provider="amcl_pose", seq=8))
    _assert_trusted_cleared(second)
    assert second["pose_reject_reason"] == "POSE_ROS_STAMP_MISSING"
    quality2 = pose_quality(
        _pose_robot(boot), second, "MATCH", now=now, stale_s=30.0
    )
    assert quality2["state"] != "LIVE", quality2
    assert quality2["state"] == "UNKNOWN", quality2


def test_reject_then_valid_recovers() -> None:
    # reject 之后新有效样本恢复可信投影，且残留 pose_reject_reason 被清除
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    boot = str(uuid4())
    _call_location(ingress, _location(boot, provider="amcl_pose"))
    ros_obs = datetime.now(UTC) - timedelta(seconds=1)
    latest = _call_location(
        ingress,
        _location(boot, provider="amcl_pose", ros_observed_at=ros_obs.isoformat(), seq=9),
    )
    assert latest["pose_observed_at"] == ros_obs.isoformat()
    assert latest["pose_provider"] == "amcl_pose"
    assert "pose_reject_reason" not in latest


def test_legacy_explicit_valid_stamp_used() -> None:
    # 无 provider key + 显式合法 stamp：仍采用 stamp（历史行为保持）
    ingress = _ingress()
    get_redis().delete("robot:R002:latest")
    ros_obs = datetime.now(UTC) - timedelta(seconds=1)
    latest = _call_location(ingress, _location(str(uuid4()), ros_observed_at=ros_obs.isoformat()))
    assert latest["pose_observed_at"] == ros_obs.isoformat()
    assert "pose_provider" not in latest


def test_schema_allows_provider_contract_edge_values() -> None:
    # provider=null/空串/none/未知值、ros_observed_at=null 必须穿过 1.3 schema 验证，
    # 由 ingress 合同 fail-closed（否则整包被 schema 丢弃，旧 pose 会残留 LIVE）。
    from services.protocol import validate_message

    base = {
        "schema_version": "1.3",
        "message_id": str(uuid4()),
        "type": "location",
        "vehicle_id": "R002",
        "boot_id": str(uuid4()),
        "timestamp": datetime.now(UTC).isoformat(),
        "seq": 1,
        "position": {"x": 1.0, "y": 2.0, "theta": 0.1},
        "site_code": "DEMO_PARKING",
        "map_code": "corp",
        "map_version": "r2-1",
        "map_checksum": "corp-checksum",
        "frame_id": "map",
        "localization_status": "OK",
    }
    for provider, stamp in [
        (None, None),
        ("none", None),
        ("", None),
        ("gps_fix", None),
        ("amcl_pose", None),
        ("amcl_pose", "not-a-time"),
    ]:
        msg = dict(base)
        msg["provider"] = provider
        msg["ros_observed_at"] = stamp
        validate_message(msg)  # must not raise

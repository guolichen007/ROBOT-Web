#!/usr/bin/env python3
"""WEB-HARDWARE-READY-02 Phase 1｜P0 Canonical Pose（车端 Edge，无 rospy 依赖）。

本机未安装 ROS：typed 消息回调不可运行，直接测试纯校验函数与父进程侧状态机。
覆盖（P-01..P-18 车端侧 + 负例矩阵）：
  Provider 显式选择：默认 none、非法回落 none、无自动抢占
  stamp：缺失 / 零 stamp / future / stale（delayed sample）
  frame：wrong frame 拒绝；odom frame 不冒充 map
  坐标：missing x/y、NaN/Inf 拒绝；missing yaw（无效 quaternion）拒绝
  quaternion：无效/非有限拒绝
  AMCL covariance：质量门 DEGRADED（收到消息不等于 OK）
  Cartographer：OK 但无独立 quality source（后端封顶 UNVERIFIED）
  state：seq rollback/duplicate 不刷新；provider session 切换清旧样本
  lifecycle：none 只收 placeholder；选中 Provider 独占；reject 清除旧 pose
  uplink：缺坐标/NaN/wrong frame 不发布；provenance 齐全；status 缺失=UNKNOWN

运行（两种方式等价）：
  python3 integration/ros1/vehicle-edge/tests/test_location_provider.py
  python -m pytest integration/ros1/vehicle-edge/tests/test_location_provider.py -q
"""
from __future__ import annotations

import importlib
import math
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

TESTS_DIR = Path(__file__).resolve().parent
SRC = TESTS_DIR.parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "bridge"))

from firebot_bridge.protocol import Protocol  # noqa: E402
from firebot_bridge.ros.lifecycle import RosChildManager  # noqa: E402
from firebot_bridge.ros_adapter import (  # noqa: E402
    PROVIDER_AMCL,
    PROVIDER_CARTOGRAPHER,
    PROVIDER_NONE,
    PROVIDER_PLACEHOLDER,
    validate_pose_sample,
)
from firebot_bridge.state import BridgeState  # noqa: E402
from firebot_bridge.uplink.location import make_location  # noqa: E402

NOW = time.time()
GOOD_STAMP = {"secs": int(NOW) - 1, "nsecs": 20000000}
GOOD_Q = {"x": 0.0, "y": 0.0, "z": 0.0749297, "w": 0.9971888}
GOOD_POS = {"x": 1.25, "y": 2.4, "z": 0.0}
BRIDGE_RECV = "2026-12-03T00:00:00+00:00"


def cfg(**over) -> dict:
    base = {
        "expected_frame": "map",
        "future_tolerance_s": 1.0,
        "max_age_s": 3.0,
        "amcl_xy_covariance_max": 0.25,
        "now": NOW,
    }
    base.update(over)
    return base


def raw(provider, **over) -> dict:
    """validate_pose_sample 输入形状（child 从 ROS msg 提取）。"""
    data = {
        "provider": provider,
        "frame_id": "map",
        "stamp": GOOD_STAMP,
        "seq": 101,
        "position": GOOD_POS,
        "orientation": GOOD_Q,
        "bridge_received_at": BRIDGE_RECV,
    }
    if provider == PROVIDER_AMCL:
        data["covariance_xy"] = 0.01
    data.update(over)
    return data


def canonical(provider, **over) -> dict:
    """validate_pose_sample 输出形状（canonical sample / 入 state）。"""
    data = {
        "provider": provider,
        "position": {"x": 1.25, "y": 2.4, "theta": 0.15},
        "frame_id": "map",
        "source_seq": 101,
        "ros_stamp_iso": "2026-12-03T00:00:00+00:00",
        "bridge_received_at": BRIDGE_RECV,
        "localization_status": "OK",
        "covariance_xy": 0.01,
    }
    data.update(over)
    return data


# ---- Provider 显式选择（P-01/P-04）----

def test_config_provider_default_none_and_invalid_fallback() -> None:
    import firebot_bridge.config as config_mod

    cases = (("", "none"), ("bogus", "none"), ("CART", "none"),
             ("amcl_pose", "amcl_pose"), ("cartographer_tracked_pose", "cartographer_tracked_pose"))
    for env_val, expect in cases:
        if env_val:
            os.environ["FIREBOT_LOCATION_PROVIDER"] = env_val
        else:
            os.environ.pop("FIREBOT_LOCATION_PROVIDER", None)
        config_mod = importlib.reload(config_mod)
        assert config_mod.Config.location_provider == expect, (
            env_val,
            config_mod.Config.location_provider,
        )
    os.environ.pop("FIREBOT_LOCATION_PROVIDER", None)
    importlib.reload(config_mod)


# ---- 负例矩阵（P-05..P-17）----

def test_pose_empty_and_missing_fields_rejected() -> None:
    out, reason = validate_pose_sample({}, cfg())
    assert out is None and reason == "MISSING_STAMP"
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, position={"y": 2.4}), cfg())
    assert out is None and reason == "MISSING_COORDINATE"
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, position={"x": 1.25}), cfg())
    assert out is None and reason == "MISSING_COORDINATE"
    # missing yaw：无有效 quaternion 即拒绝（不猜测朝向）
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, orientation=None), cfg())
    assert out is None and reason == "INVALID_QUATERNION"


def test_pose_nan_inf_rejected() -> None:
    for bad in (float("nan"), float("inf"), -float("inf")):
        out, reason = validate_pose_sample(
            raw(PROVIDER_AMCL, position={"x": bad, "y": 2.4}), cfg()
        )
        assert out is None and reason == "NON_FINITE_COORDINATE", bad
        out, reason = validate_pose_sample(
            raw(PROVIDER_AMCL, position={"x": 1.25, "y": bad}), cfg()
        )
        assert out is None and reason == "NON_FINITE_COORDINATE", bad


def test_pose_invalid_quaternion_rejected() -> None:
    for q in (
        {"x": 1.0, "y": 1.0, "z": 1.0, "w": 1.0},  # norm 2
        {"x": 0.0, "y": 0.0, "z": 0.0, "w": 0.0},  # norm 0
        {"x": float("nan"), "y": 0.0, "z": 0.0, "w": 1.0},  # 非有限
    ):
        out, reason = validate_pose_sample(raw(PROVIDER_AMCL, orientation=q), cfg())
        assert out is None and reason == "INVALID_QUATERNION", q


def test_pose_wrong_frame_rejected() -> None:
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, frame_id="odom"), cfg())
    assert out is None and reason == "WRONG_FRAME"
    out, reason = validate_pose_sample(raw(PROVIDER_CARTOGRAPHER, frame_id="base_link"), cfg())
    assert out is None and reason == "WRONG_FRAME"


def test_pose_stamp_validation() -> None:
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, stamp=None), cfg())
    assert out is None and reason == "MISSING_STAMP"
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, stamp={"secs": 0, "nsecs": 0}), cfg())
    assert out is None and reason == "MISSING_STAMP"
    out, reason = validate_pose_sample(
        raw(PROVIDER_AMCL, stamp={"secs": int(NOW) + 3600, "nsecs": 0}), cfg()
    )
    assert out is None and reason == "FUTURE_STAMP"
    # delayed sample：旧 stamp → 接受但 STALE（永不 LIVE）
    out, reason = validate_pose_sample(
        raw(PROVIDER_AMCL, stamp={"secs": int(NOW) - 120, "nsecs": 0}), cfg()
    )
    assert out is not None and reason is None
    assert out["localization_status"] == "STALE"


def test_amcl_covariance_quality_gate() -> None:
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, covariance_xy=0.01), cfg())
    assert out is not None and out["localization_status"] == "OK"
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, covariance_xy=0.9), cfg())
    assert out is not None and out["localization_status"] == "DEGRADED"
    # 收到消息不等于 OK：无 covariance 也 DEGRADED
    out, reason = validate_pose_sample(raw(PROVIDER_AMCL, covariance_xy=None), cfg())
    assert out is not None and out["localization_status"] == "DEGRADED"


def test_cartographer_ok_tagged_no_quality_source() -> None:
    out, reason = validate_pose_sample(raw(PROVIDER_CARTOGRAPHER), cfg())
    assert out is not None and reason is None
    assert out["provider"] == PROVIDER_CARTOGRAPHER
    assert out["localization_status"] == "OK"  # 后端按 provider 封顶 UNVERIFIED
    assert out.get("covariance_xy") is None
    assert out["frame_id"] == "map"
    assert out["source_seq"] == 101
    assert out["ros_stamp_iso"]
    assert out["bridge_received_at"] == BRIDGE_RECV
    assert math.isfinite(out["position"]["theta"])


# ---- state：seq / provider session（P-13/P-15）----

def test_state_seq_rollback_and_duplicate_rejected() -> None:
    state = BridgeState()
    s1 = canonical(PROVIDER_AMCL, source_seq=100)
    assert state.accept_location_sample(s1, "gen1:amcl_pose") is None
    assert state.accept_location_sample(s1, "gen1:amcl_pose") == "SEQ_REGRESSION"
    s0 = canonical(PROVIDER_AMCL, source_seq=90)
    assert state.accept_location_sample(s0, "gen1:amcl_pose") == "SEQ_REGRESSION"
    assert state.last_location is s1  # rollback 不刷新
    s2 = canonical(PROVIDER_AMCL, source_seq=101)
    assert state.accept_location_sample(s2, "gen1:amcl_pose") is None
    assert state.last_location is s2
    assert state.location_revision == 2


def test_state_provider_session_switch_clears_old() -> None:
    state = BridgeState()
    state.accept_location_sample(canonical(PROVIDER_AMCL, source_seq=1), "gen1:amcl_pose")
    assert state.last_location is not None
    s2 = canonical(PROVIDER_CARTOGRAPHER, source_seq=1)
    state.accept_location_sample(s2, "gen2:cartographer_tracked_pose")
    assert state.last_location is s2  # 切换后旧样本失效
    s3 = canonical(PROVIDER_CARTOGRAPHER, source_seq=2)
    state.accept_location_sample(s3, "gen2:cartographer_tracked_pose")
    assert state.last_location is s3


# ---- lifecycle：Provider 独占 + reject 清除（P-04/P-17）----

def _manager(provider: str) -> tuple[RosChildManager, BridgeState]:
    state = BridgeState()
    manager = RosChildManager(
        SimpleNamespace(location_provider=provider, location_enabled=True), state
    )
    return manager, state


def test_lifecycle_none_accepts_placeholder_only() -> None:
    manager, state = _manager(PROVIDER_NONE)
    s = canonical(PROVIDER_PLACEHOLDER, source_seq=1)
    manager._handle_event({"type": "location", "location": s})
    assert state.last_location is s
    typed = canonical(PROVIDER_AMCL, source_seq=2)
    manager._handle_event({"type": "location", "location": typed})
    assert state.last_location is s  # none 下 typed 样本被忽略


def test_lifecycle_selected_provider_exclusive() -> None:
    manager, state = _manager(PROVIDER_AMCL)
    placeholder = canonical(PROVIDER_PLACEHOLDER, source_seq=1)
    manager._handle_event({"type": "location", "location": placeholder})
    assert state.last_location is None  # 未选中源忽略
    typed = canonical(PROVIDER_AMCL, source_seq=2)
    manager._handle_event({"type": "location", "location": typed})
    assert state.last_location is typed
    carto = canonical(PROVIDER_CARTOGRAPHER, source_seq=3)
    manager._handle_event({"type": "location", "location": carto})
    assert state.last_location is typed  # 第二 Provider 不抢占、不清除


def test_lifecycle_reject_clears_old_pose() -> None:
    manager, state = _manager(PROVIDER_AMCL)
    typed = canonical(PROVIDER_AMCL, source_seq=2)
    manager._handle_event({"type": "location", "location": typed})
    assert state.last_location is typed
    manager._handle_event({"type": "location", "location": None, "reason": "WRONG_FRAME"})
    assert state.last_location is None  # invalid 不续命旧 LIVE
    assert make_location(Protocol("R002", "boot-1"), state, _config_fake()) is None


# ---- uplink：fail-closed 发布（P-08/P-07/P-18）----

def _config_fake(**over) -> SimpleNamespace:
    base = SimpleNamespace(
        location_enabled=True,
        site_code="SITE",
        map_code="corp",
        map_version="v1",
        map_checksum="checksum-12345678",
        pose_frame_id="map",
    )
    for key, value in over.items():
        setattr(base, key, value)
    return base


def test_uplink_missing_or_nonfinite_never_published() -> None:
    proto = Protocol("R002", "boot-1")
    config = _config_fake()
    state = BridgeState()
    assert make_location(proto, state, config) is None  # 无样本
    state.accept_location_sample(
        {"provider": PROVIDER_AMCL, "position": {"x": 1.0, "y": 2.0}, "frame_id": "map"},
        "gen1:amcl_pose",
    )
    assert make_location(proto, state, config) is None  # 缺 theta 不发布
    state.clear_location()
    state.accept_location_sample(
        {"provider": PROVIDER_AMCL,
         "position": {"x": float("nan"), "y": 2.0, "theta": 0.0}, "frame_id": "map"},
        "gen1:amcl_pose",
    )
    assert make_location(proto, state, config) is None  # NaN 不发布
    state.clear_location()
    state.accept_location_sample(
        {"provider": PROVIDER_AMCL, "position": {"x": 1.0, "y": 2.0, "theta": 0.0},
         "frame_id": "odom"},
        "gen1:amcl_pose",
    )
    assert make_location(proto, state, config) is None  # odom frame 不冒充 map


def test_uplink_disabled_returns_none() -> None:
    proto = Protocol("R002", "boot-1")
    state = BridgeState()
    state.accept_location_sample(canonical(PROVIDER_AMCL), "gen1:amcl_pose")
    assert make_location(proto, state, _config_fake(location_enabled=False)) is None


def test_uplink_provenance_fields() -> None:
    proto = Protocol("R002", "boot-1")
    state = BridgeState()
    state.accept_location_sample(canonical(PROVIDER_AMCL, source_seq=7), "gen1:amcl_pose")
    msg = make_location(proto, state, _config_fake())
    assert msg is not None
    assert msg["position"]["x"] == 1.25 and msg["position"]["y"] == 2.4
    assert msg["frame_id"] == "map"
    assert msg["provider"] == PROVIDER_AMCL
    assert msg["provider_session"] == "gen1:amcl_pose"
    assert msg["source_seq"] == 7
    assert msg["ros_observed_at"]
    assert msg["bridge_received_at"] == BRIDGE_RECV
    assert msg["localization_status"] == "OK"
    # envelope timestamp（bridge 发送时间）≠ ROS stamp：时间语义分离
    assert msg["timestamp"] != msg["ros_observed_at"]


def test_uplink_status_missing_is_unknown_not_ok() -> None:
    proto = Protocol("R002", "boot-1")
    s = canonical(PROVIDER_AMCL, source_seq=1)
    s.pop("localization_status")
    state = BridgeState()
    state.accept_location_sample(s, "gen1:amcl_pose")
    msg = make_location(proto, state, _config_fake())
    assert msg is not None and msg["localization_status"] == "UNKNOWN"


def main() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {fn.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"ERROR {fn.__name__}: {exc!r}")
    print(f"\nLOCATION_PROVIDER_TEST total={len(tests)} pass={len(tests) - failed} fail={failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""REPAIR-SIMULATION-R1 Phase 3｜ROS OccupancyGrid 回调修复（R1-ROS-01 / A3-01/A3-02）。

- Header 必须从 msg.header 读取（真实 nav_msgs/OccupancyGrid 的 msg.info 是
  MapMetaData，没有 header 字段）；Fake 形状对象直接调用纯转换/回调级函数。
- 转换逻辑为纯函数（无 ROS 环境可测）。
- 关键回调错误：限频日志（每秒最多一条），不静默吞掉、不杀死 adapter。

运行：
  python3 integration/ros1/vehicle-edge/tests/test_ros_typed_map.py
  python -m pytest integration/ros1/vehicle-edge/tests/test_ros_typed_map.py -q
"""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SRC = TESTS_DIR.parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "bridge"))

from firebot_bridge.ros_adapter import (  # noqa: E402
    _ThrottledLogger,
    _iso_utc,
    map_meta_sample_from_msg,
    occupancy_map_meta,
)

RECV = "2026-12-04T06:00:00+00:00"


class FakeStamp:
    def __init__(self, secs: int, nsecs: int) -> None:
        self.secs = secs
        self.nsecs = nsecs


class FakeHeader:
    def __init__(self, stamp: FakeStamp, frame_id: str, seq: int) -> None:
        self.stamp = stamp
        self.frame_id = frame_id
        self.seq = seq


class FakeMapMetaData:
    """nav_msgs/MapMetaData 形状：只有 resolution/width/height/origin，没有 header。"""

    def __init__(self, resolution: float, width: int, height: int) -> None:
        self.resolution = resolution
        self.width = width
        self.height = height
        self.origin = None


class FakeOccupancyGrid:
    """真实 nav_msgs/OccupancyGrid 形状：header 在消息顶层，info 是 MapMetaData。"""

    def __init__(self, header: FakeHeader, info: FakeMapMetaData) -> None:
        self.header = header
        self.info = info
        self.data = []


def _fake_grid() -> FakeOccupancyGrid:
    return FakeOccupancyGrid(
        FakeHeader(FakeStamp(1_733_280_123, 456_789), "map", 42),
        FakeMapMetaData(0.05, 640, 480),
    )


def test_occupancy_map_meta_reads_top_level_header() -> None:
    """R1-ROS-01 缺陷反例：msg.info 没有 header 字段，转换必须从 msg.header 读取。"""
    grid = _fake_grid()
    assert not hasattr(grid.info, "header"), "fixture 必须模拟真实 MapMetaData 形状"
    meta = occupancy_map_meta(grid)
    assert meta["header"]["stamp"]["secs"] == 1_733_280_123
    assert meta["header"]["stamp"]["nsecs"] == 456_789
    assert meta["header"]["frame_id"] == "map"
    assert meta["header"]["seq"] == 42
    assert meta["resolution"] == 0.05
    assert meta["width"] == 640
    assert meta["height"] == 480


def test_map_meta_sample_from_msg_full_shape() -> None:
    sample = map_meta_sample_from_msg(_fake_grid(), RECV)
    assert sample["channel"] == "map"
    assert sample["data"]["resolution"] == 0.05
    assert sample["data"]["width"] == 640
    assert sample["data"]["height"] == 480
    assert sample["seq"] == 42
    # ROS stamp（secs+nsecs）原样穿透为 source_stamp
    assert sample["source_stamp"] == _iso_utc(1_733_280_123 + 456_789 / 1e9)
    assert sample["received_at"] == RECV
    # 地图身份 checksum 来自配置、不从 topic 推断：frame_id 不进样本
    assert sample["frame_id"] is None


def test_malformed_map_message_raises_observable_error() -> None:
    """缺 header 的消息必须产生可观测错误（由回调捕获并限频日志），绝不静默吞掉。"""
    class BrokenGrid:
        info = FakeMapMetaData(0.05, 1, 1)

    try:
        occupancy_map_meta(BrokenGrid())
        raise AssertionError("缺 msg.header 必须抛错")
    except AttributeError:
        pass


def test_throttled_logger_rate_limited() -> None:
    """坏消息连续到达：同一回调每秒最多一条日志（防刷屏且可观测）。"""
    records: list[logging.LogRecord] = []

    class Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:  # noqa: A003
            records.append(record)

    logger = logging.getLogger("firebot_bridge.ros_adapter")
    handler = Handler()
    logger.addHandler(handler)
    try:
        throttled = _ThrottledLogger("map_typed")
        now = time.monotonic()
        original = time.monotonic
        try:
            time.monotonic = lambda: now  # 冻结时间：连续 3 条坏消息只记 1 条
            throttled(AttributeError("no header"))
            throttled(AttributeError("no header"))
            throttled(AttributeError("no header"))
            assert len(records) == 1, f"期望 1 条限频日志，实际 {len(records)}"
            assert "map_typed" in records[0].getMessage()
            time.monotonic = lambda: now + 1.5  # 1 秒后恢复
            throttled(AttributeError("no header"))
            assert len(records) == 2
        finally:
            time.monotonic = original
    finally:
        logger.removeHandler(handler)


def main() -> None:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {fn.__name__}: {exc!r}")
    print(f"\nROS_TYPED_MAP_TEST total={len(tests)} pass={len(tests) - failed} fail={failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()

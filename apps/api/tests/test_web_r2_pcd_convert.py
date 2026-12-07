"""R002-R11 B3｜PCD 转换 POC 测试：头检测/解析/过滤/候选/fail-closed 负例。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _tool():
    import sys

    spec = importlib.util.spec_from_file_location(
        "firebot_r2_pcd_convert", ROOT / "scripts/r2_pcd_convert.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["firebot_r2_pcd_convert"] = module  # dataclass 需要模块在 sys.modules
    spec.loader.exec_module(module)
    return module


TOOL = _tool()


def _ascii_pcd(lines: list[str], points: list[str]) -> bytes:
    header = [
        "VERSION 0.7",
        "FIELDS x y z intensity",
        "SIZE 4 4 4 4",
        "TYPE F F F F",
        "COUNT 1 1 1 1",
        "WIDTH 1",
        "HEIGHT 1",
        f"POINTS {len(points)}",
        "DATA ascii",
    ]
    return ("\n".join(header) + "\n" + "\n".join(points) + "\n").encode("ascii")


def test_detect_header_fields_and_modes() -> None:
    data = _ascii_pcd([], ["1.0 2.0 0.0 200"])
    h = TOOL.detect_pcd(data)
    assert h.data_mode == "ascii"
    assert [f.name for f in h.fields] == ["x", "y", "z", "intensity"]
    assert h.points == 1 and h.point_stride == 16
    # compressed 模式可检测但解析明确拒绝
    comp = data.replace(b"DATA ascii", b"DATA binary_compressed")
    assert TOOL.detect_pcd(comp).data_mode == "binary_compressed"
    with pytest.raises(TOOL.PcdError, match="PCD_COMPRESSED_UNSUPPORTED"):
        TOOL.parse_pcd(comp)
    # 负例：空 / 截断 / 未知字段类型 / 尺寸不符 / 字段定义错位
    with pytest.raises(TOOL.PcdError):
        TOOL.detect_pcd(b"")
    with pytest.raises(TOOL.PcdError, match="PCD_FIELD_TYPE_UNSUPPORTED"):
        TOOL.detect_pcd(
            b"FIELDS x\nSIZE 4\nTYPE Q\nCOUNT 1\nWIDTH 1\nHEIGHT 1\nPOINTS 1\nDATA ascii\n"
        )
    with pytest.raises(TOOL.PcdError):
        TOOL.detect_pcd(
            b"FIELDS x y\nSIZE 4\nTYPE F\nCOUNT 1\nWIDTH 1\nHEIGHT 1\nPOINTS 1\nDATA ascii\n"
        )


def test_parse_ascii_and_nan_filter() -> None:
    data = _ascii_pcd([], ["1.0 2.0 0.0 200", "nan nan 0.1 200", "3.0 4.0 0.2 180"])
    h, pts = TOOL.parse_pcd(data)
    assert len(pts) == 3
    _, finite = TOOL.parse_pcd(data, include_finite_only=True)
    assert len(finite) == 2


def test_parse_binary_roundtrip_and_truncation() -> None:
    import struct

    header = (
        "VERSION 0.7\nFIELDS x y\nSIZE 4 4\nTYPE F F\nCOUNT 1 1\nWIDTH 1\nHEIGHT 1\n"
        "POINTS 2\nDATA binary\n"
    ).encode("ascii")
    body = struct.pack("<ff", 1.5, -2.5) + struct.pack("<ff", 3.0, 4.0)
    h, pts = TOOL.parse_pcd(header + body)
    assert len(pts) == 2
    assert pts[0][0] == 1.5 and pts[1][1] == 4.0
    with pytest.raises(TOOL.PcdError, match="PCD_BINARY_TRUNCATED"):
        TOOL.parse_pcd(header + body[:6])


def test_filter_height_band_and_ground_removal() -> None:
    pts = [f"{i} 0 {i / 100:.2f} 10" for i in range(6)]  # 地面 6 点 z=0.00..0.05
    pts += [f"{6 + i} 0 {1.0 + i / 4:.2f} 200" for i in range(5)]  # 线 5 点 z 1.0..2.0
    pts.append("20 0 nan 10")  # NaN 点
    data = _ascii_pcd([], pts)
    h, all_pts = TOOL.parse_pcd(data)
    kept, warnings = TOOL.filter_points(h, all_pts, z_min=None, z_max=None, ground_ratio=0.5)
    # NaN 剔除；地面（最低 50% 高度的点）移除 → 仅剩 5 个线点
    assert len(kept) == 5
    assert any("NON_FINITE_POINT_DROPPED" in w for w in warnings)
    kept2, _ = TOOL.filter_points(h, all_pts, z_min=1.0, z_max=1.6, ground_ratio=0.0)
    assert len(kept2) == 3


def test_selftest_full_pipeline_and_candidate_status() -> None:
    """合成 fixture 全链路：候选恒 CANDIDATE、报告输入 SHA 对拍、输出文件齐备。"""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="r2-b3-test-") as tmp:
        fixture = Path(tmp) / "sample.pcd"
        TOOL.gen_fixture(fixture)
        out = Path(tmp) / "out"
        rc = TOOL.run_convert(
            fixture,
            out,
            type(
                "A",
                (),
                {
                    "z_min": None,
                    "z_max": None,
                    "ground_ratio": 0.1,
                    "grid_size": 128,
                    "intensity_min": 180,
                    "min_area": 8,
                },
            )(),
        )
        assert rc == 0
        report = json.loads((out / "conversion-report.json").read_text(encoding="utf-8"))
        assert report["input"]["sha256"] == hashlib.sha256(fixture.read_bytes()).hexdigest()
        assert report["candidates"]["count"] >= 2
        assert report["candidates"]["review_status"] == "CANDIDATE"
        cand = json.loads((out / "sample-candidates.json").read_text(encoding="utf-8"))
        assert cand["review_status"] == "CANDIDATE"
        assert all(c["review_status"] == "CANDIDATE" for c in cand["candidates"])
        assert (out / "sample-viz.png").stat().st_size > 500


def test_tool_has_no_db_imports() -> None:
    """候选绝不进入正式车位表：工具源码不导入任何 app/db 模块（结构断言）。"""
    src = (ROOT / "scripts/r2_pcd_convert.py").read_text(encoding="utf-8")
    assert "app.db" not in src
    assert "SceneParkingSlot" not in src
    assert "import app" not in src

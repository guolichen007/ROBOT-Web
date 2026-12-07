#!/usr/bin/env python3
"""R002-R11 B3｜PCD 地图转换 POC（离线预处理、可视化与车位候选提取）。

范围与局限（任务书 §8.3-8.4）：
- 纯标准库解析 + Pillow 可视化（项目既有依赖；不为 POC 引入大型平台）。
- 支持 ASCII 与 binary PCD；binary_compressed 仅**检测**数据模式并明确拒绝解析
  （PCD_COMPRESSED_UNSUPPORTED，fail-closed，不伪造结果）。
- 候选车位只写入独立 candidate 结果（review_status="CANDIDATE"），绝不进入正式车位表
  （本工具不导入任何 app/db 模块）；不自动发布导航地图。
- intensity 阈值/线段拟合只是启发式候选；无 intensity 或几何证据不足时
  明确输出 NEEDS_MANUAL_LABELING，绝不编造车位。
- 原始 PCD 只读，绝不覆盖；输入 SHA256 记录于报告。

用法：
  python scripts/r2_pcd_convert.py convert <input.pcd> --out <dir> [选项]
  python scripts/r2_pcd_convert.py --selftest          # 合成 fixture 全链路自检
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError:  # 无 Pillow 时仅解析可用，可视化/候选明确报错
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]

FIELD_SIZES = {"F": 4, "I": 4, "U": 4, "F4": 4, "F8": 8, "I4": 4, "U4": 4}
FIELD_CODES = {"F": "f", "F4": "f", "F8": "d", "I": "i", "I4": "i", "U": "I", "U4": "I"}

SCHEMA = "firebot.pcd-candidates"
SCHEMA_VERSION = 1


class PcdError(Exception):
    pass


@dataclass
class PcdField:
    name: str
    type: str
    size: int
    count: int


@dataclass
class PcdHeader:
    version: str
    fields: list[PcdField]
    points: int
    width: int
    height: int
    data_mode: str  # ascii | binary | binary_compressed
    viewpoint: str

    @property
    def point_stride(self) -> int:
        return sum(f.size * f.count for f in self.fields)

    def field_index(self, name: str) -> int:
        for i, f in enumerate(self.fields):
            if f.name == name:
                return i
        return -1


def detect_pcd(data: bytes) -> PcdHeader:
    """只读检测 PCD header/fields/point count/数据模式（ascii/binary/binary_compressed）。"""
    pos = data.find(b"\nDATA ")
    if pos < 0:
        raise PcdError("PCD_HEADER_INCOMPLETE")
    end = data.find(b"\n", pos + 6)
    text = data[: end if end >= 0 else len(data)].decode("ascii", "replace")
    header: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0].upper() in {
            "VERSION",
            "FIELDS",
            "SIZE",
            "TYPE",
            "COUNT",
            "WIDTH",
            "HEIGHT",
            "VIEWPOINT",
            "POINTS",
            "DATA",
        }:
            header[parts[0].upper()] = parts[1].strip()
    if "DATA" not in header or header["DATA"] not in ("ascii", "binary", "binary_compressed"):
        raise PcdError("PCD_DATA_MODE_UNKNOWN")
    fields_raw = header.get("FIELDS", "").split()
    sizes = header.get("SIZE", "").split()
    types = header.get("TYPE", "").split()
    counts = header.get("COUNT", "").split()
    if not fields_raw:
        raise PcdError("PCD_FIELDS_MISSING")
    if not (len(sizes) == len(types) == len(fields_raw)):
        raise PcdError("PCD_FIELD_DEFINITIONS_MISALIGNED")
    fields: list[PcdField] = []
    for i, name in enumerate(fields_raw):
        ftype = types[i]
        if ftype not in FIELD_CODES:
            raise PcdError(f"PCD_FIELD_TYPE_UNSUPPORTED:{ftype}")
        size = int(sizes[i])
        count = int(counts[i]) if i < len(counts) and counts[i] else 1
        if size != FIELD_SIZES.get(ftype, -1) * (1 if ftype != "F8" else 2):
            # F8 尺寸 8 单独校验；其余按字段类型标准尺寸
            if not (ftype == "F8" and size == 8):
                raise PcdError(f"PCD_FIELD_SIZE_MISMATCH:{name}")
        if count < 1:
            raise PcdError(f"PCD_FIELD_COUNT_INVALID:{name}")
        fields.append(PcdField(name=name, type=ftype, size=size, count=count))
    try:
        points = int(header.get("POINTS", "0"))
    except ValueError:
        raise PcdError("PCD_POINTS_INVALID") from None
    if points < 0:
        raise PcdError("PCD_POINTS_INVALID")
    width = int(header.get("WIDTH", str(points)) or points)
    height = int(header.get("HEIGHT", "1") or 1)
    return PcdHeader(
        version=header.get("VERSION", ""),
        fields=fields,
        points=points,
        width=width,
        height=height,
        data_mode=header["DATA"],
        viewpoint=header.get("VIEWPOINT", ""),
    )


def _split_ascii_line(line: str, fields: list[PcdField]) -> list[float]:
    tokens = line.split()
    values: list[float] = []
    idx = 0
    for f in fields:
        for _ in range(f.count):
            try:
                values.append(float(tokens[idx]))
            except (IndexError, ValueError):
                raise PcdError("PCD_ASCII_VALUE_INVALID") from None
            idx += 1
    return values


def parse_pcd(
    data: bytes, include_finite_only: bool = False
) -> tuple[PcdHeader, list[list[float]]]:
    """解析 ASCII/binary PCD；binary_compressed 明确拒绝。原始字节只读。"""
    header = detect_pcd(data)
    body_start = data.index(b"DATA ")
    line_end = data.find(b"\n", body_start)
    if line_end < 0:
        raise PcdError("PCD_HEADER_INCOMPLETE")
    body_start = line_end + 1
    while body_start < len(data) and data[body_start : body_start + 1] in (b"\n", b"\r"):
        body_start += 1
    body = data[body_start:]
    expected = header.points * header.point_stride
    points: list[list[float]] = []
    if header.data_mode == "ascii":
        text = body.decode("ascii", "replace")
        raw_points: list[list[float]] = []
        for line in text.splitlines():
            if not line.strip():
                continue
            raw_points.append(_split_ascii_line(line, header.fields))
        if len(raw_points) < header.points:
            raise PcdError(f"PCD_ASCII_TRUNCATED:{len(raw_points)}/{header.points}")
        if include_finite_only:
            points = [v for v in raw_points if all(math.isfinite(x) for x in v)]
        else:
            points = raw_points
    elif header.data_mode == "binary":
        if len(body) < expected:
            raise PcdError(f"PCD_BINARY_TRUNCATED:{len(body)}/{expected}")
        fmt = "<" + "".join(FIELD_CODES[f.type] * f.count for f in header.fields)
        stride = struct.calcsize(fmt)
        for i in range(header.points):
            raw = body[i * stride : (i + 1) * stride]
            if len(raw) < stride:
                raise PcdError("PCD_BINARY_TRUNCATED")
            values = list(struct.unpack(fmt, raw))
            if not include_finite_only or all(math.isfinite(v) for v in values):
                points.append(values)
    else:
        raise PcdError("PCD_COMPRESSED_UNSUPPORTED")
    return header, points


def xyz_indexes(header: PcdHeader) -> tuple[int, int, int] | None:
    ix = header.field_index("x")
    iy = header.field_index("y")
    iz = header.field_index("z")
    if ix < 0 or iy < 0 or iz < 0:
        return None
    return ix, iy, iz


def intensity_index(header: PcdHeader) -> int:
    return header.field_index("intensity")


def filter_points(
    header: PcdHeader,
    points: list[list[float]],
    z_min: float | None,
    z_max: float | None,
    ground_ratio: float,
) -> tuple[list[list[float]], list[str]]:
    """NaN/Inf 过滤（解析期已可剔除）+ 高度带 + 地面启发式移除。返回过滤后点与告警。"""
    warnings: list[str] = []
    xyz = xyz_indexes(header)
    if xyz is None:
        raise PcdError("PCD_XYZ_FIELDS_MISSING")
    ix, iy, iz = xyz
    kept: list[list[float]] = []
    for p in points:
        if not all(math.isfinite(p[j]) for j in (ix, iy, iz)):
            warnings.append("NON_FINITE_POINT_DROPPED")
            continue
        if z_min is not None and p[iz] < z_min:
            continue
        if z_max is not None and p[iz] > z_max:
            continue
        kept.append(p)
    if ground_ratio > 0 and len(kept) > 10:
        zs = sorted(p[iz] for p in kept)
        cut = zs[max(0, min(len(zs) - 1, int(len(zs) * ground_ratio)))]
        kept = [p for p in kept if p[iz] > cut]
        warnings.append(f"GROUND_REMOVED:ratio={ground_ratio}")
    return kept, warnings


def project_2d(
    header: PcdHeader,
    points: list[list[float]],
    grid_size: int,
) -> tuple[Image.Image, Image.Image]:
    """2D 投影：occupancy 位图 + intensity 位图（Pillow L）。"""
    if Image is None:
        raise PcdError("PILLOW_REQUIRED_FOR_PROJECTION")
    xyz = xyz_indexes(header)
    assert xyz is not None
    ix, iy, iz = xyz
    iint = intensity_index(header)
    xs = [p[ix] for p in points]
    ys = [p[iy] for p in points]
    if not xs:
        raise PcdError("PCD_EMPTY_AFTER_FILTER")
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if x1 <= x0 or y1 <= y0:
        raise PcdError("PCD_ZERO_EXTENT")
    occ = Image.new("L", (grid_size, grid_size), 0)
    inten = Image.new("L", (grid_size, grid_size), 0)
    for p in points:
        u = int((p[ix] - x0) / (x1 - x0) * (grid_size - 1))
        v = int((1.0 - (p[iy] - y0) / (y1 - y0)) * (grid_size - 1))
        occ.putpixel((u, v), 255)
        if iint >= 0:
            raw = p[iint]
            if math.isfinite(raw):
                inten.putpixel((u, v), max(0, min(255, int(raw))))
    return occ, inten


def candidate_slots(
    inten: Image.Image,
    occ: Image.Image,
    intensity_min: int,
    min_area: int,
) -> tuple[list[dict], list[str]]:
    """intensity 阈值 + 连通域 → 轴对齐矩形候选（启发式，恒 CANDIDATE）。"""
    warnings: list[str] = []
    if Image is None:
        raise PcdError("PILLOW_REQUIRED_FOR_CANDIDATES")
    w, h = inten.size
    mask = [[inten.getpixel((u, v)) >= intensity_min for u in range(w)] for v in range(h)]
    # 1 格膨胀：投影后的离散点可能不邻接（采样密度/抖动），先膨胀再连通域
    dilated = [[False] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            if mask[y][x]:
                for nx, ny in ((x, y), (x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if 0 <= nx < w and 0 <= ny < h:
                        dilated[ny][nx] = True
    mask = dilated
    seen = [[False] * w for _ in range(h)]
    candidates: list[dict] = []
    for y in range(h):
        for x in range(w):
            if not mask[y][x] or seen[y][x]:
                continue
            # BFS 连通域
            stack = [(x, y)]
            seen[y][x] = True
            cells: list[tuple[int, int]] = []
            while stack:
                cx, cy = stack.pop()
                cells.append((cx, cy))
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < w and 0 <= ny < h and mask[ny][nx] and not seen[ny][nx]:
                        seen[ny][nx] = True
                        stack.append((nx, ny))
            if len(cells) < min_area:
                continue
            u0 = min(c[0] for c in cells)
            u1 = max(c[0] for c in cells)
            v0 = min(c[1] for c in cells)
            v1 = max(c[1] for c in cells)
            # 覆盖度 = 域内高 intensity 像元占比；长宽比启发式（停车线细长）
            area = (u1 - u0 + 1) * (v1 - v0 + 1)
            coverage = len(cells) / area
            aspect = max(u1 - u0 + 1, v1 - v0 + 1) / max(1, min(u1 - u0 + 1, v1 - v0 + 1))
            confidence = round(coverage * (0.5 + min(aspect, 4) / 8), 2)
            candidates.append(
                {
                    "candidate_id": f"C-{len(candidates) + 1:03d}",
                    "bounds_grid": [u0, v0, u1, v1],
                    "coverage": round(coverage, 2),
                    "aspect": aspect,
                    "confidence": confidence,
                    "review_status": "CANDIDATE",
                    "source": "INTENSITY_CONNECTED_REGION",
                }
            )
    if not candidates:
        warnings.append("NEEDS_MANUAL_LABELING:no_intensity_regions")
    return candidates, warnings


def visualization(occ: Image.Image, inten: Image.Image, candidates: list[dict]) -> Image.Image:
    """分层可视化：occupancy 底图 + intensity 灰度叠加 + 候选框。"""
    if Image is None or ImageDraw is None:
        raise PcdError("PILLOW_REQUIRED_FOR_VIZ")
    base = Image.new("RGB", occ.size, (16, 20, 28))  # noqa: E501
    merged = Image.blend(
        Image.merge("RGB", (occ, occ, occ)),
        Image.merge("RGB", (inten, inten, inten)),
        0.5,
    )
    base.paste(merged, (0, 0))
    draw = ImageDraw.Draw(base)
    for c in candidates:
        u0, v0, u1, v1 = c["bounds_grid"]
        draw.rectangle([u0, v0, u1, v1], outline=(255, 80, 60), width=2)
    return base


def conversion_report(
    input_path: Path,
    input_sha: str,
    header: PcdHeader,
    kept: int,
    raw_points: int,
    filters: dict,
    warnings: list[str],
    candidates: list[dict],
    out_files: dict[str, str],
) -> dict:
    xyz = xyz_indexes(header)
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "input": {
            "path": input_path.name,
            "sha256": input_sha,
            "type": "PCD",
            "data_mode": header.data_mode,
            "fields": [f.name for f in header.fields],
            "point_count": header.points,
        },
        "coords": {"has_xyz": xyz is not None, "has_intensity": intensity_index(header) >= 0},
        "filters": filters,
        "points": {"raw": raw_points, "kept": kept},
        "candidates": {"count": len(candidates), "review_status": "CANDIDATE"},
        "warnings": warnings,
        "outputs": out_files,
    }


def run_convert(input_path: Path, out_dir: Path, args: argparse.Namespace) -> int:
    data = input_path.read_bytes()
    input_sha = hashlib.sha256(data).hexdigest()
    header = detect_pcd(data)
    if header.data_mode == "binary_compressed":
        print(f"PCD_COMPRESSED_UNSUPPORTED: {input_path.name}（仅检测数据模式，不解析）")
        return 2
    _, raw = parse_pcd(data, include_finite_only=False)
    kept, warnings = filter_points(header, raw, args.z_min, args.z_max, args.ground_ratio)
    occ, inten = project_2d(header, kept, args.grid_size)
    candidates, cwarn = candidate_slots(inten, occ, args.intensity_min, args.min_area)
    warnings.extend(cwarn)
    out_dir.mkdir(parents=True, exist_ok=True)
    viz = visualization(occ, inten, candidates)
    viz_path = out_dir / f"{input_path.stem}-viz.png"
    viz.save(viz_path)
    candidates_path = out_dir / f"{input_path.stem}-candidates.json"
    candidates_path.write_text(
        json.dumps(
            {
                "schema": SCHEMA,
                "schema_version": SCHEMA_VERSION,
                "input_sha256": input_sha,
                "review_status": "CANDIDATE",
                "candidates": candidates,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    out_files: dict[str, str] = {}
    for name, p in (("visualization", viz_path), ("candidates", candidates_path)):
        out_files[name] = {
            "file": p.name,
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        }
    report = conversion_report(
        input_path,
        input_sha,
        header,
        len(kept),
        len(raw),
        {
            "z_min": args.z_min,
            "z_max": args.z_max,
            "ground_ratio": args.ground_ratio,
            "grid_size": args.grid_size,
            "intensity_min": args.intensity_min,
        },
        warnings,
        candidates,
        out_files,
    )
    report_path = out_dir / "conversion-report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"report={report_path}")
    print(f"candidates={len(candidates)} warnings={len(warnings)} input_sha={input_sha[:12]}…")
    return 0


def gen_fixture(out_path: Path) -> None:
    """合成样例 fixture（确定性随机，非真实场地数据）：两排停车线 + 噪声 + NaN 点。"""
    rng = random.Random(42)
    lines: list[str] = [
        "VERSION 0.7",
        "FIELDS x y z intensity",
        "SIZE 4 4 4 4",
        "TYPE F F F F",
        "COUNT 1 1 1 1",
        "WIDTH 1",
        "HEIGHT 1",
        "VIEWPOINT 0 0 0 1 0 0 0",
        "POINTS 0",
        "DATA ascii",
    ]
    rows: list[str] = []
    point_count = 0
    for row_y in (0.0, 4.0):
        for slot_x in (0.0, 6.0, 12.0, 18.0, 24.0):
            # 每个车位两条长线 + 一条横线（intensity 高）
            for k in range(40):
                x = slot_x + (0.0 if k < 20 else 2.5) + rng.uniform(-0.03, 0.03)
                y = row_y + (k % 20) * 0.1 + rng.uniform(-0.02, 0.02)
                rows.append(f"{x:.3f} {y:.3f} 0.10 {220 + rng.randint(-15, 15)}")
                point_count += 1
            for k in range(24):
                x = slot_x + k * 0.105 + rng.uniform(-0.03, 0.03)
                y = row_y + 2.0 + rng.uniform(-0.02, 0.02)
                rows.append(f"{x:.3f} {y:.3f} 0.10 {220 + rng.randint(-15, 15)}")
                point_count += 1
    # 地面噪声（低 intensity）
    for _ in range(600):
        rows.append(
            f"{rng.uniform(-2, 28):.3f} {rng.uniform(-2, 7):.3f}"
            f" {rng.uniform(-0.05, 0.05):.3f} {rng.randint(0, 40)}"
        )
        point_count += 1
    # NaN 点（过滤负例）
    rows.append("nan nan 0.1 200")
    point_count += 1
    lines[8] = f"POINTS {point_count}"
    out_path.write_text("\n".join(lines) + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    print(f"fixture={out_path} points={point_count}")


def selftest(tmp: Path) -> int:
    fixture = tmp / "parking_sample.pcd"
    gen_fixture(fixture)
    out = tmp / "out"
    rc = run_convert(
        fixture,
        out,
        argparse.Namespace(
            z_min=None, z_max=None, ground_ratio=0.1, grid_size=256, intensity_min=180, min_area=12
        ),
    )
    if rc != 0:
        return rc
    report = json.loads((out / "conversion-report.json").read_text(encoding="utf-8"))
    assert report["input"]["sha256"] == hashlib.sha256(fixture.read_bytes()).hexdigest()
    assert report["candidates"]["count"] >= 4, "合成两排停车线应产生 >=4 个候选"
    assert report["candidates"]["review_status"] == "CANDIDATE"
    candidates = json.loads((out / "parking_sample-candidates.json").read_text(encoding="utf-8"))
    assert all(c["review_status"] == "CANDIDATE" for c in candidates["candidates"])
    viz = out / "parking_sample-viz.png"
    assert viz.exists() and viz.stat().st_size > 1000
    # 负例：空文件 fail-closed；完整头但缺体（截断）在 parse 阶段拒绝
    try:
        detect_pcd(b"")
        raise AssertionError("空 PCD 未被拒绝")
    except PcdError:
        pass
    truncated = (
        b"VERSION 0.7\nFIELDS x\nSIZE 4\nTYPE F\nCOUNT 1\nWIDTH 1\nHEIGHT 1\n"
        b"POINTS 2\nDATA ascii\n1.0\n"
    )
    try:
        parse_pcd(truncated)
        raise AssertionError("截断 PCD 未被拒绝")
    except PcdError:
        pass
    try:
        detect_pcd(
            b"VERSION 0.7\nFIELDS x\nSIZE 4\nTYPE Q\nCOUNT 1\n"
            b"WIDTH 1\nHEIGHT 1\nPOINTS 1\nDATA ascii\n"
        )
        raise AssertionError("未知字段类型未被拒绝")
    except PcdError:
        pass
    compressed = (
        b"VERSION 0.7\nFIELDS x\nSIZE 4\nTYPE F\nCOUNT 1\n"
        b"WIDTH 1\nHEIGHT 1\nPOINTS 1\nDATA binary_compressed\n"
    )
    assert detect_pcd(compressed).data_mode == "binary_compressed"
    print("SELFTEST PASS")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="R002-R11 B3 PCD 转换 POC")
    sub = parser.add_subparsers(dest="cmd")
    conv = sub.add_parser("convert")
    conv.add_argument("input", type=Path)
    conv.add_argument("--out", type=Path, required=True)
    conv.add_argument("--z-min", type=float, default=None)
    conv.add_argument("--z-max", type=float, default=None)
    conv.add_argument("--ground-ratio", type=float, default=0.0)
    conv.add_argument("--grid-size", type=int, default=256)
    conv.add_argument("--intensity-min", type=int, default=180)
    conv.add_argument("--min-area", type=int, default=12)
    sub.add_parser("selftest")
    args = parser.parse_args()
    if args.cmd == "selftest":
        import tempfile

        with tempfile.TemporaryDirectory(prefix="r2-b3-pcd-") as tmp:
            return selftest(Path(tmp))
    if args.cmd == "convert":
        return run_convert(args.input, args.out, args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())

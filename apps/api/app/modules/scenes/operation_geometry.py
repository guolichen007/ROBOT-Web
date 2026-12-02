"""R002 DAY06-A6 §A1 — 1 m 右侧作业停车姿态纯几何（服务端，advisory 预检）。

与前端 apps/web/src/lib/operation-geometry.ts 保持同名公式（同一 SIM fixture 对拍）。
坐标系按任务书：f=(cos yaw, sin yaw) 车前向，r=(sin yaw, −cos yaw) 右侧向；
局部 +x=前、+y=右，世界 = p + lx·f + ly·r。

只做计算与建议性检查（advisory）：不写库、不下行、不判定“可安全展开”。
measured / minimum_verified 一律 None，直到现场实测证据进入。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

from services.contracts_v21 import (
    OPERATION_BOUNDARY_PARALLEL_TOL_RAD,
    OPERATION_DOOR_DEPTH_M,
    OPERATION_NOMINAL_GAP_M,
    OPERATION_PLANNING_XY_TOLERANCE_M,
    OPERATION_PLANNING_YAW_TOLERANCE_RAD,
    OPERATION_VEHICLE_LENGTH_M,
    OPERATION_VEHICLE_WIDTH_M,
)

Point = tuple[float, float]
EPS = 1e-9
MAX_SAMPLES = 250_000


def forward(yaw: float) -> Point:
    return (math.cos(yaw), math.sin(yaw))


def right(yaw: float) -> Point:
    return (math.sin(yaw), -math.cos(yaw))


def vehicle_corners(
    x: float,
    y: float,
    yaw: float,
    length: float = OPERATION_VEHICLE_LENGTH_M,
    width: float = OPERATION_VEHICLE_WIDTH_M,
) -> list[Point]:
    """车体四角（局部 +x=前、+y=右）经刚体变换到 map 系；顺序 [前左, 前右, 后右, 后左]."""
    c, s = math.cos(yaw), math.sin(yaw)
    out: list[Point] = []
    for lx, ly in (
        (length / 2, -width / 2),
        (length / 2, width / 2),
        (-length / 2, width / 2),
        (-length / 2, -width / 2),
    ):
        out.append((x + lx * c + ly * s, y + lx * s - ly * c))
    return out


def door_band_corners(
    x: float,
    y: float,
    yaw: float,
    depth: float = OPERATION_DOOR_DEPTH_M,
    length: float = OPERATION_VEHICLE_LENGTH_M,
    width: float = OPERATION_VEHICLE_WIDTH_M,
) -> list[Point]:
    """门帘展开候选带：右侧长边整条外移 depth（实际沿车长范围未提供 → 保守整边预览，CANDIDATE）。"""
    rx, ry = right(yaw)
    _fl, fr, rr, _rl = vehicle_corners(x, y, yaw, length, width)
    return [
        fr,
        (fr[0] + depth * rx, fr[1] + depth * ry),
        (rr[0] + depth * rx, rr[1] + depth * ry),
        rr,
    ]


def lateral_envelope_extra_m(yaw_error_abs_rad: float) -> float | None:
    """平行边界横向额外包络：1.5·sin(a) + 0.75·cos(a) − 0.75；仅 a ≤ 20° 有效，否则 None."""
    if not math.isfinite(yaw_error_abs_rad) or yaw_error_abs_rad < 0:
        return None
    if yaw_error_abs_rad > OPERATION_BOUNDARY_PARALLEL_TOL_RAD:
        return None
    a = yaw_error_abs_rad
    return (
        OPERATION_VEHICLE_LENGTH_M / 2 * math.sin(a)
        + OPERATION_VEHICLE_WIDTH_M / 2 * math.cos(a)
        - OPERATION_VEHICLE_WIDTH_M / 2
    )


def gap_budget(yaw_error_abs_rad: float = OPERATION_PLANNING_YAW_TOLERANCE_RAD) -> dict[str, Any]:
    extra = lateral_envelope_extra_m(yaw_error_abs_rad)
    return {
        "nominal_gap_m": OPERATION_NOMINAL_GAP_M,
        "door_depth_m": OPERATION_DOOR_DEPTH_M,
        "planning_xy_tolerance_m": OPERATION_PLANNING_XY_TOLERANCE_M,
        "planning_yaw_tolerance_rad": OPERATION_PLANNING_YAW_TOLERANCE_RAD,
        "lateral_envelope_extra_m": extra,
        "remaining_nominal_m": (
            None
            if extra is None
            else OPERATION_NOMINAL_GAP_M
            - OPERATION_DOOR_DEPTH_M
            - OPERATION_PLANNING_XY_TOLERANCE_M
            - extra
        ),
    }


def _cross(ax: float, ay: float, bx: float, by: float) -> float:
    return ax * by - ay * bx


def segments_intersect(p1: Point, p2: Point, p3: Point, p4: Point) -> bool:
    o1 = _cross(p2[0] - p1[0], p2[1] - p1[1], p3[0] - p1[0], p3[1] - p1[1])
    o2 = _cross(p2[0] - p1[0], p2[1] - p1[1], p4[0] - p1[0], p4[1] - p1[1])
    o3 = _cross(p4[0] - p3[0], p4[1] - p3[1], p1[0] - p3[0], p1[1] - p3[1])
    o4 = _cross(p4[0] - p3[0], p4[1] - p3[1], p2[0] - p3[0], p2[1] - p3[1])
    if o1 * o2 < -EPS and o3 * o4 < -EPS:
        return True
    if abs(o1) <= EPS and abs(o2) <= EPS:
        abx, aby = p2[0] - p1[0], p2[1] - p1[1]
        len2 = abx * abx + aby * aby
        tc = ((p3[0] - p1[0]) * abx + (p3[1] - p1[1]) * aby) / len2 if len2 > 0 else 0.0
        td = ((p4[0] - p1[0]) * abx + (p4[1] - p1[1]) * aby) / len2 if len2 > 0 else 0.0
        if max(0.0, min(tc, td)) < min(1.0, max(tc, td)) - EPS:
            return True
    return False


def point_in_polygon(p: Point, poly: Sequence[Point]) -> bool:
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        a, b = poly[i], poly[j]
        if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (
            b[1] - a[1]
        ) + a[0]:
            inside = not inside
        j = i
    return inside


def polygons_intersect(a: Sequence[Point], b: Sequence[Point]) -> bool:
    n, m = len(a), len(b)
    for i in range(n):
        for j in range(m):
            if segments_intersect(a[i], a[(i + 1) % n], b[j], b[(j + 1) % m]):
                return True
    return any(point_in_polygon(p, b) for p in a) or any(point_in_polygon(p, a) for p in b)


def unsigned_angle_between(d1: Point, d2: Point) -> float:
    dot = max(-1.0, min(1.0, d1[0] * d2[0] + d1[1] * d2[1]))
    a = math.acos(abs(dot))
    return math.pi - a if a > math.pi / 2 else a


def boundary_relation(
    x: float, y: float, yaw: float, slot_polygon: Sequence[Point] | None
) -> dict[str, Any]:
    """从车位各边确定“该姿态面对的边界”：与车头夹角 ≤20° 且在右侧的边中，
    取右外缘中点到边中点沿 r 的距离最小者（并列取最小序号，重登一致）。"""
    if not slot_polygon:
        return {
            "gap": None,
            "edge_index": None,
            "code": "OPERATION_NO_BOUNDARY",
            "detail": "未关联车位边界",
        }
    fx, fy = forward(yaw)
    rx, ry = right(yaw)
    _fl, fr, rr, _rl = vehicle_corners(x, y, yaw)
    right_mid = ((fr[0] + rr[0]) / 2, (fr[1] + rr[1]) / 2)
    best: dict[str, Any] | None = None
    for i in range(len(slot_polygon)):
        a = slot_polygon[i]
        b = slot_polygon[(i + 1) % len(slot_polygon)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            continue
        d = (dx / length, dy / length)
        if unsigned_angle_between((fx, fy), d) > OPERATION_BOUNDARY_PARALLEL_TOL_RAD:
            continue
        q = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if rx * (q[0] - x) + ry * (q[1] - y) <= 0:
            continue  # 边必须在作业右侧
        gap = rx * (q[0] - right_mid[0]) + ry * (q[1] - right_mid[1])
        if (
            best is None
            or gap < best["gap"]
            or (abs(gap - best["gap"]) <= EPS and i < best["edge_index"])
        ):
            best = {"gap": gap, "edge_index": i}
    if best is None:
        return {
            "gap": None,
            "edge_index": None,
            "code": "OPERATION_BOUNDARY_EDGE_AMBIGUOUS",
            "detail": "该姿态右侧无平行车位边界，计划边界距离不可计算",
        }
    best.update(code=None, detail=None)
    return best


def sample_polygon_grid_step(
    poly: Sequence[Point],
    cell_at: Callable[[float, float], str],
    *,
    step: float,
) -> dict[str, int]:
    """按 step（米，= 栅格分辨率）扫描多边形包围盒，格心判内后 cell_at 分类。"""
    out = {"free": 0, "occupied": 0, "unknown": 0, "outside": 0, "sampled": 0}
    if len(poly) < 3 or step <= 0:
        return out
    min_x = min(p[0] for p in poly)
    max_x = max(p[0] for p in poly)
    min_y = min(p[1] for p in poly)
    max_y = max(p[1] for p in poly)
    n_steps = math.ceil((max_x - min_x) / step) * math.ceil((max_y - min_y) / step)
    s = step
    while n_steps / (s / step) ** 2 > MAX_SAMPLES:
        s *= 2
    gx = min_x
    while gx <= max_x:
        gy = min_y
        while gy <= max_y:
            w = (gx + s / 2, gy + s / 2)
            if point_in_polygon(w, poly):
                cell = cell_at(w[0], w[1])
                out["sampled"] += 1
                out[cell] = int(out.get(cell, 0)) + 1
            gy += s
        gx += s
    return out


def envelope_checks(
    x: float,
    y: float,
    yaw: float,
    *,
    own_slot_id: str | None,
    own_slot: tuple[str, list[Point]] | None,  # (code, polygon)
    other_slots: Sequence[tuple[str, str, list[Point]]],  # (id, code, polygon)
    corridors: Sequence[tuple[str, str, list[Point]]],  # (id, code, polygon)
    cell_at: Callable[[float, float], str] | None,
    bounds: Callable[[float, float], bool] | None,
    step: float | None,
) -> dict[str, Any]:
    """车身四角 + 门帘候选带 与 车位 / 地图占用 / 未知区 / 走廊 的逐项检查（A1）。
    cell_at 不可用时占用/未知检查给出 OPERATION_GRID_UNAVAILABLE（不伪装通过）。"""
    body = vehicle_corners(x, y, yaw)
    band = door_band_corners(x, y, yaw)
    checks: list[dict[str, str]] = []
    boundary = boundary_relation(x, y, yaw, own_slot[1] if own_slot else None)
    budget = gap_budget()

    def push(code: str, ref: str, level: str, detail: str) -> None:
        checks.append({"code": code, "ref": ref, "level": level, "detail": detail})

    if boundary["code"] == "OPERATION_NO_BOUNDARY":
        push(
            "OPERATION_NO_BOUNDARY",
            "pose",
            "warning",
            "作业点未关联车位：名义 1 m 无边界可核对，现场验证前不显示可安全展开",
        )
    elif boundary["code"] == "OPERATION_BOUNDARY_EDGE_AMBIGUOUS":
        push(boundary["code"], "pose", "warning", boundary["detail"])
    if boundary["gap"] is not None and boundary["gap"] < 0:
        push(
            "OPERATION_PLANNED_GAP_NEGATIVE",
            "pose",
            "error",
            f"计划边界净距 {boundary['gap']:.3f} m < 0：车体右外缘越过车位边界",
        )

    if bounds is not None:
        outside_body = sum(1 for p in body if not bounds(p[0], p[1]))
        outside_band = sum(1 for p in band if not bounds(p[0], p[1]))
        if outside_body + outside_band > 0:
            push(
                "OPERATION_ENVELOPE_OUTSIDE_NAV_MAP",
                "envelope",
                "error",
                f"车身 {outside_body} 角 / 门帘带 {outside_band} 角超出导航地图范围",
            )
        elif cell_at is not None and step is not None:
            body_sample = sample_polygon_grid_step(body, cell_at, step=step)
            band_sample = sample_polygon_grid_step(band, cell_at, step=step)
            occupied = body_sample["occupied"] + band_sample["occupied"]
            unknown = body_sample["unknown"] + band_sample["unknown"]
            if occupied > 0:
                push(
                    "OPERATION_ENVELOPE_OCCUPIED_CELLS",
                    "envelope",
                    "error",
                    f"车身/门帘带覆盖 {occupied} 个占用栅格，禁止确认该姿态",
                )
            if unknown > 0:
                push(
                    "OPERATION_ENVELOPE_UNKNOWN_CELLS",
                    "envelope",
                    "error",
                    f"车身/门帘带覆盖 {unknown} 个未知栅格：未知区不得伪通过",
                )
        else:
            push(
                "OPERATION_GRID_UNAVAILABLE",
                "envelope",
                "warning",
                "导航栅格不可用，占用/未知区检查未执行",
            )
    else:
        push(
            "OPERATION_GRID_UNAVAILABLE",
            "envelope",
            "warning",
            "导航栅格不可用，占用/未知区检查未执行",
        )

    own_code = own_slot[0] if own_slot else None
    for sid, code, poly in other_slots:
        if sid == own_slot_id:
            continue
        if polygons_intersect(body, poly):
            push("OPERATION_BODY_OVERLAPS_SLOT", code, "error", f"车体与车位 {code} 重叠")
        if polygons_intersect(band, poly):
            push("OPERATION_BAND_OVERLAPS_SLOT", code, "error", f"门帘候选带与车位 {code} 重叠")
    if own_slot is not None:
        if polygons_intersect(body, own_slot[1]):
            push(
                "OPERATION_BODY_ENTERS_OWN_SLOT",
                own_code or "slot",
                "error",
                "车体进入目标车位多边形（名义姿态应保持 1 m 净距）",
            )
        if polygons_intersect(band, own_slot[1]):
            push(
                "OPERATION_BAND_ENTERS_OWN_SLOT",
                own_code or "slot",
                "error",
                "门帘候选带进入目标车位多边形",
            )
    for _cid, code, poly in corridors:
        if polygons_intersect(body, poly) or polygons_intersect(band, poly):
            push(
                "OPERATION_ENVELOPE_BLOCKS_CORRIDOR",
                code,
                "error",
                f"车身或门帘候选带进入右车道走廊 {code}",
            )

    push(
        "OPERATION_FIELD_VERIFICATION_PENDING",
        "field",
        "warning",
        "名义 1 m / 门 0.5 m 为规划值：实测作业侧净距、门帘实际包络、机械状态、"
        "任务代次与地图身份均待现场验证，不显示“可安全展开”",
    )

    return {"body": body, "band": band, "boundary": boundary, "budget": budget, "checks": checks}

"""sensor 消息（capability-driven：smoke 必须，IR 可选；typed 结构化样本可选）。

无真实 smoke 源且无 typed 结构化样本时不发布 sensor（不伪造 0）。
结构化样本与 LAN 网关 snapshot 共用同一数据源（LAN/cloud 同 DTO）；
无 Header 的 BatteryInfo/Float32 样本 source_stamp=None，只记录 receive time。
"""
from __future__ import annotations

from ..protocol import Protocol
from ..state import BridgeState


def structured(sample: dict | None) -> dict | None:
    """typed 样本 → cloud DTO（数据字段 + source_stamp + received_at）。"""
    if not sample:
        return None
    out = dict(sample.get("data") or {})
    out["source_stamp"] = sample.get("source_stamp")
    out["received_at"] = sample.get("received_at")
    return out


def make_sensor(proto: Protocol, state: BridgeState) -> dict | None:
    snap = state.telemetry_snapshot()
    tele = snap["telemetry"]
    legacy = state.snapshot_telemetry()
    smoke = snap["smoke"]
    battery_info = structured(tele.get("battery"))
    smog_status = structured(tele.get("smog"))
    thermal = structured(tele.get("thermal"))
    robot_status = structured(tele.get("robot_status"))
    odom = structured(tele.get("odom"))
    map_meta = structured(tele.get("map"))
    path_meta = structured(tele.get("path"))
    if (
        smoke is None
        and legacy.get("bottom_ir") is None
        and legacy.get("top_ir_max") is None
        and battery_info is None
        and smog_status is None
        and thermal is None
        and robot_status is None
        and odom is None
        and map_meta is None
        and path_meta is None
    ):
        return None
    msg = proto.base("sensor")
    if smoke is not None:
        msg["smoke"] = smoke
    if legacy.get("bottom_ir") is not None:
        msg["bottom_ir"] = legacy["bottom_ir"]
    if legacy.get("top_ir_max") is not None:
        msg["top_ir_max"] = legacy["top_ir_max"]
    if battery_info is not None:
        msg["battery_info"] = battery_info
    if smog_status is not None:
        msg["smog_status"] = smog_status
    if thermal is not None:
        msg["thermal"] = thermal
    if robot_status is not None:
        msg["robot_status"] = robot_status
    if odom is not None:
        msg["odom_sample"] = odom
    if map_meta is not None:
        msg["map_meta"] = map_meta
    if path_meta is not None:
        msg["path_meta"] = path_meta
    return msg

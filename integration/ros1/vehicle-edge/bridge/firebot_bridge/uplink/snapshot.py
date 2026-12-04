"""canonical snapshot DTO（LAN 只读网关与 cloud uplink 共用同一数据源）。

LAN/Cloud 同 DTO：snapshot.telemetry 的样本 dict 与 sensor 消息内嵌的结构化样本
同一 shape；snapshot.location 与 canonical location 样本同一 shape。
"""
from __future__ import annotations

from datetime import datetime, timezone

from ..config import Config
from ..state import BridgeState


def make_snapshot(
    state: BridgeState, config: Config, vehicle_id: str, boot_id: str
) -> dict:
    snap = state.telemetry_snapshot()
    return {
        "vehicle_id": vehicle_id,
        "boot_id": boot_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "location_enabled": config.location_enabled,
        "location_provider": config.location_provider,
        "map_identity": {
            "site_code": config.site_code,
            "map_code": config.map_code,
            "map_version": config.map_version,
            "map_checksum": config.map_checksum,
        },
        "mode": snap["mode"],
        "estop_active": snap["estop_active"],
        "active_task_id": snap["active_task_id"],
        "battery": snap["battery"],
        "smoke": snap["smoke"],
        "location": snap["location"],
        "telemetry": snap["telemetry"],
    }

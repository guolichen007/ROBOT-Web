"""W3 §6.1 阈值提示投影（服务端唯一阈值权威，浏览器不得分叉）。

本夜隔离产品规则（本次 OWNER 文字采用严格“大于”，边界与历史 >= 的差异已在合同变更日志记录）：
- 电量 < 50%          -> BATTERY_LOW      （49.9 触发，50 不触发）
- 温度 > 80℃          -> TEMPERATURE_HIGH （80.1 触发，80 不触发；仅真实摄氏度来源）
- 烟雾 > 300 ppm 且单位已验证 -> SMOKE_HIGH（300.1 触发，300 不触发；raw/% 永不触发）

这些是展示提示，不是独立消防安全逻辑：真实消防探测器本地阈值与独立硬件保护不受 Web 规则改变。
观测质量规则：通道 CONNECTED（fresh）、数值有限、单位已验证；STALE / NOT_CONNECTED / ERROR /
UNSUPPORTED / UNKNOWN 一律不触发；设备 stale 不能自动解除活动火情（火情生命周期由
fire_events 管理）。
"""

from __future__ import annotations

import math
from typing import Any

BATTERY_LOW_THRESHOLD = 50.0
TEMPERATURE_HIGH_THRESHOLD = 80.0
SMOKE_HIGH_THRESHOLD = 300.0


def preview_alarm(
    kind: str,
    *,
    value: float | None,
    unit: str | None,
    unit_verified: bool,
    channel_state: str | None,
) -> str | None:
    """严格边界：恰好等于阈值不触发（本夜产品验收目标；真实配置保持不变）。"""
    if channel_state != "CONNECTED" or value is None:
        return None
    if not isinstance(value, int | float) or not math.isfinite(value):
        return None
    if not unit_verified or not unit:
        return None
    if kind == "battery" and unit == "%" and 0 <= value < BATTERY_LOW_THRESHOLD:
        return "BATTERY_LOW"
    if kind == "temperature" and unit == "celsius" and value > TEMPERATURE_HIGH_THRESHOLD:
        return "TEMPERATURE_HIGH"
    if kind == "smoke" and unit == "ppm" and value > SMOKE_HIGH_THRESHOLD:
        return "SMOKE_HIGH"
    return None


def basis_of(channel_state: str | None) -> str:
    """提示基因为什么（不）触发：与 data_channels 同一事实源，不新建第二套新鲜度。"""
    if channel_state == "CONNECTED":
        return "LIVE"
    if channel_state in ("STALE", "NOT_CONNECTED"):
        return channel_state
    if channel_state in ("ERROR", "UNSUPPORTED", "UNKNOWN"):
        return channel_state
    return "NO_CHANNEL"


def preview_alarms_for(
    *,
    battery: float | None,
    battery_channel: dict[str, Any] | None,
    smoke: float | None,
    smoke_unit: str | None,
    smoke_unit_verified: bool,
    smoke_channel: dict[str, Any] | None,
) -> dict[str, Any]:
    """RobotState 投影：每通道独立时效与错误原因（心跳不续期旧通道）。"""
    battery_state = (battery_channel or {}).get("support_state")
    smoke_state = (smoke_channel or {}).get("support_state")
    return {
        "battery": {
            "code": preview_alarm(
                "battery",
                value=battery,
                unit="%",
                unit_verified=True,
                channel_state=battery_state,
            ),
            "basis": basis_of(battery_state),
            "value": battery,
            "unit": "%",
        },
        "smoke": {
            "code": preview_alarm(
                "smoke",
                value=smoke,
                unit=smoke_unit,
                unit_verified=smoke_unit_verified,
                channel_state=smoke_state,
            ),
            "basis": (
                "UNVERIFIED_UNIT"
                if smoke_state == "CONNECTED" and not smoke_unit_verified
                else basis_of(smoke_state)
            ),
            "value": smoke,
            "unit": smoke_unit,
        },
        # 温度：平台当前无已验证摄氏温度来源（热成像最高温需车端 /thermal/max_temp 独立观测合同）。
        # 无源 UNSUPPORTED/UNKNOWN：不造值。
        "temperature": {"code": None, "basis": "NO_VERIFIED_SOURCE", "value": None, "unit": None},
    }

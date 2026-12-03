"""WEB-FIRST G3/G4：结构化车辆能力描述（VehicleCapabilities）。

分级（单调、只由证据升级）：
- ``UNKNOWN``            不清楚是否支持（无任何声明）
- ``DECLARED``           车端能力报文 / 平台登记声明支持，但未经独立验证
- ``CONTRACT_VERIFIED``  通信与反馈合同已通过独立合同测试（需平台侧显式证据字段）
- ``FIELD_VERIFIED``     实车现场验证通过（需现场验证证据，如 sensor profile.verified_at）

规则：
- 车端自报（RobotCapability.sensors_json / media_json / supported_commands_json）**最多** DECLARED。
- CONTRACT_VERIFIED 只来自 RobotIntegrationProfile 的 *_contract_verified=True（平台侧独立登记）。
- FIELD_VERIFIED 只来自 RobotSensorProfile.verified_at（现场验证记录）——且该通道还必须先有声明。
- 机械执行器（防火罩/伸缩杆/水阀/升降/门帘）没有真实驱动与反馈合同：
  命令/ACK/反馈/限位/互锁/超时/停止方式/故障状态逐项标注，整体 ``NOT_IMPLEMENTED`` 或
  ``DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED``——永不因为车端声明而进入可控状态。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Robot, RobotCapability, RobotIntegrationProfile, RobotSensorProfile

LEVELS = ("UNKNOWN", "DECLARED", "CONTRACT_VERIFIED", "FIELD_VERIFIED")

# 能力项 → (分组, 中文名, 车端声明来源中的别名)
CAPABILITY_ITEMS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # 底盘（四舵轮）
    "chassis.four_wheel_steer": ("chassis", "四舵轮", ("four_wheel_steer", "swerve", "4ws")),
    "chassis.rotate_in_place": ("chassis", "原地旋转", ("rotate_in_place", "spin")),
    "chassis.forward": ("chassis", "前进", ("forward", "manual_control", "move")),
    "chassis.reverse": ("chassis", "后退", ("reverse", "backward")),
    "chassis.lateral": ("chassis", "横移", ("lateral", "crab", "strafe")),
    "chassis.combined_motion": ("chassis", "旋转与运动组合", ("combined_motion", "holonomic")),
    # 导航
    "navigation.navigate": ("navigation", "导航", ("navigate", "navigate_to_point", "patrol")),
    "navigation.localization": ("navigation", "定位", ("localization", "amcl", "location")),
    "navigation.map_load": ("navigation", "地图加载", ("map_load", "load_map", "scene_load")),
    "navigation.map_checksum": ("navigation", "地图 checksum", ("map_checksum",)),
    "navigation.route_execution": ("navigation", "路线执行", ("route", "patrol", "mission")),
    "navigation.home": ("navigation", "HOME", ("return_home", "return_dock", "dock")),
    # 传感器
    "sensor.front_lidar": ("sensor", "前雷达", ("front_lidar", "lidar_front", "lidar")),
    "sensor.rear_lidar": ("sensor", "后雷达", ("rear_lidar", "lidar_rear")),
    "sensor.imu": ("sensor", "IMU", ("imu",)),
    "sensor.roof_rgb": ("sensor", "RGB 相机", ("roof_rgb", "rgb", "camera")),
    "sensor.roof_thermal": ("sensor", "热成像", ("roof_thermal", "thermal", "ir")),
    "sensor.battery": ("sensor", "电池", ("battery",)),
    "sensor.smoke": ("sensor", "烟雾", ("smoke", "environment_sensor")),
}
# 机械设备：合同字段逐项（没有真实驱动/反馈合同时全部 NOT_VERIFIED）
MECHANISMS: dict[str, dict[str, Any]] = {
    "fire_shield": {"label": "防火罩", "actions": ["open", "stop", "close"]},
    "mast": {"label": "伸缩杆", "actions": ["extend", "retract", "stop"]},
    "water_valve": {"label": "水阀", "actions": ["open", "close"]},
    "front_lift": {"label": "前升降", "actions": ["up", "down", "stop"]},
    "rear_lift": {"label": "后升降", "actions": ["up", "down", "stop"]},
    "curtain": {"label": "门帘", "actions": ["expand", "retract", "stop"]},
}
MECHANISM_CONTRACT_FIELDS = (
    "command",
    "ack",
    "feedback",
    "open_limit",
    "close_limit",
    "interlock",
    "timeout",
    "stop_method",
    "fault_state",
)
# 巡检动作能力需求（scene_plans.ACTION_CAPABILITY 的取值）→ 能力项
ACTION_REQUIREMENT_ITEM = {
    "roof_rgb": "sensor.roof_rgb",
    "roof_thermal": "sensor.roof_thermal",
    "environment_sensor": "sensor.smoke",
}


def _declared_tokens(cap: RobotCapability | None) -> set[str]:
    if cap is None:
        return set()
    tokens: set[str] = set()
    for values in (cap.sensors_json, cap.media_json, cap.supported_commands_json):
        for v in values or []:
            tokens.add(str(v).strip().lower())
    return tokens


def vehicle_capabilities(db: Session, robot: Robot) -> dict[str, Any]:
    """结构化能力矩阵（只读）。任何项都不会在没有对应证据时高于 DECLARED。"""
    cap = db.get(RobotCapability, robot.id)
    integration = db.scalar(
        select(RobotIntegrationProfile).where(RobotIntegrationProfile.robot_id == robot.id)
    )
    sensor_profiles = {
        p.channel: p
        for p in db.scalars(
            select(RobotSensorProfile).where(RobotSensorProfile.robot_id == robot.id)
        ).all()
    }
    tokens = _declared_tokens(cap)
    items: list[dict[str, Any]] = []
    for key, (group, label, aliases) in CAPABILITY_ITEMS.items():
        declared = any(a in tokens for a in aliases)
        level = "DECLARED" if declared else "UNKNOWN"
        evidence: list[str] = []
        if declared:
            evidence.append("VEHICLE_CAPABILITY_REPORT")
        # 合同验证：只有平台侧独立登记的合同标志能升级，且必须先有声明
        contract_flag = {
            "navigation": "control_contract_verified",
            "chassis": "control_contract_verified",
        }.get(group)
        if declared and key == "navigation.map_checksum":
            contract_flag = "map_contract_verified"
        # MOCK 数据源的合同标志来自种子/模拟代理，不是独立合同测试证据 → 不升级（mock ≠ 证明）
        mock_source = integration is not None and integration.source_kind == "MOCK"
        if declared and contract_flag and integration and getattr(integration, contract_flag):
            if mock_source:
                evidence.append(f"INTEGRATION_PROFILE.{contract_flag}=MOCK_SOURCE_IGNORED")
            else:
                level = "CONTRACT_VERIFIED"
                evidence.append(f"INTEGRATION_PROFILE.{contract_flag}")
        # 现场验证：传感器通道的现场验证记录
        channel = key.split(".", 1)[1]
        profile = sensor_profiles.get(channel)
        if declared and profile is not None and profile.verified_at is not None:
            level = "FIELD_VERIFIED"
            evidence.append(f"SENSOR_PROFILE.verified_at={profile.verified_at.isoformat()}")
        items.append(
            {"key": key, "group": group, "label": label, "level": level, "evidence": evidence}
        )
    mechanisms = [
        {
            "key": name,
            "label": spec["label"],
            "actions": spec["actions"],
            "declared": any(name in t for t in tokens),
            "contract": dict.fromkeys(MECHANISM_CONTRACT_FIELDS, "NOT_VERIFIED"),
            "level": "UNKNOWN" if not any(name in t for t in tokens) else "DECLARED",
            "control_state": (
                "DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED"
                if name == "fire_shield"
                else "NOT_IMPLEMENTED"
            ),
            "controllable": False,
        }
        for name, spec in MECHANISMS.items()
    ]
    return {
        "vehicle_id": robot.vehicle_id,
        "robot_id": robot.id,
        "protocol_version": cap.protocol_version if cap else None,
        "reported_at": cap.received_at.isoformat() if cap and cap.received_at else None,
        "agent_protocol": robot.agent_protocol,
        "levels": list(LEVELS),
        "items": items,
        "mechanisms": mechanisms,
        "rule": "车端自报最多 DECLARED；CONTRACT_VERIFIED/FIELD_VERIFIED 只来自平台侧独立证据",
    }


def capability_levels(db: Session, robot: Robot) -> dict[str, str]:
    """巡检动作能力需求（roof_rgb / roof_thermal / environment_sensor）→ 分级。"""
    by_key = {i["key"]: i["level"] for i in vehicle_capabilities(db, robot)["items"]}
    return {req: by_key.get(item, "UNKNOWN") for req, item in ACTION_REQUIREMENT_ITEM.items()}

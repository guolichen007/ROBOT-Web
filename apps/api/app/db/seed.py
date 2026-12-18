from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import insert, select

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import (
    AppSetting,
    ExtinguishPoint,
    FireEvent,
    InspectionPoint,
    Map,
    MapVersion,
    NavigationPreset,
    ParkingSlot,
    PatrolPlan,
    PatrolPlanPoint,
    Permission,
    Robot,
    RobotCapability,
    RobotDataChannel,
    RobotIntegrationProfile,
    RobotMotionProfile,
    RobotSensorProfile,
    Role,
    Site,
    StreamRegistry,
    Task,
    TaskEvent,
    TelemetrySample,
    Trajectory,
    User,
    UserSiteScope,
    role_permissions,
    user_roles,
)
from app.db.session import SessionLocal
from app.modules.navigation.route_builder import (
    REMOTE_WAITING,
    SlotRef,
    build_cruise_waypoints,
    inspection_pose,
    ordered_codes,
)

PERMISSIONS = {
    # 页面访问权限（每个页面独立可控，支持管理员为人员逐项勾选）
    "page.monitor": "综合监控工作台页面",
    "page.robots": "车队与设备管理页面",
    "page.tasks": "任务调度页面",
    "page.patrol": "巡检计划页面",
    "page.alarms": "告警中心页面",
    "page.maps": "地图版本页面",
    "page.parking": "地图与点位页面",
    "page.scene_editor": "场景编辑器页面",
    "page.history": "历史数据与分析页面",
    "page.audit": "操作日志与审计页面",
    "page.users": "人员与权限配置页面",
    "page.enterprises": "企业管理页面",
    "page.settings": "系统设置页面",
    # 车辆监控与数据权限
    "robot.read": "查看机器人",
    "robot.telemetry.read": "查看机器人遥测",
    "robot.location.read": "查看机器人位置",
    "fleet.telemetry.read": "查看车队底盘健康与硬件状态",
    "robot.manage": "管理机器人",
    "site.manage": "管理场地",
    "media.live.read": "查看可见光视频",
    "media.thermal.read": "查看红外视频",
    # 运动、机构与任务控制权限
    "robot.control.manual": "手动控制",
    "robot.control.stop": "停止运动",
    "robot.control.estop": "软件急停",
    "robot.control.reset_estop": "复位软件急停",
    "robot.control.force_release": "强制释放租约",
    "robot.control.task": "机器人任务控制",
    "robot.control.device": "控制机构与避障模式",
    "robot.control.voice": "语音播报控制",
    "task.read": "查看任务",
    "patrol.create": "创建巡检任务",
    "patrol.report.read": "查看巡检报告",
    "patrol.report.export": "导出巡检报告",
    "extinguish.create": "创建灭火任务",
    # 告警处置权限
    "alarm.read": "查看报警",
    "alarm.ack": "确认报警",
    "alarm.confirm": "确认火情",
    "alarm.dismiss": "排除报警",
    "alarm.resolve": "解决报警",
    # 地图与资产权限
    "map.read": "查看地图",
    "map.edit": "编辑地图（旧兼容）",
    "map.asset.upload": "上传建图资产",
    "map.edit.parking": "编辑车位",
    "map.edit.points": "编辑点位",
    "map.edit.routes": "编辑巡检路线与走廊",
    "map.display.edit": "编辑展示层与首页绑定",
    "map.publish": "发布地图",
    "map.history.read": "查看历史地图",
    "history.read": "查看业务历史",
    "asset.export": "下载原始资产与诊断导出",
    # 人员、审计与系统设置权限
    "user.manage": "管理用户",
    "role.manage": "管理角色",
    "permission.assign": "分配个体权限覆盖",
    "scope.manage": "管理数据访问范围",
    "enterprise.manage": "管理企业与车辆配额",
    "audit.read": "查看审计",
    "settings.manage": "管理设置",
}

ROLE_GRANTS = {
    "super_admin": list(PERMISSIONS),
    "administrator": list(PERMISSIONS),
    "enterprise_admin": [
        "page.monitor",
        "page.robots",
        "page.tasks",
        "page.patrol",
        "page.alarms",
        "page.maps",
        "page.parking",
        "page.history",
        "page.audit",
        "page.users",
        "robot.read",
        "robot.telemetry.read",
        "robot.location.read",
        "fleet.telemetry.read",
        "media.live.read",
        "media.thermal.read",
        "robot.control.manual",
        "robot.control.stop",
        "robot.control.estop",
        "robot.control.reset_estop",
        "robot.control.task",
        "robot.control.device",
        "robot.control.voice",
        "task.read",
        "patrol.create",
        "patrol.report.read",
        "patrol.report.export",
        "extinguish.create",
        "alarm.read",
        "alarm.ack",
        "alarm.confirm",
        "alarm.dismiss",
        "alarm.resolve",
        "map.read",
        "history.read",
        "audit.read",
        "user.manage",
        "role.manage",
        "permission.assign",
        "scope.manage",
    ],
    "dispatcher": [
        "page.monitor",
        "page.tasks",
        "page.patrol",
        "page.alarms",
        "page.history",
        "page.audit",
        "robot.read",
        "robot.telemetry.read",
        "robot.location.read",
        "fleet.telemetry.read",
        "robot.control.stop",
        "robot.control.estop",
        "robot.control.task",
        "task.read",
        "patrol.create",
        "patrol.report.read",
        "extinguish.create",
        "alarm.read",
        "alarm.ack",
        "alarm.confirm",
        "alarm.dismiss",
        "alarm.resolve",
        "map.read",
        "audit.read",
    ],
    # 客户场地操作员默认模板：一站式单页面集成所有操作与监控（仅 page.monitor），
    # 管理员可在「人员与权限配置」中按需为其勾选额外页面或精细裁剪单个按钮权限。
    "operator": [
        "page.monitor",
        "robot.read",
        "robot.telemetry.read",
        "robot.location.read",
        "media.live.read",
        "media.thermal.read",
        "robot.control.manual",
        "robot.control.stop",
        "robot.control.estop",
        "robot.control.reset_estop",
        "robot.control.task",
        "robot.control.device",
        "robot.control.voice",
        "task.read",
        "patrol.create",
        "patrol.report.read",
        "alarm.read",
        "alarm.ack",
        "map.read",
    ],
    "viewer": [
        "page.monitor",
        "page.alarms",
        "page.history",
        "robot.read",
        "robot.telemetry.read",
        "robot.location.read",
        "alarm.read",
        "map.read",
        "patrol.report.read",
    ],
    "auditor": [
        "page.monitor",
        "page.history",
        "page.audit",
        "robot.read",
        "alarm.read",
        "map.read",
        "history.read",
        "map.history.read",
        "audit.read",
        "patrol.report.read",
    ],
}


def _get_or_create(db, model, defaults=None, **filters):
    obj = db.scalar(select(model).filter_by(**filters))
    if obj:
        return obj
    obj = model(**filters, **(defaults or {}))
    db.add(obj)
    db.flush()
    return obj


def seed() -> None:
    settings = get_settings()
    password = settings.effective_admin_password
    if not password:
        raise RuntimeError("BOOTSTRAP_ADMIN_PASSWORD is required for the first seed")

    with SessionLocal.begin() as db:
        permission_rows = {
            code: _get_or_create(db, Permission, code=code, defaults={"name": name})
            for code, name in PERMISSIONS.items()
        }
        role_rows = {
            code: _get_or_create(db, Role, code=code, defaults={"name": name})
            for code, name in {
                "super_admin": "超级管理员",
                "administrator": "管理员",
                "enterprise_admin": "企业管理员",
                "dispatcher": "调度员",
                "operator": "操作员",
                "viewer": "只读用户",
                "auditor": "审计员",
            }.items()
        }
        for role_code, grants in ROLE_GRANTS.items():
            role = role_rows[role_code]
            for permission_code in grants:
                exists = db.execute(
                    select(role_permissions).where(
                        role_permissions.c.role_id == role.id,
                        role_permissions.c.permission_id == permission_rows[permission_code].id,
                    )
                ).first()
                if not exists:
                    db.execute(
                        insert(role_permissions).values(
                            role_id=role.id, permission_id=permission_rows[permission_code].id
                        )
                    )

        admin = db.scalar(select(User).where(User.username == settings.bootstrap_admin_username))
        if not admin:
            admin = User(
                username=settings.bootstrap_admin_username,
                password_hash=hash_password(password),
                display_name=settings.bootstrap_admin_display_name,
                must_change_password=settings.bootstrap_admin_must_change_password,
                scope_mode="GLOBAL",
            )
            db.add(admin)
            db.flush()
            db.execute(
                insert(user_roles).values(user_id=admin.id, role_id=role_rows["super_admin"].id)
            )
        else:
            # Idempotent re-seed: do NOT resurrect explicitly revoked roles/overrides/scopes.
            # Only ensure bootstrap admin has GLOBAL if it still holds super_admin and was seeded
            # before migration 0015 (token_version == 0 and no explicit site/vehicle scopes).
            has_super = db.execute(
                select(user_roles).where(
                    user_roles.c.user_id == admin.id,
                    user_roles.c.role_id == role_rows["super_admin"].id,
                )
            ).first()
            if has_super and int(admin.token_version or 0) == 0 and admin.scope_mode != "GLOBAL":
                admin.scope_mode = "GLOBAL"

        # 为已有登记了 roof_rgb 的车辆幂等补齐 depth_lidar（雷达深度图）流，
        # 确保云端升级后既有真实车辆（如 R002）首页与编辑器立即可见深度/红外切换。
        rgb_streams = db.scalars(
            select(StreamRegistry).where(StreamRegistry.camera_type == "roof_rgb")
        ).all()
        for rgb_row in rgb_streams:
            robot_row = db.get(Robot, rgb_row.robot_id)
            if not robot_row:
                continue
            _get_or_create(
                db,
                StreamRegistry,
                stream_id=f"{robot_row.vehicle_id}-depth_lidar",
                defaults={
                    "robot_id": robot_row.id,
                    "camera_type": "depth_lidar",
                    "provider": rgb_row.provider or "MEDIAMTX",
                    "playback_url": f"/media/{robot_row.vehicle_id}-depth_lidar/whep",
                    "codec": rgb_row.codec or "H264",
                    "state": "OFFLINE",
                },
            )
            cap_row = db.get(RobotCapability, robot_row.id)
            if cap_row and "depth_lidar" not in (cap_row.media_json or []):
                cap_row.media_json = [*list(cap_row.media_json or []), "depth_lidar"]

        if not settings.seed_demo:
            print("seed completed: roles, bootstrap admin and depth_lidar streams (demo data disabled)")
            return

        site = _get_or_create(
            db,
            Site,
            code="DEMO_PARKING",
            defaults={"name": "示范停车场", "timezone": "Asia/Shanghai"},
        )
        map_row = _get_or_create(
            db, Map, site_id=site.id, code="parking_v1", defaults={"name": "示范停车场主地图"}
        )
        map_version = _get_or_create(
            db,
            MapVersion,
            map_id=map_row.id,
            version="1",
            defaults={
                "status": "PUBLISHED",
                "checksum": "demo-map-v1",
                "semantic_revision": 1,
                "width_m": 48,
                "height_m": 34,
                "origin_x": 0,
                "origin_y": 0,
                "rotation_rad": 0,
                "resolution_m_per_pixel": 0.05,
                "frame_id": "map",
                "created_by": admin.id,
                "published_at": datetime.now(UTC),
            },
        )
        if map_row.active_version_id != map_version.id:
            map_row.active_version_id = map_version.id

        # Demo geometry follows the actual parking-garage topology: two horizontal
        # groups at the north edge and four vertical banks below. The inspection
        # route approaches the right bank while driving north, then turns west;
        # therefore the robot's right-side sensor sees the adjacent parking spaces.
        map_version.width_m = 48
        map_version.height_m = 34
        slot_geometry: list[tuple[float, float, float, float, float]] = []
        for group_start in (2.5, 27.0):
            for col in range(9):
                slot_geometry.append((group_start + col * 2.15, 31.5, 1.95, 4.0, math.pi))
        for x in (5.0, 17.0, 29.0, 43.0):
            for row in range(9):
                slot_geometry.append((x, 3.0 + row * 2.8, 4.0, 2.45, math.pi / 2))

        slots: list[ParkingSlot] = []
        for index, (x, y, width, height, heading) in enumerate(slot_geometry):
            code = f"A-{index + 1:02d}"
            slot = _get_or_create(
                db,
                ParkingSlot,
                map_version_id=map_version.id,
                code=code,
                defaults={
                    "polygon_json": {
                        "points": [
                            {"x": x - width / 2, "y": y - height / 2},
                            {"x": x + width / 2, "y": y - height / 2},
                            {"x": x + width / 2, "y": y + height / 2},
                            {"x": x - width / 2, "y": y + height / 2},
                        ]
                    },
                    "center_pose_json": {"x": x, "y": y, "theta": heading},
                    "enabled": True,
                },
            )
            slot.polygon_json = {
                "points": [
                    {"x": x - width / 2, "y": y - height / 2},
                    {"x": x + width / 2, "y": y - height / 2},
                    {"x": x + width / 2, "y": y + height / 2},
                    {"x": x - width / 2, "y": y + height / 2},
                ]
            }
            slot.center_pose_json = {"x": x, "y": y, "theta": heading}
            slots.append(slot)
            inspection = _get_or_create(
                db,
                InspectionPoint,
                map_version_id=map_version.id,
                parking_slot_id=slot.id,
                defaults={
                    "pose_json": inspection_pose(SlotRef(code=code, x=x, y=y)),
                    "sensor_orientation_json": {"nominal_side": "RIGHT"},
                    "priority": 1,
                },
            )
            inspection.pose_json = inspection_pose(SlotRef(code=code, x=x, y=y))
            inspection.sensor_orientation_json = {"nominal_side": "RIGHT"}
            extinguish = _get_or_create(
                db,
                ExtinguishPoint,
                map_version_id=map_version.id,
                parking_slot_id=slot.id,
                defaults={
                    "pose_json": {
                        "x": x if index < 18 else x - 3.2,
                        "y": y - 3.0 if index < 18 else y,
                        "theta": math.pi if index < 18 else math.pi / 2,
                    },
                    "approach_json": {"distance_m": 0.5},
                    "nozzle_config_json": {"preset": "PROTOCOL_TODO"},
                },
            )
            extinguish.pose_json = {
                "x": x if index < 18 else x - 3.2,
                "y": y - 3.0 if index < 18 else y,
                "theta": math.pi if index < 18 else math.pi / 2,
            }

        cruise_path = build_cruise_waypoints(
            [
                SlotRef(code=slot.code, x=slot.center_pose_json["x"], y=slot.center_pose_json["y"])
                for slot in slots
            ]
        )
        trajectory = _get_or_create(
            db,
            Trajectory,
            map_version_id=map_version.id,
            code="RIGHT_SIDE_S_CRUISE",
            defaults={"version": "3", "path_json": cruise_path, "enabled": True},
        )
        trajectory.path_json = cruise_path
        trajectory.enabled = True
        robot = _get_or_create(
            db,
            Robot,
            vehicle_id="R001",
            defaults={
                "site_id": site.id,
                "name": "灭火机器人 R001",
                "model": "FIREBOT-MOCK",
                "current_map_id": map_row.id,
                "current_map_version": "1",
                "battery": 96,
            },
        )
        cap1 = _get_or_create(
            db,
            RobotCapability,
            robot_id=robot.id,
            defaults={
                "protocol_version": "1.2.0",
                "supported_commands_json": [
                    "manual_control",
                    "stop_motion",
                    "emergency_stop",
                    "reset_estop",
                    "return_dock",
                    "patrol",
                    "extinguish",
                    "cancel_task",
                ],
                "sensors_json": ["smoke", "bottom_ir", "top_ir"],
                "media_json": ["roof_rgb", "depth_lidar", "roof_thermal", "bottom_ir"],
            },
        )
        if "depth_lidar" not in (cap1.media_json or []):
            cap1.media_json = [*list(cap1.media_json or []), "depth_lidar"]
        integration = db.get(RobotIntegrationProfile, robot.id)
        if integration and integration.source_kind == "MOCK":
            integration.bidirectional_bridge_verified = True
            integration.command_path_verified = True
            integration.cmd_vel_arbitration_verified = True
        _get_or_create(
            db,
            RobotIntegrationProfile,
            robot_id=robot.id,
            defaults={
                "source_kind": "MOCK",
                "upstream_protocol": "canonical-mqtt-1.2",
                "control_contract_verified": True,
                "ack_contract_verified": True,
                "map_contract_verified": True,
                "bidirectional_bridge_verified": True,
                "command_path_verified": True,
                "cmd_vel_arbitration_verified": True,
                "stale_seconds": 3,
                "offline_seconds": 10,
                "forward_only": True,
                "reverse_precision_navigation": False,
                "verified_at": datetime.now(UTC),
            },
        )
        motion_profile = db.get(RobotMotionProfile, robot.id)
        if motion_profile:
            motion_profile.max_manual_forward_mps = 0.22
            motion_profile.max_manual_reverse_mps = 0.16
            motion_profile.max_manual_angular_radps = 0.65
            motion_profile.manual_watchdog_verified = True
            motion_profile.reverse_allowed = True
        _get_or_create(
            db,
            RobotMotionProfile,
            robot_id=robot.id,
            defaults={
                "max_manual_forward_mps": 0.22,
                "max_manual_reverse_mps": 0.16,
                "max_manual_angular_radps": 0.65,
                "manual_watchdog_verified": True,
                "reverse_allowed": True,
                "reverse_precision_verified": False,
            },
        )
        _get_or_create(
            db,
            RobotSensorProfile,
            robot_id=robot.id,
            channel="right_fire_detection",
            defaults={
                "support_state": "CONNECTED",
                "nominal_side": "RIGHT",
                "sensor_mount_x_m": 0.35,
                "sensor_mount_y_m": -0.32,
                "sensor_mount_yaw_rad": -math.pi / 2,
                "coverage_range_m": 5.5,
                "coverage_fov_rad": math.pi / 3,
                "config_source": "DEMO_VERIFIED",
                "verified_at": datetime.now(UTC),
            },
        )
        for channel, state in {
            "pose": "CONNECTED",
            "odom": "CONNECTED",
            "battery": "CONNECTED",
            "heartbeat": "CONNECTED",
            "smoke": "CONNECTED",
            "top_ir": "CONNECTED",
            "bottom_ir": "CONNECTED",
            "estop": "CONNECTED",
        }.items():
            _get_or_create(
                db,
                RobotDataChannel,
                robot_id=robot.id,
                channel=channel,
                defaults={
                    "support_state": state,
                    "quality": "GOOD",
                    "source_kind": "MOCK",
                    "last_received_at": datetime.now(UTC),
                },
            )
        waiting = _get_or_create(
            db,
            NavigationPreset,
            map_version_id=map_version.id,
            code="REMOTE_WAITING_AREA",
            defaults={
                "name": "远端待命区",
                "category": "WAITING_AREA",
                "pose_json": dict(REMOTE_WAITING),
                "position_tolerance_m": 0.25,
                "yaw_tolerance_rad": 0.18,
                "allowed_approach_json": {"direction": "FORWARD_ONLY"},
                "requires_reverse": False,
                "is_default": True,
                "enabled": True,
                "semantic_revision": map_version.semantic_revision,
            },
        )
        waiting.pose_json = dict(REMOTE_WAITING)
        for slot in slots:
            pose = inspection_pose(
                SlotRef(
                    code=slot.code,
                    x=slot.center_pose_json["x"],
                    y=slot.center_pose_json["y"],
                )
            )
            _get_or_create(
                db,
                NavigationPreset,
                map_version_id=map_version.id,
                code=f"INSPECT_{slot.code.replace('-', '_')}",
                defaults={
                    "parking_slot_id": slot.id,
                    "name": f"{slot.code} 巡检位",
                    "category": "INSPECTION",
                    "pose_json": pose,
                    "position_tolerance_m": 0.2,
                    "yaw_tolerance_rad": 0.15,
                    "allowed_approach_json": {"direction": "FORWARD_ONLY"},
                    "requires_reverse": False,
                    "is_default": False,
                    "enabled": True,
                    "semantic_revision": map_version.semantic_revision,
                },
            )
        patrol_plan = _get_or_create(
            db,
            PatrolPlan,
            code="RIGHT_SIDE_S_CRUISE_PLAN",
            defaults={
                "name": "右侧全覆盖 S 型巡航",
                "robot_id": robot.id,
                "map_version_id": map_version.id,
                "trajectory_id": trajectory.id,
                "enabled": True,
                "created_by": admin.id,
            },
        )
        patrol_plan.trajectory_id = trajectory.id
        ordered = ordered_codes(
            [
                SlotRef(code=s.code, x=s.center_pose_json["x"], y=s.center_pose_json["y"])
                for s in slots
            ]
        )
        presets_by_code = {
            row.code: row
            for row in db.scalars(
                select(NavigationPreset).where(
                    NavigationPreset.map_version_id == map_version.id,
                    NavigationPreset.category == "INSPECTION",
                )
            ).all()
        }
        for sequence, code in enumerate(ordered, 1):
            preset = presets_by_code.get(f"INSPECT_{code.replace('-', '_')}")
            if not preset:
                continue
            _get_or_create(
                db,
                PatrolPlanPoint,
                patrol_plan_id=patrol_plan.id,
                sequence=sequence,
                defaults={
                    "navigation_preset_id": preset.id,
                    "dwell_seconds": 3,
                    "required_observations_json": [
                        "right_fire_detection",
                        "roof_rgb",
                    ],
                },
            )
        for camera_type in ("roof_rgb", "depth_lidar", "roof_thermal", "bottom_ir"):
            _get_or_create(
                db,
                StreamRegistry,
                stream_id=f"R001-{camera_type}",
                defaults={
                    "robot_id": robot.id,
                    "camera_type": camera_type,
                    "provider": "MEDIAMTX",
                    "playback_url": f"/media/R001-{camera_type}/whep",
                    "codec": "H264",
                    "state": "OFFLINE",
                },
            )

        # 第二辆模拟车（R002）：仅用于多车隔离 / 切换验收，与 R001 身份完全独立。
        robot2 = _get_or_create(
            db,
            Robot,
            vehicle_id="R002",
            defaults={
                "site_id": site.id,
                "name": "灭火机器人 R002",
                "model": "FIREBOT-MOCK",
                "current_map_id": map_row.id,
                "current_map_version": "1",
                "battery": 88,
            },
        )
        cap2 = _get_or_create(
            db,
            RobotCapability,
            robot_id=robot2.id,
            defaults={
                "protocol_version": "1.2.0",
                "supported_commands_json": [
                    "manual_control",
                    "stop_motion",
                    "emergency_stop",
                    "reset_estop",
                    "return_dock",
                    "patrol",
                    "extinguish",
                    "cancel_task",
                ],
                "sensors_json": ["smoke", "bottom_ir", "top_ir"],
                "media_json": ["roof_rgb", "depth_lidar", "roof_thermal", "bottom_ir"],
            },
        )
        if "depth_lidar" not in (cap2.media_json or []):
            cap2.media_json = [*list(cap2.media_json or []), "depth_lidar"]
        _get_or_create(
            db,
            RobotIntegrationProfile,
            robot_id=robot2.id,
            defaults={
                "source_kind": "MOCK",
                "upstream_protocol": "canonical-mqtt-1.2",
                "control_contract_verified": True,
                "ack_contract_verified": True,
                "map_contract_verified": True,
                "bidirectional_bridge_verified": True,
                "command_path_verified": True,
                "cmd_vel_arbitration_verified": True,
                "stale_seconds": 3,
                "offline_seconds": 10,
                "forward_only": True,
                "reverse_precision_navigation": False,
                "verified_at": datetime.now(UTC),
            },
        )
        _get_or_create(
            db,
            RobotMotionProfile,
            robot_id=robot2.id,
            defaults={
                "max_manual_forward_mps": 0.22,
                "max_manual_reverse_mps": 0.16,
                "max_manual_angular_radps": 0.65,
                "manual_watchdog_verified": True,
                "reverse_allowed": True,
                "reverse_precision_verified": False,
            },
        )
        for channel, state in {
            "pose": "CONNECTED",
            "odom": "CONNECTED",
            "battery": "CONNECTED",
            "heartbeat": "CONNECTED",
            "smoke": "CONNECTED",
            "top_ir": "CONNECTED",
            "bottom_ir": "CONNECTED",
            "estop": "CONNECTED",
        }.items():
            _get_or_create(
                db,
                RobotDataChannel,
                robot_id=robot2.id,
                channel=channel,
                defaults={
                    "support_state": state,
                    "quality": "GOOD",
                    "source_kind": "MOCK",
                    "last_received_at": datetime.now(UTC),
                },
            )
        for camera_type in ("roof_rgb", "depth_lidar", "roof_thermal", "bottom_ir"):
            _get_or_create(
                db,
                StreamRegistry,
                stream_id=f"R002-{camera_type}",
                defaults={
                    "robot_id": robot2.id,
                    "camera_type": camera_type,
                    "provider": "MEDIAMTX",
                    "playback_url": f"/media/R002-{camera_type}/whep",
                    "codec": "H264",
                    "state": "OFFLINE",
                },
            )

        if not db.scalar(select(FireEvent).where(FireEvent.event_code == "FE-DEMO-RESOLVED")):
            now = datetime.now(UTC)
            db.add(
                FireEvent(
                    event_code="FE-DEMO-RESOLVED",
                    robot_id=robot.id,
                    parking_slot_id=slots[2].id,
                    detection_method="AUTO",
                    fire_type="smoke",
                    confidence=0.88,
                    severity="MEDIUM",
                    fingerprint="demo-resolved",
                    state="RESOLVED",
                    first_seen_at=now - timedelta(hours=2),
                    last_seen_at=now - timedelta(hours=2),
                    occurrence_count=3,
                    resolved_at=now - timedelta(hours=1, minutes=40),
                    source_position_json=slots[2].center_pose_json,
                )
            )
        sample_task = db.scalar(select(Task).where(Task.task_code == "T-DEMO-COMPLETED"))
        if not sample_task:
            sample_task = Task(
                task_code="T-DEMO-COMPLETED",
                robot_id=robot.id,
                type="PATROL",
                status="SUCCEEDED",
                phase="COMPLETED",
                progress=100,
                target_parking_slot_id=slots[0].id,
                target_pose_snapshot_json=slots[0].center_pose_json,
                map_id_snapshot=map_row.id,
                map_version_snapshot="1",
                semantic_revision_snapshot=1,
                trajectory_snapshot_json=trajectory.path_json,
                parameters_json={},
                created_by=admin.id,
                accepted_at=datetime.now(UTC) - timedelta(hours=1),
                started_at=datetime.now(UTC) - timedelta(minutes=55),
                completed_at=datetime.now(UTC) - timedelta(minutes=45),
            )
            db.add(sample_task)
            db.flush()
            db.add(
                TaskEvent(
                    task_id=sample_task.id, status="SUCCEEDED", phase="COMPLETED", progress=100
                )
            )
        if not db.scalar(select(TelemetrySample).where(TelemetrySample.robot_id == robot.id)):
            now = datetime.now(UTC)
            for i in range(20):
                ts = now - timedelta(seconds=20 - i)
                db.add(
                    TelemetrySample(
                        robot_id=robot.id,
                        source_timestamp=ts,
                        server_received_at=ts,
                        x=1 + i * 0.3,
                        y=10 + math.sin(i / 4),
                        theta=0.2,
                        linear_speed=0.1,
                        angular_speed=0,
                        battery=96 - i * 0.02,
                        localization_status="OK",
                        map_version="1",
                        boot_id="seed-history",
                        seq=i,
                    )
                )
            # Final initial-standby sample: the demo robot starts at REMOTE_WAITING.
            # Timestamp is later than the seeded history so the first page load
            # never briefly shows the vehicle out in the field.
            db.add(
                TelemetrySample(
                    robot_id=robot.id,
                    source_timestamp=now,
                    server_received_at=now,
                    x=REMOTE_WAITING["x"],
                    y=REMOTE_WAITING["y"],
                    theta=REMOTE_WAITING["theta"],
                    linear_speed=0,
                    angular_speed=0,
                    battery=96,
                    localization_status="OK",
                    map_version="1",
                    boot_id="seed-waiting",
                    seq=20,
                )
            )
        # 客户场地操作员账号（user）：默认 operator 角色 + 绑定 DEMO_PARKING 站点，
        # 仅开放一站式综合监控工作台（page.monitor），管理员可在后台逐项增减页面/功能权限。
        operator_username = settings.bootstrap_operator_username.strip() or "user"
        operator_password = settings.bootstrap_operator_password.strip() or password
        operator_user = db.scalar(select(User).where(User.username == operator_username))
        if not operator_user:
            operator_user = User(
                username=operator_username,
                password_hash=hash_password(operator_password),
                display_name=settings.bootstrap_operator_display_name,
                must_change_password=False,
                scope_mode="ASSIGNED",
                department_label="客户现场操作组",
            )
            db.add(operator_user)
            db.flush()
            db.execute(
                insert(user_roles).values(
                    user_id=operator_user.id, role_id=role_rows["operator"].id
                )
            )
            db.add(UserSiteScope(user_id=operator_user.id, site_id=site.id))

        for key, value in {
            "retention": {"telemetry_days": 30, "sensor_days": 90, "audit_days": 365},
            "system": {"site": "DEMO_PARKING", "server_deployed": False},
        }.items():
            _get_or_create(
                db, AppSetting, key=key, defaults={"value_json": value, "updated_by": admin.id}
            )

    print("seed completed: roles, bootstrap admin, user, DEMO_PARKING, parking_v1, R001, R002")


if __name__ == "__main__":
    seed()

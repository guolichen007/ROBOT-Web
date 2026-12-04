#!/usr/bin/env python3
"""ROS adapter 子进程。

父进程（firebot_bridge.main）在 ROS master 可用时 spawn 本进程、master 丢失/停机时
terminate 本进程。一个子进程 == 一个 ROS node 会话；roscore 重启后父进程 spawn 全新
子进程，向新 master 完整重新注册全部 pub/sub，彻底避免 rospy 单次 init_node 的不可逆
限制与 _TopicImpl 重复订阅累积。

IPC（newline-delimited JSON）：
  stdin : 父 → 子   {"type":"command","command":{...}}
  stdout: 子 → 父   每行前缀 FIREBOT_ROS_EVENT\\t，后接 JSON：
         {"type":"ready","ok":bool,"command_publisher":bool,"feedback":bool,"providers":{...},"reason":...}
         {"type":"feedback","feedback":{...}}
         {"type":"provider","channel":"battery|smoke","value":...}
         {"type":"status","mode":...,"estop_active":...,"active_task_id":...}
         {"type":"location","location":{...}}

本进程不做任何真实控制；只负责 ROS pub/sub 与 IPC 转发。
"""
from __future__ import annotations

import json
import logging
import math
import os
import signal
import sys
import threading
import time

logger = logging.getLogger("firebot_bridge.ros_adapter")

EVENT_PREFIX = "FIREBOT_ROS_EVENT\t"

_STATUS_MODE_ENUM = {"IDLE", "MANUAL", "PATROL", "EXTINGUISH", "RETURN_DOCK", "ESTOP"}

# 定位 Provider 显式选择（与 config.LOCATION_PROVIDERS 一致；子进程只读环境变量）。
PROVIDER_NONE = "none"
PROVIDER_CARTOGRAPHER = "cartographer_tracked_pose"
PROVIDER_AMCL = "amcl_pose"
# 旧 /firebot_bridge/location JSON placeholder 通道（车辆侧程序契约，非 typed Provider）。
PROVIDER_PLACEHOLDER = "firebot_bridge_placeholder"

_QUATERNION_NORM_TOLERANCE = 0.1

_emit_lock = threading.Lock()


def _emit(payload: dict) -> None:
    with _emit_lock:
        sys.stdout.write(EVENT_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def normalize_status(data: dict) -> dict:
    """status 字段白名单：只透传 mode/estop_active/active_task_id，绝不 `**data` 覆盖 type。

    mode 一律 uppercase 且只允许 schema enum；estop_active 只接受 bool；active_task_id
    只接受 str/None。类型不符直接丢弃（防止 "false" 字符串被 bool() 误判为 True）。
    """
    out: dict = {"type": "status"}
    if "mode" in data:
        mode = str(data["mode"]).upper()
        if mode in _STATUS_MODE_ENUM:
            out["mode"] = mode
    if "estop_active" in data and isinstance(data["estop_active"], bool):
        out["estop_active"] = data["estop_active"]
    if "active_task_id" in data and isinstance(data["active_task_id"], (str, type(None))):
        out["active_task_id"] = data["active_task_id"]
    return out


def _import_rospy():
    try:
        import rospy  # type: ignore

        return rospy
    except Exception:  # noqa: BLE001
        return None


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _provider_config() -> str:
    """子进程侧 Provider 显式选择（环境变量，与父进程 Config 同源）。

    非法值 fail-closed 回落 none：绝不自动订阅/抢占第二个 Provider。
    """
    raw = os.environ.get("FIREBOT_LOCATION_PROVIDER", "").strip().lower()
    if raw not in (PROVIDER_NONE, PROVIDER_CARTOGRAPHER, PROVIDER_AMCL):
        return PROVIDER_NONE
    return raw


# ---- 原车 typed provider 样本映射（纯函数，无 rospy 依赖，逐字段合同）----

BATTERY_FIELDS = (
    "battery_percentage",
    "battery_voltage",
    "battery_current",
    "battery_temperature",
    "battery_capacity",
    "battery_charge_state",
    "battery_cycle_count",
)

ROBOT_STATUS_FIELDS = (
    "control_mode",
    "mode_str",
    "odom_x",
    "odom_y",
    "odom_yaw",
    "odom_vx",
    "odom_vy",
    "odom_wz",
    "cmd_vx",
    "cmd_vy",
    "cmd_wz",
)


def _header_stamp(header: dict | None):
    """从 dict 形态的 header 提取 (source_stamp_iso|None, frame_id, seq)。"""
    header = header or {}
    stamp = header.get("stamp")
    source_stamp = None
    if stamp:
        try:
            secs = float(stamp.get("secs", 0))
            nsecs = float(stamp.get("nsecs", 0))
            if secs > 0:
                source_stamp = _iso_utc(secs + nsecs / 1e9)
        except (TypeError, ValueError):
            source_stamp = None
    return source_stamp, header.get("frame_id"), header.get("seq")


def build_battery_sample(msg: dict, received_at: str) -> dict:
    """BatteryInfo 七字段逐值映射。无 Header：source_stamp 恒 None，只记录 receive time。"""
    return {
        "channel": "battery",
        "data": {field: msg.get(field) for field in BATTERY_FIELDS},
        "source_stamp": None,
        "frame_id": None,
        "seq": None,
        "received_at": received_at,
    }


def build_smog_sample(msg: dict, received_at: str) -> dict:
    """SmogStatus：raw/percentage/alarm + header（有 Header 时保留 source stamp/frame/seq）。"""
    source_stamp, frame_id, seq = _header_stamp(msg.get("header"))
    return {
        "channel": "smog",
        "data": {
            "raw_value": msg.get("raw_value"),
            "percentage": msg.get("percentage"),
            "alarm": msg.get("alarm"),
        },
        "source_stamp": source_stamp,
        "frame_id": frame_id,
        "seq": seq,
        "received_at": received_at,
    }


def build_thermal_sample(msg: dict, received_at: str) -> dict:
    """std_msgs/Float32：无 Header → 只记录 receive time，绝不伪造 source stamp。"""
    return {
        "channel": "thermal",
        "data": {"value": msg.get("data")},
        "source_stamp": None,
        "frame_id": None,
        "seq": None,
        "received_at": received_at,
    }


def build_robot_status_sample(msg: dict, received_at: str) -> dict:
    """igk_robot/RobotStatus：只映射消息类型真实存在的字段。

    消息类型不含 estop_active —— 缺失不推断、不填 false。
    """
    source_stamp, frame_id, seq = _header_stamp(msg.get("header"))
    return {
        "channel": "robot_status",
        "data": {field: msg.get(field) for field in ROBOT_STATUS_FIELDS},
        "source_stamp": source_stamp,
        "frame_id": frame_id,
        "seq": seq,
        "received_at": received_at,
    }


def build_odom_sample(msg: dict, received_at: str) -> dict:
    """odom 只作诊断（平面速度/角速度）；绝不冒充 map pose。"""
    source_stamp, frame_id, seq = _header_stamp(msg.get("header"))
    return {
        "channel": "odom",
        "data": {"linear": msg.get("linear"), "angular": msg.get("angular")},
        "source_stamp": source_stamp,
        "frame_id": frame_id,
        "seq": seq,
        "received_at": received_at,
    }


def build_map_meta_sample(msg: dict, received_at: str) -> dict:
    """OccupancyGrid 元信息（诊断用途；地图身份 checksum 来自配置，不从 topic 推断）。"""
    source_stamp, _, seq = _header_stamp(msg.get("header"))
    return {
        "channel": "map",
        "data": {
            "resolution": msg.get("resolution"),
            "width": msg.get("width"),
            "height": msg.get("height"),
        },
        "source_stamp": source_stamp,
        "frame_id": None,
        "seq": seq,
        "received_at": received_at,
    }


def build_path_meta_sample(msg: dict, received_at: str) -> dict:
    """nav_msgs/Path 元信息（诊断用途：规划路径点数）。"""
    source_stamp, frame_id, seq = _header_stamp(msg.get("header"))
    return {
        "channel": "path",
        "data": {"pose_count": msg.get("pose_count")},
        "source_stamp": source_stamp,
        "frame_id": frame_id,
        "seq": seq,
        "received_at": received_at,
    }


class _ThrottledLogger:
    """关键回调错误限频日志：同一回调每秒最多一条（防刷屏），异常绝不外泄。

    替代宽泛 `except: pass`——坏消息不得杀死 ROS adapter，但错误必须可观测。
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self._last = 0.0
        self._lock = threading.Lock()

    def __call__(self, exc: Exception) -> None:
        now = time.monotonic()
        with self._lock:
            if now - self._last >= 1.0:
                self._last = now
                logger.warning("%s: sample dropped (%r)", self.name, exc)


def occupancy_map_meta(msg) -> dict:
    """nav_msgs/OccupancyGrid → map_meta 输入 dict（纯函数，可无 ROS 测试）。

    R1-ROS-01：Header 必须从 msg.header 读取（不是 msg.info.header —— msg.info
    是 MapMetaData，只有 resolution/width/height/origin，没有 header 字段）。
    """
    h = msg.header
    return {
        "header": {
            "stamp": {"secs": h.stamp.secs, "nsecs": h.stamp.nsecs},
            "frame_id": h.frame_id,
            "seq": int(h.seq),
        },
        "resolution": msg.info.resolution,
        "width": msg.info.width,
        "height": msg.info.height,
    }


def map_meta_sample_from_msg(msg, received_at: str) -> dict:
    """Fake/真实 OccupancyGrid 消息 → map_meta 样本（回调级可测纯函数）。"""
    return build_map_meta_sample(occupancy_map_meta(msg), received_at)


def _location_cfg() -> dict:
    return {
        "expected_frame": os.environ.get("FIREBOT_POSE_FRAME_ID", "map").strip() or "map",
        "future_tolerance_s": _env_float("FIREBOT_POSE_FUTURE_TOLERANCE_S", 1.0),
        "max_age_s": _env_float("FIREBOT_POSE_MAX_AGE_S", 3.0),
        "amcl_xy_covariance_max": _env_float("FIREBOT_AMCL_XY_COVARIANCE_MAX", 0.25),
    }


def _iso_utc(sec: float) -> str:
    from datetime import datetime, timezone

    try:
        stamp = datetime.fromtimestamp(float(sec), tz=timezone.utc)
        return stamp.isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(timezone.utc).isoformat()


def quaternion_norm_ok(x, y, z, w) -> bool:
    try:
        fx, fy, fz, fw = float(x), float(y), float(z), float(w)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(v) for v in (fx, fy, fz, fw)):
        return False
    norm = math.sqrt(fx * fx + fy * fy + fz * fz + fw * fw)
    return abs(norm - 1.0) <= _QUATERNION_NORM_TOLERANCE


def yaw_from_quaternion(x, y, z, w) -> float | None:
    if not quaternion_norm_ok(x, y, z, w):
        return None
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def validate_pose_sample(data: dict, cfg: dict) -> tuple[dict | None, str | None]:
    """显式 Provider 的 ROS pose 样本校验（纯函数，无 rospy 依赖，负例全 fail-closed）。

    cfg: expected_frame / future_tolerance_s / max_age_s / amcl_xy_covariance_max / now
    返回 (canonical_sample, reject_reason)：
    - reason 非 None：样本不可信，调用方必须清除旧 canonical pose（invalid 不续命旧 LIVE）；
    - STALE 样本（旧 stamp）：接受但 localization_status=STALE，永不 LIVE。

    校验顺序固定：stamp 存在 → future → frame → x/y 有限 → quaternion 有效。
    """
    provider = data.get("provider")
    stamp = data.get("stamp") or {}
    try:
        secs = float(stamp.get("secs"))
        nsecs = float(stamp.get("nsecs", 0))
    except (TypeError, ValueError):
        return None, "MISSING_STAMP"
    # ROS1 header stamp (0,0) 表示未设置：与缺失同义，一律拒绝。
    if not math.isfinite(secs) or secs <= 0 or not math.isfinite(nsecs):
        return None, "MISSING_STAMP"
    now = float(cfg.get("now", time.time()))
    future_tolerance = float(cfg.get("future_tolerance_s", 1.0))
    max_age = float(cfg.get("max_age_s", 3.0))
    stamp_sec = secs + nsecs / 1e9
    if stamp_sec - now > future_tolerance:
        return None, "FUTURE_STAMP"
    frame_id = data.get("frame_id")
    expected_frame = cfg.get("expected_frame") or "map"
    if frame_id != expected_frame:
        return None, "WRONG_FRAME"
    pos = data.get("position") or {}
    try:
        x = float(pos.get("x"))
        y = float(pos.get("y"))
    except (TypeError, ValueError):
        return None, "MISSING_COORDINATE"
    if not (math.isfinite(x) and math.isfinite(y)):
        return None, "NON_FINITE_COORDINATE"
    q = data.get("orientation") or {}
    yaw = yaw_from_quaternion(q.get("x"), q.get("y"), q.get("z"), q.get("w"))
    if yaw is None:
        return None, "INVALID_QUATERNION"
    stale = stamp_sec < now - max_age
    if provider == PROVIDER_AMCL:
        # 收到消息不等于 OK：AMCL 必须有可解释的平面协方差且低于配置质量门。
        cov = data.get("covariance_xy")
        try:
            cov_value = float(cov) if cov is not None else None
        except (TypeError, ValueError):
            cov_value = None
        amcl_max = float(cfg.get("amcl_xy_covariance_max", 0.25))
        if cov_value is None or not math.isfinite(cov_value) or cov_value < 0:
            localization_status = "DEGRADED"
        elif cov_value > amcl_max:
            localization_status = "DEGRADED"
        elif stale:
            localization_status = "STALE"
        else:
            localization_status = "OK"
    elif provider == PROVIDER_CARTOGRAPHER:
        # PoseStamped 无 covariance/独立 quality source：LIVE 上限由后端判 UNVERIFIED。
        localization_status = "STALE" if stale else "OK"
    else:
        localization_status = "STALE" if stale else "UNKNOWN"
    return {
        "provider": provider,
        "position": {"x": x, "y": y, "theta": yaw},
        "frame_id": frame_id,
        "source_seq": data.get("seq"),
        "ros_stamp_iso": _iso_utc(stamp_sec),
        "bridge_received_at": data.get("bridge_received_at") or _iso_utc(now),
        "localization_status": localization_status,
        "covariance_xy": data.get("covariance_xy") if provider == PROVIDER_AMCL else None,
    }, None


def _build_components(rospy):
    """创建全部 pub/sub，逐项捕获成败，返回 {flags, providers, publish}。"""
    from .ros.interfaces import (
        TOPIC_ROS_BATTERY,
        TOPIC_ROS_COMMAND,
        TOPIC_ROS_FEEDBACK,
        TOPIC_ROS_LOCATION,
        TOPIC_ROS_SMOKE,
        TOPIC_ROS_STATUS,
        build_ros_command,
    )
    from .ros.ros_types import (
        BatteryInfo,
        OccupancyGrid,
        Odometry,
        Path,
        PoseStamped,
        PoseWithCovarianceStamped,
        RobotStatus,
        SmogStatus,
        StdFloat32,
        StdString,
    )

    flags = {"command_publisher": False, "feedback": False}
    providers: dict[str, bool] = {}
    publisher = None

    try:
        publisher = rospy.Publisher(TOPIC_ROS_COMMAND, StdString, queue_size=10)
        flags["command_publisher"] = True
    except Exception:  # noqa: BLE001
        pass

    def on_feedback(msg):
        try:
            fb = json.loads(msg.data)
            if isinstance(fb, dict):
                _emit({"type": "feedback", "feedback": fb})
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass

    try:
        rospy.Subscriber(TOPIC_ROS_FEEDBACK, StdString, on_feedback)
        flags["feedback"] = True
    except Exception:  # noqa: BLE001
        pass

    def on_float(channel, msg):
        try:
            _emit({"type": "provider", "channel": channel, "value": float(msg.data)})
        except Exception:  # noqa: BLE001
            pass

    for channel, topic in (("battery", TOPIC_ROS_BATTERY), ("smoke", TOPIC_ROS_SMOKE)):
        try:
            rospy.Subscriber(topic, StdFloat32, lambda m, c=channel: on_float(c, m))
            providers[channel] = True
        except Exception:  # noqa: BLE001
            providers[channel] = False

    def on_status(msg):
        try:
            data = json.loads(msg.data)
            if isinstance(data, dict):
                _emit(normalize_status(data))
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass

    try:
        rospy.Subscriber(TOPIC_ROS_STATUS, StdString, on_status)
        providers["status"] = True
    except Exception:  # noqa: BLE001
        providers["status"] = False

    def on_location(msg):
        try:
            data = json.loads(msg.data)
            if isinstance(data, dict):
                # 旧 placeholder 通道样本显式标注来源；父进程按 Provider 选择决定是否采纳。
                sample = dict(data)
                sample["provider"] = PROVIDER_PLACEHOLDER
                _emit({"type": "location", "location": sample})
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass

    try:
        rospy.Subscriber(TOPIC_ROS_LOCATION, StdString, on_location)
        providers["location"] = True
    except Exception:  # noqa: BLE001
        providers["location"] = False

    speed = {"linear": 0.0, "angular": 0.0}

    def on_odom(msg):
        try:
            # Mecanum：平面速度模长 = hypot(vx, vy)，纯横移不能被视为零线速度。
            vx = msg.twist.twist.linear.x
            vy = msg.twist.twist.linear.y
            speed["linear"] = math.hypot(vx, vy)
            speed["angular"] = msg.twist.twist.angular.z
            header = {
                "stamp": {"secs": msg.header.stamp.secs, "nsecs": msg.header.stamp.nsecs},
                "frame_id": msg.header.frame_id,
                "seq": int(msg.header.seq),
            }
            sample = build_odom_sample(
                {"header": header, "linear": speed["linear"], "angular": speed["angular"]},
                _iso_utc(time.time()),
            )
            _emit({"type": "telemetry", **sample})
        except Exception:  # noqa: BLE001
            pass

    # ---- 原车 typed provider 订阅（仅订阅，绝不重新打开串口/雷达/相机）----
    # BatteryInfo：7 字段无 Header
    def on_battery_typed(msg):
        try:
            data = {field: getattr(msg, field) for field in BATTERY_FIELDS}
            sample = build_battery_sample(data, _iso_utc(time.time()))
            _emit({"type": "telemetry", **sample})
        except Exception:  # noqa: BLE001
            pass

    def on_smog_typed(msg):
        try:
            h = msg.header
            data = {
                "header": {
                    "stamp": {"secs": h.stamp.secs, "nsecs": h.stamp.nsecs},
                    "frame_id": h.frame_id,
                    "seq": int(h.seq),
                },
                "raw_value": msg.raw_value,
                "percentage": msg.percentage,
                "alarm": msg.alarm,
            }
            sample = build_smog_sample(data, _iso_utc(time.time()))
            _emit({"type": "telemetry", **sample})
        except Exception:  # noqa: BLE001
            pass

    def on_thermal_typed(msg):
        try:
            sample = build_thermal_sample({"data": float(msg.data)}, _iso_utc(time.time()))
            _emit({"type": "telemetry", **sample})
        except Exception:  # noqa: BLE001
            pass

    def on_robot_status_typed(msg):
        try:
            h = msg.header
            data = {
                "header": {
                    "stamp": {"secs": h.stamp.secs, "nsecs": h.stamp.nsecs},
                    "frame_id": h.frame_id,
                    "seq": int(h.seq),
                }
            }
            for field in ROBOT_STATUS_FIELDS:
                data[field] = getattr(msg, field)
            sample = build_robot_status_sample(data, _iso_utc(time.time()))
            _emit({"type": "telemetry", **sample})
        except Exception:  # noqa: BLE001
            pass

    map_meta_log = _ThrottledLogger("map_typed")

    def on_map_typed(msg):
        try:
            # R1-ROS-01：Header 从 msg.header 读取（见 occupancy_map_meta），
            # 错误限频日志而非静默吞掉；坏消息不得杀死 adapter。
            sample = map_meta_sample_from_msg(msg, _iso_utc(time.time()))
            _emit({"type": "telemetry", **sample})
        except Exception as exc:  # noqa: BLE001 — 回调隔离 + 限频日志
            map_meta_log(exc)

    path_meta_log = _ThrottledLogger("path_typed")

    def on_path_typed(msg):
        try:
            data = {
                "header": {
                    "stamp": {"secs": msg.header.stamp.secs, "nsecs": msg.header.stamp.nsecs},
                    "frame_id": msg.header.frame_id,
                    "seq": int(msg.header.seq),
                },
                "pose_count": len(msg.poses),
            }
            sample = build_path_meta_sample(data, _iso_utc(time.time()))
            _emit({"type": "telemetry", **sample})
        except Exception as exc:  # noqa: BLE001 — 回调隔离 + 限频日志
            path_meta_log(exc)

    typed_providers = (
        ("/battery/status", BatteryInfo, on_battery_typed, "battery_typed"),
        ("/smog/status", SmogStatus, on_smog_typed, "smog_typed"),
        ("/thermal/max_temp", StdFloat32, on_thermal_typed, "thermal_typed"),
        ("/robot_status", RobotStatus, on_robot_status_typed, "robot_status_typed"),
        ("/map", OccupancyGrid, on_map_typed, "map_typed"),
        (
            "/move_base/HybridAstarGlobalPlanner/plan",
            Path,
            on_path_typed,
            "path_typed",
        ),
    )
    for topic, msg_type, handler, key in typed_providers:
        try:
            if msg_type is not None:
                rospy.Subscriber(topic, msg_type, handler)
                providers[key] = True
            else:
                providers[key] = False
        except Exception:  # noqa: BLE001
            providers[key] = False

    provider = _provider_config()
    loc_cfg = _location_cfg()

    def _emit_location(sample: dict | None, reason: str | None) -> None:
        # reason 非 None：样本被拒，父进程据此清除旧 canonical pose（fail-closed）。
        _emit({"type": "location", "location": sample, "reason": reason})

    def on_tracked(msg):
        try:
            h = msg.header
            data = {
                "provider": PROVIDER_CARTOGRAPHER,
                "frame_id": h.frame_id,
                "stamp": {"secs": h.stamp.secs, "nsecs": h.stamp.nsecs},
                "seq": int(h.seq),
                "position": {
                    "x": msg.pose.position.x,
                    "y": msg.pose.position.y,
                    "z": msg.pose.position.z,
                },
                "orientation": {
                    "x": msg.pose.orientation.x,
                    "y": msg.pose.orientation.y,
                    "z": msg.pose.orientation.z,
                    "w": msg.pose.orientation.w,
                },
                "bridge_received_at": _iso_utc(time.time()),
            }
            sample, reason = validate_pose_sample(data, {**loc_cfg, "now": time.time()})
            if sample is not None:
                sample["linear"] = speed["linear"]
                sample["angular"] = speed["angular"]
            _emit_location(sample, reason)
        except Exception:  # noqa: BLE001 — 提取失败=样本未入栈（fail-closed）
            pass

    def on_amcl(msg):
        try:
            h = msg.header
            cov = list(msg.pose.covariance)
            cov_xy = max(cov[0], cov[7]) if len(cov) >= 8 else None
            data = {
                "provider": PROVIDER_AMCL,
                "frame_id": h.frame_id,
                "stamp": {"secs": h.stamp.secs, "nsecs": h.stamp.nsecs},
                "seq": int(h.seq),
                "position": {
                    "x": msg.pose.pose.position.x,
                    "y": msg.pose.pose.position.y,
                    "z": msg.pose.pose.position.z,
                },
                "orientation": {
                    "x": msg.pose.pose.orientation.x,
                    "y": msg.pose.pose.orientation.y,
                    "z": msg.pose.pose.orientation.z,
                    "w": msg.pose.pose.orientation.w,
                },
                "covariance_xy": cov_xy,
                "bridge_received_at": _iso_utc(time.time()),
            }
            sample, reason = validate_pose_sample(data, {**loc_cfg, "now": time.time()})
            if sample is not None:
                sample["linear"] = speed["linear"]
                sample["angular"] = speed["angular"]
            _emit_location(sample, reason)
        except Exception:  # noqa: BLE001 — 提取失败=样本未入栈（fail-closed）
            pass

    # /odom 诊断订阅保持；typed location 订阅严格按显式 Provider 选择（默认 none 不订阅，
    # 绝不双 Provider 同时订阅/抢占）。订阅失败不能导致 child 异常退出。
    try:
        if Odometry is not None:
            rospy.Subscriber("/odom", Odometry, on_odom)
    except Exception:  # noqa: BLE001
        pass
    if provider == PROVIDER_CARTOGRAPHER:
        try:
            if PoseStamped is not None:
                rospy.Subscriber("/tracked_pose", PoseStamped, on_tracked)
                providers["cartographer_tracked_pose"] = True
        except Exception:  # noqa: BLE001
            providers["cartographer_tracked_pose"] = False
    elif provider == PROVIDER_AMCL:
        try:
            if PoseWithCovarianceStamped is not None:
                rospy.Subscriber("/amcl_pose", PoseWithCovarianceStamped, on_amcl)
                providers["amcl_pose"] = True
        except Exception:  # noqa: BLE001
            providers["amcl_pose"] = False

    def publish_command(command):
        payload = json.dumps(build_ros_command(command), ensure_ascii=False)
        publisher.publish(StdString(data=payload))

    return {"flags": flags, "providers": providers, "publish": publish_command}


def _stdin_reader(rospy, comp):
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(msg, dict) or msg.get("type") != "command":
            continue
        try:
            comp["publish"](msg.get("command") or {})
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    rospy = _import_rospy()
    if rospy is None:
        _emit({"type": "ready", "ok": False, "reason": "ROSPY_IMPORT_FAILED",
               "command_publisher": False, "feedback": False, "providers": {}})
        return 1

    def _on_signal(signum, frame):
        try:
            rospy.signal_shutdown("signal")
        except Exception:  # noqa: BLE001
            pass

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    try:
        rospy.init_node("firebot_bridge_ros_adapter", anonymous=True, disable_signals=True)
    except Exception as exc:  # noqa: BLE001
        _emit({"type": "ready", "ok": False, "reason": "NODE_INIT_FAILED:" + type(exc).__name__,
               "command_publisher": False, "feedback": False, "providers": {}})
        return 1

    comp = _build_components(rospy)
    _emit({"type": "ready", "ok": True,
           "command_publisher": comp["flags"]["command_publisher"],
           "feedback": comp["flags"]["feedback"],
           "providers": comp["providers"]})

    threading.Thread(target=_stdin_reader, args=(rospy, comp), daemon=True).start()
    rospy.spin()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

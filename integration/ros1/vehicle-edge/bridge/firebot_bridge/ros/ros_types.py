"""真实 ROS message 类（禁止字符串类名）。

rospy.Publisher/Subscriber 必须使用真实 import 的 message class，而非
"std_msgs/String" 之类的字符串。rospy 不可用时（非 ROS 环境/单测）所有类为 None。
原车自定义消息（battery_sdk/smog_detect/igk_robot）只在车辆 ROS workspace 内可用：
本机/单测环境全部落入 None 分支，对应 typed provider 订阅不建立。
"""
from __future__ import annotations

try:
    from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
    from nav_msgs.msg import OccupancyGrid, Odometry, Path
    from std_msgs.msg import Float32 as StdFloat32
    from std_msgs.msg import String as StdString

    _ROS_TYPES_OK = True
except Exception:  # noqa: BLE001 — rospy 未安装
    StdFloat32 = None
    StdString = None
    Odometry = None
    PoseStamped = None
    PoseWithCovarianceStamped = None
    OccupancyGrid = None
    Path = None
    _ROS_TYPES_OK = False

# 原车自定义消息（不在本机：车辆 workspace 才有）
try:
    from battery_sdk.msg import BatteryInfo
except Exception:  # noqa: BLE001
    BatteryInfo = None
try:
    from smog_detect.msg import SmogStatus
except Exception:  # noqa: BLE001
    SmogStatus = None
try:
    from igk_robot.msg import RobotStatus
except Exception:  # noqa: BLE001
    RobotStatus = None

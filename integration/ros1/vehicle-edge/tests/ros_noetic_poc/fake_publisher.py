#!/usr/bin/env python3
"""R002-R11 Phase C｜Fake Publisher（仅测试环境；绝不连接实车/真实 ROS Master/传感器/硬件）。

以 rospy 真实 message class 发布合成消息到车辆侧真实 topic/type
（ROS1实车接口基线 + bridge 合同）：

  /amcl_pose        geometry_msgs/PoseWithCovarianceStamped（AMCL 场景）
  /tracked_pose     geometry_msgs/PoseStamped（Cartographer 场景）
  /odom             nav_msgs/Odometry（Mecanum vx/vy/wz）
  /map              nav_msgs/OccupancyGrid
  /battery/status   battery_sdk/BatteryInfo（POC 合成 msg，字段合同与 bridge 一致）
  /smog/status      smog_detect/SmogStatus
  /robot_status     igk_robot/RobotStatus
  /thermal/max_temp std_msgs/Float32
  /move_base/HybridAstarGlobalPlanner/plan  nav_msgs/Path
  /firebot_bridge/{battery,smoke}           std_msgs/Float32（placeholder 通道）
  /firebot_bridge/{status,location}         std_msgs/String（placeholder 通道）
  /firebot_bridge/command_feedback          std_msgs/String

stdin 协议（newline JSON）：{"type":"pub","scenario":"<name>"} → 发布完成输出
FAKE_PUB_DONE\\t<name>。同时订阅 /firebot_bridge/command（StdString），收到即输出
FAKE_PUB_CMD\\t<payload>（命令发布回路证据）。发布前等待 subscriber 连接（≤5s）。
"""
from __future__ import annotations

import json
import sys
import time

import rospy
from geometry_msgs.msg import Point, PoseStamped, PoseWithCovarianceStamped, Quaternion
from nav_msgs.msg import MapMetaData, OccupancyGrid, Odometry, Path
from std_msgs.msg import Float32, Header, String

from battery_sdk.msg import BatteryInfo
from igk_robot.msg import RobotStatus
from smog_detect.msg import SmogStatus

GOOD_QUAT = (0.0, 0.0, 0.0, 1.0)


def _header(seq: int = 0, frame: str = "map", stamp=None) -> Header:
    h = Header()
    h.seq = seq
    h.frame_id = frame
    h.stamp = rospy.Time.now() if stamp is None else stamp
    return h


class FakePublisher:
    def __init__(self) -> None:
        self.pubs = {
            "amcl": rospy.Publisher("/amcl_pose", PoseWithCovarianceStamped, queue_size=10),
            "tracked": rospy.Publisher("/tracked_pose", PoseStamped, queue_size=10),
            "odom": rospy.Publisher("/odom", Odometry, queue_size=10),
            "map": rospy.Publisher("/map", OccupancyGrid, queue_size=5),
            "battery_typed": rospy.Publisher("/battery/status", BatteryInfo, queue_size=10),
            "smog_typed": rospy.Publisher("/smog/status", SmogStatus, queue_size=10),
            "robot_status": rospy.Publisher("/robot_status", RobotStatus, queue_size=10),
            "thermal": rospy.Publisher("/thermal/max_temp", Float32, queue_size=10),
            "path": rospy.Publisher(
                "/move_base/HybridAstarGlobalPlanner/plan", Path, queue_size=5
            ),
            "ph_battery": rospy.Publisher("/firebot_bridge/battery", Float32, queue_size=10),
            "ph_smoke": rospy.Publisher("/firebot_bridge/smoke", Float32, queue_size=10),
            "ph_status": rospy.Publisher("/firebot_bridge/status", String, queue_size=10),
            "ph_location": rospy.Publisher("/firebot_bridge/location", String, queue_size=10),
            "feedback": rospy.Publisher(
                "/firebot_bridge/command_feedback", String, queue_size=10
            ),
        }
        rospy.Subscriber("/firebot_bridge/command", String, self._on_command)

    def _on_command(self, msg: String) -> None:
        print(f"FAKE_PUB_CMD\t{msg.data}", flush=True)

    def _publish(self, key: str, msg, timeout: float = 5.0) -> None:
        pub = self.pubs[key]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and pub.get_num_connections() == 0:
            time.sleep(0.05)
        pub.publish(msg)

    # ---- AMCL（PoseWithCovarianceStamped）----
    def _amcl(self, x=1.0, y=2.0, cov_xy=0.05, frame="map", seq=1, stamp=None,
              quat=GOOD_QUAT):
        m = PoseWithCovarianceStamped()
        m.header = _header(seq, frame, stamp)
        m.pose.pose.position = Point(x=x, y=y, z=0.0)
        m.pose.pose.orientation = Quaternion(*quat)
        m.pose.covariance = [0.0] * 36
        m.pose.covariance[0] = cov_xy
        m.pose.covariance[7] = cov_xy
        return m

    def sc_amcl_good(self) -> None:
        self._publish("amcl", self._amcl())

    def sc_amcl_missing_stamp(self) -> None:
        self._publish("amcl", self._amcl(stamp=rospy.Time(0, 0)))

    def sc_amcl_future(self) -> None:
        self._publish("amcl", self._amcl(stamp=rospy.Time.now() + rospy.Duration(3600)))

    def sc_amcl_wrong_frame(self) -> None:
        self._publish("amcl", self._amcl(frame="odom"))

    def sc_amcl_nan(self) -> None:
        self._publish("amcl", self._amcl(x=float("nan")))

    def sc_amcl_bad_quat(self) -> None:
        self._publish("amcl", self._amcl(quat=(0.0, 0.0, 0.0, 0.0)))

    def sc_amcl_high_cov(self) -> None:
        self._publish("amcl", self._amcl(cov_xy=9.0))

    def sc_amcl_stale(self) -> None:
        self._publish("amcl", self._amcl(stamp=rospy.Time.now() - rospy.Duration(10.0)))

    # ---- Cartographer（PoseStamped）----
    def _tracked(self, frame="map", seq=1, stamp=None):
        m = PoseStamped()
        m.header = _header(seq, frame, stamp)
        m.pose.position = Point(x=7.5, y=8.5, z=0.0)
        m.pose.orientation = Quaternion(*GOOD_QUAT)
        return m

    def sc_tracked_good(self) -> None:
        self._publish("tracked", self._tracked())

    def sc_tracked_wrong_frame(self) -> None:
        self._publish("tracked", self._tracked(frame="odom"))

    # ---- Odometry（Mecanum：平面速度模长 = hypot(vx, vy)）----
    def sc_odom_mecanum(self) -> None:
        m = Odometry()
        m.header = _header(seq=2, frame="odom")
        m.child_frame_id = "base_link"
        m.twist.twist.linear.x = 0.3
        m.twist.twist.linear.y = 0.4
        m.twist.twist.angular.z = 0.5
        self._publish("odom", m)

    # ---- OccupancyGrid（meta 只读；身份绝不经 topic 推断）----
    def _grid(self, frame="map"):
        m = OccupancyGrid()
        m.header = _header(seq=42, frame=frame)
        m.info = MapMetaData()
        m.info.resolution = 0.05
        m.info.width = 640
        m.info.height = 480
        m.data = [0] * (640 * 480)
        return m

    def sc_map_grid(self) -> None:
        self._publish("map", self._grid())

    def sc_map_wrong_frame(self) -> None:
        self._publish("map", self._grid(frame="odom_laser"))

    # ---- 原车 typed（POC 合成 msg，字段合同与 bridge 一致）----
    def sc_battery_typed(self) -> None:
        m = BatteryInfo()
        m.battery_percentage = 86.0
        m.battery_voltage = 48.2
        m.battery_current = -2.1
        m.battery_temperature = 31.5
        m.battery_capacity = 60.0
        m.battery_charge_state = 1
        m.battery_cycle_count = 12
        self._publish("battery_typed", m)

    def sc_smog_typed(self) -> None:
        m = SmogStatus()
        m.header = _header(seq=3, frame="map")
        m.raw_value = 0.4
        m.percentage = 1.2
        m.alarm = False
        self._publish("smog_typed", m)

    def sc_robot_status_typed(self) -> None:
        m = RobotStatus()
        m.header = _header(seq=4, frame="map")
        m.control_mode = "AUTO"
        m.mode_str = "patrol"
        for f in ("odom_x", "odom_y", "odom_yaw", "odom_vx", "odom_vy", "odom_wz",
                  "cmd_vx", "cmd_vy", "cmd_wz"):
            setattr(m, f, 0.0)
        self._publish("robot_status", m)

    def sc_thermal_typed(self) -> None:
        self._publish("thermal", Float32(data=61.5))

    def sc_path_typed(self) -> None:
        m = Path()
        m.header = _header(seq=5, frame="map")
        for i in range(3):
            p = PoseStamped()
            p.header = _header(seq=i, frame="map")
            p.pose.position = Point(x=float(i), y=0.0, z=0.0)
            p.pose.orientation = Quaternion(*GOOD_QUAT)
            m.poses.append(p)
        self._publish("path", m)

    # ---- placeholder 通道（车辆侧程序契约）----
    def sc_placeholder_battery(self) -> None:
        self._publish("ph_battery", Float32(data=87.5))

    def sc_placeholder_smoke(self) -> None:
        self._publish("ph_smoke", Float32(data=12.3))

    def sc_placeholder_status(self) -> None:
        payload = json.dumps(
            {"mode": "patrol", "estop_active": True, "active_task_id": "t-42"}
        )
        self._publish("ph_status", String(data=payload))

    def sc_placeholder_status_badtype(self) -> None:
        payload = json.dumps({"mode": "patrol", "estop_active": "false"})
        self._publish("ph_status", String(data=payload))

    def sc_placeholder_location(self) -> None:
        payload = json.dumps({"x": 1.0, "y": 2.0, "theta": 0.0})
        self._publish("ph_location", String(data=payload))

    def sc_feedback_good(self) -> None:
        payload = json.dumps({"command_id": "cmd-1", "state": "ACCEPTED"})
        self._publish("feedback", String(data=payload))

    def sc_feedback_badjson(self) -> None:
        self._publish("feedback", String(data="this is not json {{{"))

    def run(self, name: str) -> None:
        fn = getattr(self, f"sc_{name}", None)
        if fn is None:
            print(f"FAKE_PUB_UNKNOWN\t{name}", flush=True)
            return
        fn()
        print(f"FAKE_PUB_DONE\t{name}", flush=True)


def main() -> None:
    rospy.init_node("firebot_r002_fake_publisher", anonymous=False)
    fp = FakePublisher()
    print("FAKE_PUB_READY", flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(req, dict) and req.get("type") == "pub":
            fp.run(str(req.get("scenario", "")))


if __name__ == "__main__":
    main()

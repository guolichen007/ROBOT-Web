# POC-only fake message（R002-R11 Phase C，仅测试环境）。
# 字段与 firebot_bridge.ros_adapter.ROBOT_STATUS_FIELDS 字段合同一致
# （消息类型不含 estop_active —— bridge 不推断、不填 false）。
# 实车 msg 定义只在车辆 ROS workspace 内可用；本定义禁止用于实车。
std_msgs/Header header
string control_mode
string mode_str
float64 odom_x
float64 odom_y
float64 odom_yaw
float64 odom_vx
float64 odom_vy
float64 odom_wz
float64 cmd_vx
float64 cmd_vy
float64 cmd_wz

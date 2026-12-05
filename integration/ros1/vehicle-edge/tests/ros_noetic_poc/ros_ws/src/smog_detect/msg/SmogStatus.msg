# POC-only fake message（R002-R11 Phase C，仅测试环境）。
# 字段与 firebot_bridge.ros_adapter.build_smog_sample 字段合同一致。
# 实车 msg 定义只在车辆 ROS workspace 内可用；本定义禁止用于实车。
std_msgs/Header header
float32 raw_value
float32 percentage
bool alarm

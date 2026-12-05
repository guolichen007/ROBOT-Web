# POC-only fake message（R002-R11 Phase C，仅测试环境）。
# 字段与 firebot_bridge.ros_adapter.BATTERY_FIELDS 字段合同一致。
# 实车 msg 定义只在车辆 ROS workspace 内可用；本定义禁止用于实车。
float32 battery_percentage
float32 battery_voltage
float32 battery_current
float32 battery_temperature
float32 battery_capacity
int8 battery_charge_state
int32 battery_cycle_count

# VEHICLE_CAPABILITY_MATRIX（车辆能力分级矩阵）

**日期：2026-12-03**　**来源：`GET /api/v1/robots/{id}/vehicle-capabilities`（隔离测试栈，代码 `1bc3a85` 之后）**
**原始数据：`g4/capabilities-R001.json`、`g4/capabilities-R002.json`**

分级（只能由证据单调升级）：
- **UNKNOWN**：无任何声明
- **DECLARED**：车端能力报文 / 平台登记声明支持，未经独立验证（车端自报最多到这一级）
- **CONTRACT_VERIFIED**：平台侧独立合同测试登记（`RobotIntegrationProfile.*_contract_verified`，**MOCK 源忽略**）
- **FIELD_VERIFIED**：实车现场验证记录（`RobotSensorProfile.verified_at`），且必须先有声明

> 重要：测试栈的 R001/R002 是**模拟数据源（MOCK）**，下表的 DECLARED 来自种子数据，不是真实车辆的能力报文。真实车辆在本轮**未接触**，因此真实车辆的能力全部视为 **UNKNOWN**，直到车端上报能力并完成合同/现场验证。

## 1. 底盘 / 导航 / 传感器

| 能力项 | 键 | 测试栈 R001 | 测试栈 R002 | 真实车辆（本轮） | 升级到 CONTRACT_VERIFIED 需要 | 升级到 FIELD_VERIFIED 需要 |
|---|---|---|---|---|---|---|
| 四舵轮 | chassis.four_wheel_steer | UNKNOWN | UNKNOWN | UNKNOWN | 车端声明 + 控制合同测试 | 现场运动测试 |
| 原地旋转 | chassis.rotate_in_place | UNKNOWN | UNKNOWN | UNKNOWN | 同上 | 同上 |
| 前进 | chassis.forward | DECLARED | DECLARED | UNKNOWN | 同上 | 同上 |
| 后退 | chassis.reverse | UNKNOWN | UNKNOWN | UNKNOWN | 同上 | 同上 |
| 横移 | chassis.lateral | UNKNOWN | UNKNOWN | UNKNOWN | 同上 | 同上 |
| 旋转与运动组合 | chassis.combined_motion | UNKNOWN | UNKNOWN | UNKNOWN | 同上 | 同上 |
| 导航 | navigation.navigate | DECLARED | DECLARED | UNKNOWN | 控制合同（目标下发/ACK/反馈/取消） | 现场导航到点 |
| 定位 | navigation.localization | UNKNOWN | UNKNOWN | UNKNOWN | 位姿上报合同（frame/时间戳/协方差） | 现场定位精度 |
| 地图加载 | navigation.map_load | UNKNOWN | UNKNOWN | UNKNOWN | SceneLoad 回执合同 | 现场加载 C01 地图 |
| 地图 checksum | navigation.map_checksum | UNKNOWN | UNKNOWN | UNKNOWN | map_contract（checksum 回报） | 现场对比 |
| 路线执行 | navigation.route_execution | DECLARED | DECLARED | UNKNOWN | Mission 合同（航点反馈） | 现场整条路线 |
| HOME | navigation.home | DECLARED | DECLARED | UNKNOWN | 控制合同 | 现场回 HOME |
| 前雷达 | sensor.front_lidar | UNKNOWN | UNKNOWN | UNKNOWN | — | 传感器现场记录 |
| 后雷达 | sensor.rear_lidar | UNKNOWN | UNKNOWN | UNKNOWN | — | 同上 |
| IMU | sensor.imu | UNKNOWN | UNKNOWN | UNKNOWN | — | 同上 |
| RGB 相机 | sensor.roof_rgb | DECLARED | DECLARED | UNKNOWN | — | 同上（画面 + 时间戳） |
| 热成像 | sensor.roof_thermal | DECLARED | DECLARED | UNKNOWN | — | 同上（温度标定） |
| 电池 | sensor.battery | UNKNOWN | UNKNOWN | UNKNOWN | — | 同上 |
| 烟雾 | sensor.smoke | DECLARED | DECLARED | UNKNOWN | — | 同上（单位与量程标定） |

传感器类没有"合同测试"一级的平台登记字段，只能从 DECLARED 直接到 FIELD_VERIFIED（需现场记录）。

## 2. 机械执行器（全部不可控）

| 设备 | 键 | 动作 | 级别（测试栈） | control_state | 可控 |
|---|---|---|---|---|---|
| 防火罩 | fire_shield | open / stop / close | UNKNOWN | DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED | **否** |
| 伸缩杆 | mast | extend / retract / stop | UNKNOWN | NOT_IMPLEMENTED | **否** |
| 水阀 | water_valve | open / close | UNKNOWN | NOT_IMPLEMENTED | **否** |
| 前升降 | front_lift | up / down / stop | UNKNOWN | NOT_IMPLEMENTED | **否** |
| 后升降 | rear_lift | up / down / stop | UNKNOWN | NOT_IMPLEMENTED | **否** |
| 门帘 | curtain | expand / retract / stop | UNKNOWN | NOT_IMPLEMENTED | **否** |

每台设备 9 项合同字段全部 **NOT_VERIFIED**：命令 · ACK · 反馈 · 开限位 · 关限位 · 互锁 · 超时 · 停止方式 · 故障状态。
`controllable=false` 在代码中恒成立，不因车端声明而改变。巡检计划动作序列禁止任何消防设备动作（`ACTION_FIRE_DEVICE_FORBIDDEN`）。

## 3. 巡检动作与能力的对应（G3）

| 动作 | 所需能力 | 能力 < DECLARED 时 |
|---|---|---|
| CAPTURE_RGB | sensor.roof_rgb | 标注 CAPABILITY_UNKNOWN（允许保存草稿，不假定可执行） |
| CAPTURE_THERMAL | sensor.roof_thermal | 同上 |
| READ_SENSOR | sensor.smoke | 同上 |
| WAIT / OPERATOR_CONFIRM / MARK_POINT | 无 | — |

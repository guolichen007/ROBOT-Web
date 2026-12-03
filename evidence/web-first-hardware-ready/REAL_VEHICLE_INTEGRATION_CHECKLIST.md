# REAL_VEHICLE_INTEGRATION_CHECKLIST（真实车辆接入准备清单）

**日期：2026-12-03**　**当前门禁：REAL_CONTROL=NO-GO · DOWNLINK=false · DOWNLINK_ALLOWLIST=[] · SCHEDULE_EXECUTION=PREVIEW_ONLY**

本清单列出"Web 端已经准备好什么"和"实车接入前还缺什么"。打 ✅ 的只表示 **Web/平台侧已具备且有本地测试**；**任何一项都不代表实车已验证**。每一阶段都需要 OWNER 当前明确授权后才能开始。

## A. Web / 平台侧已就绪（本轮）

| # | 项 | 状态 | 依据 |
|---|---|---|---|
| A1 | 统一 VehicleAdapter 接口（读 7 / 写 4），不新增下行路径 | ✅ 合同层 | `vehicle_adapter.py`，35 项测试 |
| A2 | 真实车辆写方法恒 REAL_CONTROL_NOT_AUTHORIZED（零副作用） | ✅ | `test_every_real_write_is_refused_with_zero_side_effects` |
| A3 | 统一结果结构 + JSON Schema + 正反样例 | ✅ | `vehicle-adapter.schema.json` |
| A4 | 执行状态区分（HTTP 接收 ≠ 服务端接受 ≠ 车端 ACK ≠ 执行 ≠ 完成 ≠ 未知） | ✅ | `EXECUTION_STATES` |
| A5 | 结果未知禁止盲目重发运动命令 | ✅ | `retry_decision` |
| A6 | 新鲜度 FRESH/STALE/OFFLINE/UNKNOWN；急停 NULL=UNKNOWN | ✅ | `freshness` / `estop_display` |
| A7 | 上行准入（错车/boot/seq/过期/未来）与下行合法性判定 | ✅ 判定函数 | `message_admissible` / `command_admissible` |
| A8 | 能力分级（MOCK 不升级合同级） | ✅ | `vehicle_capabilities.py`，`1bc3a85` |
| A9 | 机构 9 项合同逐项 NOT_VERIFIED，恒不可控 | ✅ | 能力矩阵 |
| A10 | 场景巡检计划冻结场景身份与路线快照 | ✅ | G3 |
| A11 | 任务进度只来自车端反馈；状态语义不折叠 | ✅ | G5 `progress.py` |
| A12 | 报告分类（SIM 不冒充真实）、源时间 + 服务端接收时间、无数据=未采集 | ✅ | G5 报告 |
| A13 | 视频连接分级（已登记→源可达→传输中→已收到画面→过期/离线） | ✅ 前端 | `VideoCard.vue` |
| A14 | 地图编辑器发布前检查：规划器可达性/车体扫掠 NOT_VERIFIED、现场验证 NOT_RUN | ✅ | G1 |

## B. 实车接入前必须完成（未开始，需 OWNER 授权）

### B1 车端身份与会话
- [ ] 车端上报 `vehicle_id` + `boot_id` + 单调 `seq` + `source_timestamp`（时钟同步方式确认：NTP/PTP）
- [ ] online/boot 会话报文（BOOT_SESSION）定义与重启后会话重建流程
- [ ] 车端能力报文：真实传感器/底盘/导航能力（替代当前 MOCK 种子）

### B2 合同测试（升级 CONTRACT_VERIFIED）
- [ ] 控制合同：目标下发 → ACK（接受/拒绝/不支持）→ 执行反馈 → 完成/失败，含超时与过期命令
- [ ] 地图合同：SceneLoad 请求 → 回执 → 车端报告已加载 map checksum 与 scene_digest 一致
- [ ] Mission 合同：航点 index/total 反馈、STOP/PASS_THROUGH 语义、取消（CANCEL_REQUESTED → 车端确认 → CANCELLED）
- [ ] 合同测试结果由平台侧独立登记（非 MOCK 源）

### B3 C01 地图
- [ ] 登记 corp NAV 地图 `nav_map_checksum`（当前 null）
- [ ] 在 C01 DRAFT `corp-c01-webedit-01` 上完成点位/路线，**OWNER 授权后**发布
- [ ] 规划器可达性（move_base 全局规划）与车体扫掠验证（1 m 名义作业净距的实测值）

### B4 现场验证（升级 FIELD_VERIFIED）
- [ ] 每个传感器：画面/数据 + 时间戳 + 标定（热成像温度、烟雾单位与量程）→ 登记 `RobotSensorProfile.verified_at`
- [ ] 底盘：前进/后退/横移/原地旋转/组合运动 现场测试
- [ ] 导航：到点、整条路线、回 HOME
- [ ] 急停：硬件急停独立回路验证；软件停止/导航停止/运动停止分别验证

### B5 机构（防火罩等）
- [ ] 每台设备 9 项：命令 · ACK · 反馈 · 开限位 · 关限位 · 互锁 · 超时 · 停止方式 · 故障状态
- [ ] 消防设备动作独立审批流程（不进入自动巡检序列）

### B6 打开下行（最后一步）
- [ ] RealVehicleAdapter 写方法实现（独立合同评审 + 代码评审）
- [ ] `DOWNLINK_ALLOWLIST` 只加单台目标车辆；`DOWNLINK=true` 仅在现场有人值守时
- [ ] 回滚方案：一键 `DOWNLINK=false` + freeze_state，已演练

## C. 明确不做 / 不可替代

- 浏览器或普通 MQTT **不是**唯一安全链路，硬件急停必须独立
- mock / 合同测试通过 ≠ 实车证明；本地通过 ≠ GitHub CI 通过
- firebot-vehicle-02 不作为本轮任何场景加载或任务执行目标

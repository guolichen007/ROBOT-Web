# Firebot V2.1 最小场景与任务执行合同 · VM CC 交接（2.1.0-draft.3，未冻结）

机器可读入口：[handoff.json](handoff.json)（Schema 与各向量文件的 SHA256、核心合同清单、规则函数、1.3 线缆映射）。
只需实现 **core** 层即可开始基础导航联调；`DeviceOperation`、`AlarmEvent` 为 extension，**不阻塞**导航联调。
`VehicleSnapshot` 中 `smoke`/`temperature_c`/`devices` 已改为可选，无真实来源时直接不发。

## 车端（SIM 执行适配）必须做到

1. **场景加载**：收到 `SceneLoadRequest` 后，回执 `SceneLoadReceipt` 必须原样回传 `load_id`、本车 `vehicle_id`、当前 `boot_id`，`loaded_at`/`reported_at` 位于请求的 `issued_at..expires_at` 窗口内。用例：`vectors/SceneLoadReceipt.vectors.json#confirm_cases`。
2. **任务反馈**：每条 `MissionFeedback` 带下发时的 `command_id` 与 `execution_gen`；`seq` 在 boot 内单调递增；`waypoint_total` 与下发一致、`waypoint_index` 不回退；`EXECUTING/WAITING_OBSTACLE/SUCCEEDED` 必须带真实 nav `goal_id`，同一航点 goal 不变，换航点可换 goal。用例：`vectors/MissionFeedback.vectors.json#apply_cases`。
3. **状态迁移**：`DISPATCHED→ACCEPTED|REJECTED`；`ACCEPTED→EXECUTING|WAITING_OBSTACLE|PAUSED|FAILED|CANCELLED`；`EXECUTING→…|SUCCEEDED`；不得从 `EXECUTING` 回到 `ACCEPTED`，`ACCEPTED` 不得直达 `SUCCEEDED`。
4. **续巡**：平台以 `execution_gen+1` 和新 `command_id` 重新下发；旧代次/旧 command 的迟到反馈被平台丢弃。
5. **新鲜度**：`observed_at` 距平台时钟超过 10 s 视为过期，超前 2 s 视为未来，均丢弃。

## draft.3 对车端的新增要求

6. 每个航点（含 PASS_THROUGH 经过点）按序上报，`waypoint_index` 每次至多 +1；每个航点使用新的 nav `goal_id`，不得复用。
7. 只在最后一个航点上报 `SUCCEEDED`，并附 `final_pose` 与 `stationary: true`；平台还会用自己的快照确认到位与静止。
8. 快照需带实测 `motion`（静止/运动及观测时间），LIVE 位姿需带当前 `map_checksum`。
9. 场景回执只对平台最近一次 `SceneLoadRequest` 有效；之前的回执会被丢弃。用例：`SceneLoadReceipt.vectors.json#state_cases`、`MissionFeedback.vectors.json#success_cases`。

## WEB-R1C 平台侧收紧（合同版本号不变，仍 draft.3；对车端的影响）

10. 成功确认要求 `motion.observed_at` 本身新鲜（≤2 s）、不超前、且晚于 SUCCEEDED 声明时刻；只上报一次“静止”不再长期有效（`MOTION_STALE` / `MOTION_FROM_FUTURE` / `MOTION_PREDATES_CLAIM`）。
11. 位姿观测超前平台时钟 2 s 以上一律不作为证据（`POSE_FROM_FUTURE`）；准入时位姿观测本身须 ≤5 s，快照新生成但位姿旧同样拒绝（`POSE_STALE`）。
12. SUCCEEDED 必须出现在下发路线的最后一个航点（`waypoint_index` 等于路线末点 index，`waypoint_total` 与路线长度一致），且 mission/command/代次/车辆/环境与请求完全一致（`TARGET_WAYPOINT_NOT_REACHED` / `MISSION_IDENTITY_MISMATCH`）。用例：`MissionFeedback.vectors.json#success_cases` 与 `OperationReadiness.vectors.json#admission_cases` 中 `R1C_*`。

## WEB-R4 平台侧收紧（合同版本号不变，仍 draft.3；仅增可选字段；对车端的影响）

13. 终态静止证据 = 至少 3 帧独立 location：同一当前 boot、任务导航地图（map_code + map_checksum）、`seq` 与观测时间严格递增、`linear_speed`/`angular_speed` 均为有限数且 <0.01、全部晚于 SUCCEEDED 声明、最新 ≤2 s。**location 必须携带真实速度**，否则永远停留在“待终态确认”（`STATIONARY_EVIDENCE_*`）。
14. 导航地图身份 = `map_code + map_checksum`，任务请求冻结 `nav_map_code`；同 checksum 不同 code 视为不同地图（`NAV_MAP_MISMATCH`）。
15. MissionFeedback 的 `boot_id` 必须是车辆**当前**启动会话；重启后旧会话反馈一律拒绝（`BOOT_NOT_CURRENT`），平台把原任务置为“待人工核实”。
16. 未启动的任务可直接回 `CANCELLED`；请求过期后不得再 `ACCEPTED`（`MISSION_EXPIRED`）。加载回执在请求过期后到达不确认（`RECEIPT_RECEIVED_AFTER_EXPIRY`）。
17. 闭合路线快照已含回到起点的末航点（`closing: true`，STOP），只跑一圈；`corridor_refs` 若执行器不能遵守须在能力声明中写明，平台据此拒绝。用例：各向量文件中 `R4_*`。详见 `docs/技术合同/web-v2.1/R4_CONTRACT_AMENDMENT.md`。

## WEB-R4-HF1 平台侧收紧（仍 draft.3）

18. 静止证据帧须符合 ≤10 Hz 合同：相邻帧观测间隔 ≥50 ms，3 帧跨度 ≥180 ms，服务器接收时间合法（不超前、不早于观测、延迟 ≤2 s、不逆序）。用例 `HF1_*`。
19. 车端报告 FAILED / REJECTED / CANCELLED 后，平台须看到车辆静止（第 13、18 条）才结束任务并放行新任务；否则任务处于“待人工核实”。未领取过期同理。

## 需 VM CC 确认（回填即冻结候选）

| # | 问题 | 当前假设 |
|---|---|---|
| Q1 | nav `goal_id` 取值来源（move_base GoalID.id？） | 字符串 ≤128 |
| Q2 | `map_checksum` 算法 | 车端定义，平台只比对 |
| Q3 | 场景下发 topic 采用独立 `scene`/`scene_receipt` 还是 1.4 扩展 | 独立 topic |
| Q4 | 多航点：每个航点一个 nav goal，还是整条路线一个 goal | 每航点一个 |
| Q5 | 加载失败原因码集合 | `^[A-Z][A-Z0-9_]{1,63}$` 自由集 |
| Q6 | 障碍等待由车端判定并上报 `WAITING_OBSTACLE` | 是 |

SIM 车辆仅限 `firebot-sim-*` 命名空间；SIM 的库、Broker、凭证与 REAL 完全分离。样例坐标为合成 Gazebo 场景，不是 R002 现场数据。

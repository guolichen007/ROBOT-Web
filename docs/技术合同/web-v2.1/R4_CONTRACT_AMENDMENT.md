# R4 合同增补（2.1.0-draft.3 · 仅增可选字段，待独立审查）

状态：**候选，未冻结**。本增补不提升 `contract_version`（仍为 `2.1.0-draft.3`）：schema 中 `contractVersion` 为 const，提升版本会使所有已存储的已发布场景清单校验失败；本轮只新增**可选**字段并收紧**平台侧**判定规则，历史文档保持有效。冻结时建议统一升为 draft.4（需审查决定）。

## A1 VehicleSnapshot.motion.evidence（P0-03）

`evidence[]`：同一启动会话、同一导航地图上的连续独立观测，旧→新，最多 10 条；字段 `seq, boot_id, observed_at, received_at, linear_mps, angular_mps, map_code, map_checksum`。
平台终态确认 `confirm_mission_success` 现要求 `stationary_evidence`：取最后 3 条，须全部属于任务 boot、任务导航地图（code+checksum），seq 与观测时间严格递增（同帧重复读取不计），速度均有限且 |v|<0.01 m/s、|ω|<0.01 rad/s，全部晚于车端完成报告，最新一帧 ≤2 s，最旧一帧 ≤5 s。车端缺少可信速度 → 保持待终态确认，不宣称成功。
产生方：mqtt-ingress 每条 location 维护窗口；重启、换图、seq 回退即重置。

## A2 MissionRequest.nav_map_code（P0-04）

导航地图身份 = `nav_map_code + nav_map_checksum`，在任务创建时冻结。准入（`mission_admissible`）与终态（`confirm_mission_success`）都比较两者；无 `nav_map_code` 的历史请求返回 `NAV_MAP_IDENTITY_INCOMPLETE`，不可确认。
`SceneManifest.nav_map.map_version` 改为导航栅格内容派生（`nav-<image sha256 前 12 位>`），不再写业务场景版本标签；仅信息字段，身份不用它。

## A3 route_snapshot.closed / loop_count / corridor_refs；waypoint.closing；target 容差（P1-03）

- 闭合路线（候选定义，需审查）：**单圈**。快照末尾追加起点作为 `closing: true, arrival: STOP` 的航点，`loop_count = 1`；完成即结束，不无限循环。多圈由未来计划单独配置。
- `corridor_refs`：随快照冻结（场景摘要已绑定走廊几何）。执行器能力表声明不支持时，准入拒绝 `EXECUTOR_CORRIDOR_UNSUPPORTED`，不静默忽略。当前 SIM 执行器：闭合=单圈支持；走廊约束不支持。
- 点位 `xy_tolerance_m / yaw_tolerance_rad` 进入航点与 `target`，终态按它判定（缺省 0.2 m / 0.15 rad）。
- 任务目标与全部航点须落在导航栅格“空闲”格（中心格），否则 `TARGET_NOT_ON_FREE_GRID`；编辑器仍允许保存未验证点位。

## A4 生命周期（P1-01 / P1-02）

- `apply_feedback(..., current_boot_id)` 必填：反馈 boot 不是车辆当前 boot → `BOOT_NOT_CURRENT`；未知 → `BOOT_UNKNOWN`。
- `DISPATCHED → CANCELLED` 合法（执行器确认未启动）；请求过期后 `ACCEPTED` → `MISSION_EXPIRED`。
- `apply_scene_receipt(..., received_at)` 必填：服务器接收时间晚于请求有效期 → `RECEIPT_RECEIVED_AFTER_EXPIRY`，请求置 `EXPIRED`。
- 平台状态 `NEEDS_REVIEW`（非终态，继续阻止新运动任务）：`INTERRUPTED_REBOOT`、`CONFIRM_TIMEOUT`（30 s）、`CANCEL_UNCONFIRMED`（30 s）。关闭只能经 `POST /scenes/sim-missions/{id}/disposition`（`robot.control.task`，操作员说明 + 现场确认 + 平台当前 3 帧静止证据），结果为 `FAILED`（`REVIEW_<phase>`），从不记为成功。未领取过期 → `FAILED / EXPIRED_UNCLAIMED`。

## 需要独立审查的决定

1. 不提升合同版本、仅增可选字段（理由见上）。
2. 闭合路线 = 单圈 + 追加闭合航点。
3. NEEDS_REVIEW 阻止新任务、处置结果记为 FAILED、处置权限 `robot.control.task`（操作员角色无此权限）。
4. 终态确认超时 / 取消确认超时均为 30 s。
5. 目标须在空闲栅格中心格（不代表整车可达；可达性仍由车端验证）。
6. 车辆业务模式由配置决定（`SCENE_V2_VEHICLES` 默认 `R002,firebot-vehicle-02`，`firebot-sim-*` 恒为 SCENE_V2）；`LEGACY_MAP_TEST_VEHICLES` 仅 `APP_ENV=test` 生效。

向量：`packages/protocol-schemas/firebot-v2.1/vectors`（231 → 251，R4_* 用例即指挥部函数级反例）。

## HF1 语义修订（审查结论：接受闭合单圈、唯一 HOME、空闲中心格、人工核实处置；不升版本）

### H1 静止证据采样规则（stationary_evidence）

依据冻结桥接合同 `location ≤ 10 Hz`（名义周期 ≥ 100 ms）：
- 相邻证据帧观测间隔 ≥ 50 ms（半个名义周期，容许抖动）→ 否则 `STATIONARY_EVIDENCE_TOO_DENSE`；
- 3 帧观测跨度 ≥ 180 ms（两个名义周期减 10% 抖动）→ 否则 `STATIONARY_EVIDENCE_SPAN_TOO_SHORT`；
- `received_at`（服务器接收时间）：不得晚于服务器当前时间 2 s 以上、不得早于观测时间 2 s 以上、接收延迟 ≤ 2 s、逐帧不逆序 → 否则 `STATIONARY_EVIDENCE_RECEIVED_INVALID`。
这些规则只评价**证据质量**，不代表已验证车辆真实制动或停车性能。

### H2 任务结束与运动准入

执行器的 `FAILED / REJECTED / CANCELLED` 与平台的“过期未领取”都是**结束声明**。只有平台自己在声明之后取得 H1 合格的静止证据（当前 boot），任务才进入终态并释放新运动任务资格；否则任务为 `NEEDS_REVIEW`：
- `TERMINAL_STOP_UNVERIFIED`：执行器已报告结束，平台尚未见到停车证据；
- `EXPIRED_UNCLAIMED_UNVERIFIED`：过期未被领取。未收到 ACCEPTED **不等于**已证明未执行。
证据随后到达时（每条 location、每个 worker 周期）自动按原声明结束；或经受控处置关闭（结果 FAILED）。不新增真实车端控制合同，不改导航算法。

### H3 执行器能力（明确）

| 能力 | SIM_EXECUTOR | 真实车 |
|---|---|---|
| 闭合路线 | 单圈（追加闭合 STOP 航点） | 未声明 → 不可执行 |
| 右车道走廊约束 | 不支持 → 准入拒绝 | 未声明 → 不可执行 |
| 点位到达容差 | 支持 | 未声明 |
| 平台暂停/继续 | 不支持 | 未定义 |

### H4 平台锁顺序

全平台统一：`MapVersion → Robot → Task → SceneLoadRequest`。场景加载（Version→Robot→SLR）、归档（Version）、任务创建（Robot→Task）、mqtt-ingress（Robot→Task / Robot→SLR）、task-worker（Robot→Task→SLR）、取消与处置（先无锁定位，再 Robot→Task 并重读）。

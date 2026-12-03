# WEB_TASK_REPORT_CLOSURE_REPORT（G5 · 任务 / 视频 / 报告 / 告警闭环）

**执行端：Desktop CC**　**日期：2026-12-03**　**分支：`work/web-first-hardware-ready-01`（本地，未推送）**
**代码：`4648cdf`**（11 文件，+797/−7）
**门禁不变：REAL_CONTROL=NO-GO · VEHICLE_MUTATION=NONE · DOWNLINK=false**

**总体结论：PARTIAL。** Web 端语义、投影、报告分类与追溯已闭环并有测试（PASS）；但真实车辆反馈、真实视频画面、真实传感器数据均未接入（NOT_RUN，本轮禁止），所以"真实报告"路径只有单元测试覆盖，没有端到端真实数据。

## 1. 任务管理

新模块 `apps/api/app/modules/tasks/progress.py`（纯函数只读投影，不改库、不改状态机）；`GET /api/v1/tasks/{id}` 增加 `progress_view` / `exception_view` / `route_snapshot`。

| 要求 | 实现 | 状态 |
|---|---|---|
| 进度只来自反馈 | `progress_source=VEHICLE_FEEDBACK`（`v21.waypoint_index/waypoint_total` 或带 `source=VEHICLE` 的事件）；无反馈 `NO_FEEDBACK` 且 `percent=null`，UI 显示「无车端反馈（不显示伪造进度）」 | PASS |
| 航点进度 | 航点 `completed/total` + 百分比，仅在有反馈时 | PASS |
| 时间线 | 详情抽屉「状态变化」+「执行记录（命令）」（生命周期 + ack_reason） | PASS（既有 + 保留） |
| CANCEL_REQUESTED ≠ CANCELLED | `effective_status`：有 `cancel_requested_at` 无 `cancel_confirmed_at` 且非终态 → CANCEL_REQUESTED | PASS |
| TIMEOUT ≠ FAILED / NEEDS_REVIEW ≠ SUCCEEDED | `STATUS_SEMANTICS` 显示「超时，结果未知（≠ 失败）」「需要人工核实（≠ 成功）」；二者 `requires_operator=true` 且追加 `OUTCOME_UNKNOWN` | PASS |
| 异常分类 | 车辆离线 / 定位失效 / 地图不一致 / 传感器失效 / 导航超时 / 任务拒绝 / 执行结果未知 / 等待人工处理 / 需要重新核实；具体代码优先于通用前缀（如 `FINAL_POSE_UNVERIFIED` 不被 `POSE_` 吞掉）；未知代码归 OTHER 并**保留原始代码** | PASS |
| 人工处置 | 显示 `review.phase / note`；无记录且需人工时显示「等待人工核实」 | PASS |
| 路线快照 | 航点数 / 闭合 / 停靠数（来自任务冻结的 `request.route_snapshot`） | PASS |

## 2. 视频

`VideoCard.vue` 连接分级（与既有 WHEP 卡顿检测一致，不新增流协议）：

| 等级 | 判定 | 中文 |
|---|---|---|
| REGISTERED | 已登记流，未建链 | 已登记 |
| SOURCE_REACHABLE | PeerConnection `connected` | 源可达 |
| STREAMING | 收到 track，未见首帧 | 传输中（未见画面） |
| FRAME_RECEIVED | 收到首帧且未卡顿 | 已收到画面 |
| STALE | 首帧后卡顿检测触发 | 画面过期 |
| OFFLINE | 无流 / 流 DISABLED / 错误 | 离线 |

画面上叠加「等级 · 最后帧 N s 前」。单测 `video-card-stall.test.ts` 覆盖 REGISTERED → STREAMING → FRAME_RECEIVED → STALE。
**真实相机画面：NOT_RUN**（禁止启动真实传感器）。

## 3. 巡检报告

`apps/api/app/modules/reports/router.py`：

| 要求 | 实现 | 状态 |
|---|---|---|
| 分类 | `SIMULATED_REPORT`（SIM 任务 / SIM 环境 / SIM_EXECUTOR / 合成命名空间 / mock_enabled，**任一即模拟**）· `NO_DATA` · `PARTIAL_REPORT`（非成功终态或任一观测缺源时间）· `REAL_REPORT` | PASS（单测覆盖四类；测试栈端到端只产生 SIMULATED_REPORT） |
| SIM 不冒充真实 | HTML 顶部「报告分类：SIMULATED_REPORT（模拟报告，非真实巡检）」；PDF/XLSX 首行同样标注；UI 列表与详情醒目标注 | PASS |
| 场景版本 / scene_digest / 导航图 | `traceability.scene_id / scene_version / scene_digest / nav_map_code / nav_map_checksum`；缺失显示「未冻结」 | PASS |
| 路线快照 + 航点结果 | 每航点 `REACHED`（索引 < 车端反馈 waypoint_index）或 `NOT_COLLECTED` | PASS |
| 时间 | 时间线每条含 `server_received_at` 与 `source_timestamp`（缺失「未提供」）；观测含两种时间 | PASS |
| 无数据 = 未采集 | 热成像/烟雾无观测 → `NOT_COLLECTED`，**不以正常值填充**；`data_quality` 统计含源时间观测数 | PASS |
| 图片引用 | `image_refs`（MediaRecord：类型/来源/采集时间） | PASS（测试栈为 0 条） |
| 导出 | HTML / PDF / XLSX 均含分类与场景摘要；XLSX 新增「航点结果」sheet，时间线 sheet 增加源时间列 | PASS |
| 报告详情 UI | 巡检计划页 → 巡检报告 →「详情」抽屉（只读）：分类提示、任务/车辆、场景版本、导航图、观测统计、热成像/烟雾、航点结果、时间线；**G5 之前生成的报告**显示「未分类（不得视为真实报告）」 | PASS |

已知限制：已存在的 READY 报告不会自动重算（`generate` 对 READY 直接返回），因此旧报告无分类，UI 明确提示「未分类，不得视为真实报告」。

## 4. 告警

告警详情增加「关联任务」（`assigned_task_id`，无则「无」）与「处理 / 关闭」时间（`resolved_at` / `closed_at`）；既有「确认收到」显示确认人与时间。

| 要求 | 状态 |
|---|---|
| 关联任务 | PASS |
| 处理人 | PARTIAL：确认人（ack_by）已显示；处理/关闭操作人字段在既有模型中没有独立列，未新增迁移（避免改动生产数据结构），处理人见审计日志 |
| 处理时间 / 关闭时间 | PASS |

## 5. 测试

| 层 | 结果 | 证据 |
|---|---|---|
| `test_web_first_g5_tasks_reports.py` | 18 passed（进度投影、状态语义、异常分类 9 例、报告分类、API 投影、报告追溯 + HTML/PDF/XLSX） | `final-backend-ci-local.log` |
| 前端单测 | 430 passed / 48 files | `g6-frontend-gates.log` |
| E2E G6 业务主线 | 任务详情进度投影、SIM 报告分类 + 报告详情抽屉三分辨率 | `final-e2e-full.log` |
| 真实车辆反馈 / 真实视频 / 真实传感器 | **NOT_RUN** | — |
| GitHub CI | **NOT_RUN** | — |

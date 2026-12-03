# API_CONTRACT_MATRIX（本轮新增 / 变更的 API 合同）

**日期：2026-12-03**　**分支：`work/web-first-hardware-ready-01`（本地，未推送）**

范围：本轮（G0–G6）新增或改变了响应结构的端点，以及 Web 端在 G1 中**消费但未修改**的既有端点。线协议（canonical MQTT 1.2 / vehicle-agent v1 / ROS2 合同）**未改动**（`check_protocol_drift.py` EXIT 0）。

图例：**新增** = 本轮新端点；**扩展** = 既有端点，响应增加字段（向后兼容，只增不删不改语义）；**消费** = 既有端点，本轮只在 Web 端使用。
写接口统一约束：权限 + 站点隔离（越权 = 404）+ 审计；带 revision 的资源用乐观锁（409）；创建/复制类支持 `Idempotency-Key`。

## 1. 场景巡检计划 V2（G3，新增，`/api/v1/scene-patrol-plans`）

| 方法 | 路径 | 权限 | 请求要点 | 成功 | 主要错误 | 副作用 |
|---|---|---|---|---|---|---|
| GET | `` | robot.read | `status` `vehicle_id` `q` | 200 列表 | — | 无 |
| GET | `/options` | robot.read | — | 200 车辆 + PUBLISHED 场景 | — | 无 |
| GET | `/scenes/{scene_id}/routes` | robot.read | — | 200 路线（来自 manifest） | 404 SCENE_NOT_FOUND · 409 SCENE_NOT_PUBLISHED | 无 |
| POST | `/schedule-preview` | robot.read | `schedule` `count≤20` `vehicle_id?` `exclude_plan_id?` | 200 occurrences + conflicts + notes | 422 INVALID_TIMEZONE / 周期校验 | 无（只计算） |
| GET | `/{id}` | robot.read | — | 200 详情 + `scene_identity_state` | 404 | 无 |
| POST | `` | patrol.create | `PlanIn` + `Idempotency-Key` | 201 DRAFT rev1 | 409 SCENE_NOT_PUBLISHED / SCENE_DIGEST_MISMATCH / NAV_MAP_CHECKSUM_MISSING / PLAN_NAME_EXISTS / PLAN_EXECUTION_FORBIDDEN；422 PLAN_SCENE_SITE_MISMATCH / ROUTE_NOT_IN_SCENE / ACTION_* | 写 `scene_patrol_plans` + 审计；**无** Task/Command/Outbox/MQTT |
| PUT | `/{id}` | patrol.create | `PlanUpdateIn`（含 `expected_revision`） | 200 rev+1 | 409 PLAN_REVISION_CONFLICT / PLAN_ARCHIVED | 同上 |
| POST | `/{id}/pause` | patrol.create | `expected_revision` | 200 PAUSED | 409 PLAN_STATUS_INVALID / PLAN_REVISION_CONFLICT | 同上 |
| POST | `/{id}/resume` | patrol.create | `expected_revision` | 200 DRAFT | 同上 | 同上 |
| POST | `/{id}/archive` | patrol.create | `expected_revision` | 200 ARCHIVED | 同上 | 同上 |
| POST | `/{id}/copy` | patrol.create | `name` + `Idempotency-Key` | 201 新 DRAFT | 409 PLAN_NAME_EXISTS | 同上 |
| POST | `/{id}/preview` | robot.read | `count≤20` | 200 时间 + 冲突 + 运行门禁原因 | 404 | 无 |
| POST | `/{id}/enable` | patrol.create | — | **永不成功** | **409 PLAN_EXECUTION_FORBIDDEN** | 只写审计 SCENE_PATROL_PLAN_ENABLE_REJECTED |

数据库：迁移 `20261203_0014`（只在隔离库执行）。

## 2. 车辆接入合同（G4，新增，只读）

| 方法 | 路径 | 权限 | 响应 | 副作用 |
|---|---|---|---|---|
| GET | `/api/v1/robots/{id}/vehicle-capabilities` | robot.read | `levels` `items[key,group,label,level,evidence]` `mechanisms[key,actions,contract{9 项},level,control_state,controllable=false]` `rule` | 无 |
| GET | `/api/v1/robots/{id}/adapter-status` | robot.read | `adapter_name` `status: AdapterResult` `operation_readiness` `real_control:"NO-GO"` `execution_states` `command_lifecycle` `stop_semantics` | 无 |

内部合同（非 HTTP）：`VehicleAdapter` Protocol + `AdapterResult`（JSON Schema `packages/protocol-schemas/vehicle-adapter/vehicle-adapter.schema.json`）。

## 3. 任务 / 报告（G5，扩展）

| 方法 | 路径 | 变更 | 兼容性 |
|---|---|---|---|
| GET | `/api/v1/tasks/{id}` | 新增 `progress_view{progress_source, waypoint_total, current_waypoint_index, completed_waypoints, percent|null}`、`exception_view{effective_status, status_semantics, exception_kinds, exception_labels, raw_codes, operator_review, requires_operator}`、`route_snapshot` | 只增字段；`status` 原值不变（CANCEL_REQUESTED 只在 `effective_status` 投影） |
| POST | `/api/v1/patrol-reports/tasks/{task_id}` | `summary_json` 新增 `report_class`、`traceability{scene_*, nav_map_*, route_*, waypoints[], thermal_observations, smoke_observations, image_refs, timeline[server_received_at, source_timestamp], operator_review, data_quality}` | 只增字段；已 READY 的旧报告不重算 |
| GET | `/api/v1/patrol-reports/{id}/download/{html|pdf|xlsx}` | 内容增加分类行、场景摘要、航点结果、源时间列 | 文件格式不变 |
| GET | `/api/v1/patrol-reports` | 无变更（UI 读取 `summary_json` 展示详情） | — |

## 4. 告警（G5，消费）

`GET /api/v1/alarms/{id}`：既有字段 `assigned_task_id` `ack_by/ack_at` `resolved_at` `closed_at` 在 UI 显示；**未改动后端**。

## 5. 地图编辑器（G1，消费，后端未修改）

| 方法 | 路径 | Web 用途 | C01 本轮调用 |
|---|---|---|---|
| GET | `/api/v1/scenes` `/{id}` `/{id}/nav-image` `/{id}/manifest` | 列表 / 编辑 / 底图 / 版本比较 | 只读调用 |
| POST | `/api/v1/scenes/{id}/drafts` | DRAFT 复制入口 | **1 次**（创建 `corp-c01-webedit-01`） |
| PUT | `/api/v1/scenes/{id}` | 保存草稿（expected_revision） | **1 次**（UAT 保存 rev1→2，只作用于新 DRAFT） |
| DELETE | `/{id}/points/{pid}` `/{id}/routes/{rid}` | 既有；编辑器删除走本地草稿 + 整份 PUT（同语义） | 0 |
| POST | `/api/v1/scenes/import` | 导入（必须显式选站点，`SITE_REQUIRED`） | **0（禁止）** |
| POST | `/api/v1/scenes/{id}/publish` | 发布 | **0（禁止）** |
| POST | `/api/v1/scenes/{id}/load` | 加载到车辆 | **0（禁止）** |
| PUT | `/api/v1/scenes/{id}/nav-map-checksum` | 登记导航图校验和 | **0**（C01 checksum 仍为 null，见 OWNER_DECISIONS） |

## 6. 测试修复（G0）

无 API 变化：`test_register_vehicle_streams_002.py` 清理顺序修复；`baseline.spec.ts` setup 前置条件修复。

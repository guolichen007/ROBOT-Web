# WEB_V2_PATROL_PLAN_REPORT（G3 · V2.1 场景巡检计划持久化）

> 同文异名：任务书 G3 交付物 `WEB_V2_SCENE_PATROL_PLAN_REPORT.md` 与最终清单 `WEB_V2_PATROL_PLAN_REPORT.md` 为同一份报告。

**执行端：Desktop CC**　**日期：2026-12-03**　**分支：`work/web-first-hardware-ready-01`（本地，未推送）**
**代码：`30490d3`（模型 + 迁移 + API + UI + 测试），能力分级修正 `1bc3a85`**
**门禁不变：REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=NONE · VEHICLE_MUTATION=NONE · DOWNLINK=false · SCHEDULE_EXECUTION=PREVIEW_ONLY**

**总体结论：PASS（本地隔离库；GitHub CI = NOT_RUN，未推送）。迁移只在隔离 PostgreSQL 执行，未对 C01 / 生产执行。**

## 1. 设计决策

| 决策 | 内容 |
|---|---|
| 独立模型 | 新表 `scene_patrol_plans`（`ScenePatrolPlan`），**不改**旧 `patrol_plans / trajectories / patrol_schedules`；旧 `/api/v1/plans` 行为不变（测试 `test_legacy_plans_endpoint_unaffected`） |
| 场景来源 | 只引用 `PUBLISHED` 场景版本；路线快照取自**已发布不可变 manifest**（`_manifest_or_none` / `route_arrivals`，与 sim-missions 同一来源） |
| 冻结身份 | scene_id / scene_version / scene_digest / nav_map_code / nav_map_checksum / route_id / route_code_snapshot / route_snapshot_json；地图之后再发布新版本，已保存计划**不静默改变**（`test_frozen_snapshot_survives_a_newer_published_version`），详情显示 `scene_identity_state=FROZEN_MATCH / FROZEN_SCENE_NOT_PUBLISHED` |
| 客户端身份声明 | 请求必须带 `expected_scene_digest`；与服务器不一致 → 409 `SCENE_DIGEST_MISMATCH`（不静默接受） |
| 执行隔离 | `execution_mode` 恒 `PREVIEW_ONLY`（API 拒绝其它值 + DB CHECK `ck_scene_patrol_plans_preview_only` 兜底）；`enabled=true` 拒绝；`/enable` 恒 409 `PLAN_EXECUTION_FORBIDDEN` 并写审计 `SCENE_PATROL_PLAN_ENABLE_REJECTED` |
| 零副作用 | 保存/预演/状态变更不创建 Task / Command / OutboxEvent / MQTT，不调用 Vehicle Adapter / SceneLoadRequest / MissionRequest（测试逐表计数前后相等） |
| 状态 | `DRAFT / PAUSED / ARCHIVED`；不存在 ENABLED/RUNNING；归档后不可编辑（409 `PLAN_ARCHIVED`），可复制 |
| 并发 | 条件 UPDATE `WHERE revision = expected` 原子提交（`_claim`）；并发两写恰好一胜（`test_concurrent_updates_exactly_one_wins`），败者 409 `PLAN_REVISION_CONFLICT` |
| 幂等 | 创建/复制支持 `Idempotency-Key`：同 key 同请求重放同响应；同 key 不同请求 409 |
| 唯一性 | 部分唯一索引 `uq_scene_patrol_plans_robot_name (robot_id, lower(name)) WHERE status <> 'ARCHIVED'` → 409 `PLAN_NAME_EXISTS` |
| 站点隔离 | 车辆与场景必须同站点（422 `PLAN_SCENE_SITE_MISMATCH`）；越权与不存在一律 404 |

## 2. 迁移（隔离库）

- 文件：`apps/api/alembic/versions/20261203_0014_scene_patrol_plans.py`，`revision=20261203_0014`，`down_revision=20261127_0013`
- 冻结清单 `migration-sha256.json`：`fd7854f09aae0ac0243540453fbc8f7e279159a52ed341837141f7e6857a0635`（按提交 blob 校验）
- CHECK：status / execution_mode=PREVIEW_ONLY / revision≥1 / scene_version≥1 / digest 长度 64；downgrade 有行时拒绝（不丢数据）
- 迁移矩阵 `scripts/test_migration_matrix.py` 新增 `firebot_rev13` 起点（0013→0014）并断言 head=`20261203_0014`、表存在
- 证据：`final-backend-ci-local.log`（`check_migration_manifest` / `test_migration_matrix` / `upgrade head` / `downgrade base` / `upgrade head` 全 EXIT 0）
- **未执行**：C01 / 生产 Alembic（需 OWNER 授权，见 `OWNER_DECISIONS_REQUIRED.md`）

## 3. API（`/api/v1/scene-patrol-plans`）

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `` | robot.read | 列表（站点范围；status / vehicle_id / q 过滤，≤500） |
| GET | `/options` | robot.read | 可选车辆 + 已发布场景（含 digest、站点） |
| GET | `/scenes/{scene_id}/routes` | robot.read | 已发布场景的路线（取自 manifest） |
| POST | `/schedule-preview` | robot.read | 未保存周期的时间预演 + 冲突（只计算） |
| GET | `/{id}` | robot.read | 详情 + 冻结身份状态 |
| POST | `` | patrol.create | 创建（Idempotency-Key） |
| PUT | `/{id}` | patrol.create | 更新（expected_revision） |
| POST | `/{id}/pause` `/resume` `/archive` | patrol.create | 状态变更（expected_revision；resume → DRAFT） |
| POST | `/{id}/copy` | patrol.create | 复制为新 DRAFT（Idempotency-Key） |
| POST | `/{id}/preview` | robot.read | 已保存计划时间预演（≤20 次） |
| POST | `/{id}/enable` | patrol.create | **恒 409 PLAN_EXECUTION_FORBIDDEN** + 审计 |

错误码全集：`SCENE_NOT_FOUND` `SCENE_NOT_PUBLISHED` `SCENE_ASSET_MISSING` `SCENE_DIGEST_MISSING` `SCENE_DIGEST_MISMATCH` `NAV_MAP_CHECKSUM_MISSING` `ROUTE_NOT_IN_SCENE` `ROUTE_ARRIVALS_MISMATCH` `PLAN_ROBOT_REQUIRED` `PLAN_SCENE_SITE_MISMATCH` `PLAN_NAME_EXISTS` `PLAN_ARCHIVED` `PLAN_REVISION_CONFLICT` `PLAN_STATUS_INVALID` `PLAN_EXECUTION_FORBIDDEN` `INVALID_TIMEZONE` `ACTION_TYPE_UNKNOWN` `ACTION_FIRE_DEVICE_FORBIDDEN` `ACTION_POINT_NOT_IN_ROUTE` `ACTION_ID_DUPLICATE` `ACTION_ORDER_DUPLICATE` `ACTION_WAIT_SECONDS_INVALID` `RESOURCE_NOT_FOUND`。

## 4. 周期与时区

- `ONCE`（日期+时刻）/ `DAILY` / `WEEKLY`（多星期、多时刻）；IANA 时区（服务器计算，不用浏览器时区：`test_server_timezone_not_browser_timezone`）
- 夏令时：不存在的本地时刻跳过并报告 `DST_GAP_SKIPPED`；重复时刻取第一次 `DST_AMBIGUOUS_FIRST`
- 有效日期区间（含首尾）；过去的单次计划 → `NO_FUTURE_OCCURRENCE`；搜索上限 3×366 天
- 同车辆其它未归档 V2 计划的时间冲突（±15 min 内）在预演中提示，不阻止保存、不做调度仲裁

## 5. 航点动作（只配置，不执行）

| 动作 | 需要能力 | 说明 |
|---|---|---|
| CAPTURE_RGB | roof_rgb | 能力未达 DECLARED → 标注 `CAPABILITY_UNKNOWN`，不假定传感器已接入 |
| CAPTURE_THERMAL | roof_thermal | 同上 |
| READ_SENSOR | environment_sensor | 同上 |
| WAIT | — | seconds 1–3600 |
| OPERATOR_CONFIRM | — | 人工确认点 |
| MARK_POINT | — | 标记 |

- 消防设备动作（`FIRE_* / EXTINGUISH / WATER_* / SHIELD / CURTAIN / LIFT / NOZZLE`）→ 422 `ACTION_FIRE_DEVICE_FORBIDDEN`
- 动作必须挂在路线快照内的点上；同航点 order 唯一；failure_policy `STOP / CONTINUE / REQUIRE_OPERATOR`
- 能力分级来自 G4 `vehicle_capabilities`；修正 `1bc3a85` 后 **MOCK 源的合同标志不再升级为 CONTRACT_VERIFIED**

## 6. UI（巡检计划页「场景巡检计划 V2」分区）

`apps/web/src/components/ScenePlanV2Panel.vue`：列表（状态中文标签 草稿/已暂停/已归档）、新建/编辑抽屉（车辆 → 已发布场景 → 路线，**不自动选择第一个**）、周期编辑与预演、航点动作表、冻结身份展示、复制/暂停/恢复/归档；「启用执行」按钮**恒禁用**并说明 PLAN_EXECUTION_FORBIDDEN。旧 W5 v2-preview 面板已移除，旧版计划区保持不变。

## 7. 测试

| 层 | 结果 | 证据 |
|---|---|---|
| 后端 G3 专项 | 34 passed（含并发、DST、零副作用、冻结快照、反例 15 类） | `apps/api/tests/test_web_first_g3_scene_patrol_plans.py` |
| 后端全量（CI 等价） | 见 `WEB_FINAL_QA_REPORT.md` | `final-backend-ci-local.log` |
| 前端单测 | `scene-plans.test.ts` 9 passed | `g6-frontend-gates.log` |
| E2E | `web-first-g3-scene-plans.spec.ts` passed（自建 G3_PLAN 发布场景；enable 409；任务数不变） | `final-e2e-full.log` |
| GitHub CI | **NOT_RUN**（未推送） | — |

## 8. 未完成 / 边界

- 真实调度执行：**NOT_IMPLEMENTED（按任务书禁止）**；启用需 OWNER 授权 + 真实车辆合同验证
- C01 上未创建 V2 计划：C01 无 PUBLISHED 场景且禁止发布 → **NOT_RUN**（需 OWNER 决定，见 OWNER_DECISIONS）

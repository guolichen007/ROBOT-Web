# WEB_FINAL_QA_REPORT（G6 · 最终质量报告）

**日期：2026-12-03**　**被测提交：`c61b3b9`（代码最终提交；其后仅证据文档提交）**
**分支：`feature/web-first-hardware-ready-01`（由本地 `work/web-first-hardware-ready-01` 推送；未合并、未 tag、未 PR）**

所有结果均为**本地隔离环境**结果。GitHub CI 在推送后运行，结果以 GitHub Actions 为准；本报告写作时 GitHub CI = **NOT_RUN**。

## 1. 后端（CI 等价序列，容器 `firebot-test-tests`，隔离库 `firebot_wfhr01`）

证据：`final-backend-ci-local.log`

| 步骤 | 结果 |
|---|---|
| ruff check apps/api services scripts | EXIT 0 |
| ruff format --check | EXIT 0 |
| mypy apps/api/app services/protocol.py | EXIT 0 |
| check_migration_manifest.py（冻结迁移 SHA） | EXIT 0 |
| test_migration_matrix.py（含 0013→0014） | EXIT 0 |
| alembic upgrade head + seed | EXIT 0 |
| pytest（apps/api/tests + protocol-tester + secret redaction + r001-independent） | **1061 passed / 3 skipped / 0 failed**（EXIT 0） |
| alembic downgrade base → upgrade head → seed | EXIT 0 |
| check_protocol_drift.py | EXIT 0（线协议未改动） |

跳过项为既有条件跳过，非本轮新增。

## 2. 前端

证据：`g6-frontend-gates.log`（在最终前端代码上运行）

| 门禁 | 结果 |
|---|---|
| eslint（max-warnings=0） | PASS |
| prettier --check | PASS |
| vitest | **430 passed / 48 files** |
| build（vue-tsc -b + vite build） | PASS |

## 3. 端到端（Playwright，隔离测试栈 127.0.0.1:18080）

证据：`final-e2e-full.log`

**40 passed / 3 skipped / 0 failed**。跳过的 3 项为环境门控用例（`console-layout-mutants`、`console-states` 真实栈状态矩阵、`vehicle-agent-mock` 需独立 mock 运行时），与本轮改动无关。

本轮新增 E2E：`web-first-g1-editor.spec.ts`、`web-first-g3-scene-plans.spec.ts`、`web-first-g6-acceptance.spec.ts`。

测试栈说明：测试栈镜像为既有构建，本轮后端模块以 `docker cp` 热部署（scene_plans / vehicle_adapter / vehicle_capabilities / vehicle_integration_router / tasks / reports），隔离库已迁移到 0014，前端 dist 热部署。这不等于镜像重建后的 CI 环境，以 GitHub CI 为最终依据。

## 4. 页面验收（G6）

`web-first-g6-acceptance.spec.ts`：监控 / 地图编辑器 / 巡检计划 / 任务 / 车辆 / 告警 / 历史 七页面 × 1366×768、1675×1243、1920×1080：
无横向溢出、可见按钮不越出视口、V2 计划编辑器 / 任务详情 / 报告详情抽屉不超屏、全程无运行时异常 —— PASS。截图 26 张：`g6/`。

按 OWNER 2026-12-03 指示「不需要多分辨率验收」，本轮**不再扩展**分辨率验收：截图只抽查了 3 张（监控、地图编辑器 @1366×768，报告详情 @1366×768），未逐张人工审阅；页面间上下文传递（vehicle_id / site_id / scene_id / plan_id / task_id）专项审查 **NOT_RUN**。

## 5. 安全

证据：`final-security.log`（分支 HEAD 干净克隆）

| 扫描 | 结果 |
|---|---|
| gitleaks 8.24.2（.gitleaks.toml，redact=100，git 历史） | 517 commits，**no leaks**，EXIT 0 |
| trivy 0.59.1 fs CRITICAL --ignore-unfixed | EXIT 0 |
| trivy image（api/web 镜像） | 本地 NOT_RUN（CI 中构建镜像后执行） |

## 6. 门禁状态（全程保持）

REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=NONE · VEHICLE_MUTATION=NONE · DOWNLINK=false · DOWNLINK_ALLOWLIST=[] · SCHEDULE_EXECUTION=PREVIEW_ONLY。
未修改生产服务器 / 生产数据库；未对 C01 或生产执行迁移；未部署 dist 到公网；未发送车辆命令；未启动真实传感器。
C01 写入仅 2 次（POST /drafts 创建独立 DRAFT、PUT 保存该 DRAFT），均在授权范围内。

## 7. 本轮修复的缺陷

| 缺陷 | 修复 |
|---|---|
| CI Run 46863198804 backend teardown 外键违约 | `79b6d47` |
| E2E stop-patrol setup 缺等待区前置条件 | `0caf0a1` |
| App.vue RouterView 插槽随时钟/遥测重渲染，覆盖编辑器未提交输入 | `1610664` |
| 编辑器工具条在 800×600 覆盖资产树 | `1610664` |
| MOCK 数据源合同标志被当作 CONTRACT_VERIFIED | `1bc3a85` |

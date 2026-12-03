# WEB_FIRST_HARDWARE_READY_REPORT（Firebot R002｜WEB-FIRST-HARDWARE-READY-01 总报告）

**执行端：Desktop CC**　**日期：2026-12-03**
**分支：`feature/web-first-hardware-ready-01`**（本地 `work/web-first-hardware-ready-01` 推送到 origin；基线 `beb0a91` = `origin/feature/firebot-r002-web-closure-01`；未合并、未 tag、未 PR、未 Release）
**门禁全程保持：REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=NONE · VEHICLE_MUTATION=NONE · DOWNLINK=false · DOWNLINK_ALLOWLIST=[] · SCHEDULE_EXECUTION=PREVIEW_ONLY**

## 1. 总体结论

Web 端已具备真实车辆接入前所需的地图编辑、V2 场景巡检计划、统一车辆适配器合同、任务/报告语义闭环，且全部门禁本地通过。
**这不是实车就绪证明**：所有车辆相关结论都停留在合同 / mock 层，真实车辆、真实传感器、C01 发布与 GitHub CI 结果均未取得。

| 阶段 | 结论 | 报告 |
|---|---|---|
| G0 CI 修复与基线门禁 | **PASS**（本地）；GitHub CI 待推送后运行 | `WEB_BASELINE_CI_REPAIR_REPORT.md` |
| G1 地图编辑器 + C01 DRAFT UAT | **PASS**；语义区域 **HOLD** | `WEB_MAP_EDITOR_REPORT.md` / `WEB_MAP_EDITOR_UAT_REPORT.md` |
| G3 V2 场景巡检计划 | **PASS**（隔离库；C01 上 NOT_RUN） | `WEB_V2_PATROL_PLAN_REPORT.md` |
| G4 统一车辆适配器合同 | **PASS（合同/mock 层）**；实车 **NOT_RUN** | `WEB_VEHICLE_ADAPTER_CONTRACT_REPORT.md` |
| G5 任务/视频/报告/告警 | **PARTIAL**（Web 语义闭环 PASS；真实数据 NOT_RUN；告警处理人字段 PARTIAL） | `WEB_TASK_REPORT_CLOSURE_REPORT.md` |
| G6 页面验收与全量测试 | **PASS**（本地）；按 OWNER 指示不再扩展分辨率验收；上下文传递审查 NOT_RUN | `WEB_FINAL_QA_REPORT.md` |
| GitHub CI | **NOT_RUN**（写作时；推送后由 GitHub Actions 运行） | — |

## 2. 提交

| 提交 | 内容 |
|---|---|
| `79b6d47` | fix(test)：002 媒体流登记测试清理按外键顺序分步 flush（CI Run 46863198804） |
| `0caf0a1` | fix(e2e)：stop-patrol setup 建立等待区前置条件 |
| `1610664` | feat(map-editor)：G1 编辑器补齐 |
| `10135a8` | docs(evidence)：G0/G1 阶段报告与证据 |
| `30490d3` | feat(plans)：G3 V2.1 场景巡检计划持久化（0014，PREVIEW_ONLY） |
| `e1a3fe1` | feat(vehicle)：G4 统一 VehicleAdapter 与能力分级 |
| `4648cdf` | feat(tasks)：G5 任务进度/异常投影、视频分级、报告分类与追溯、告警关联 |
| `1bc3a85` | fix(vehicle)：MOCK 源不升级为 CONTRACT_VERIFIED |
| `c61b3b9` | test(e2e)：G6 七页面×三分辨率与业务主线 |
| （本提交） | docs(evidence)：G3–G6 报告、矩阵、清单与证据 |

## 3. 测试汇总（本地）

| 层 | 结果 |
|---|---|
| 后端 CI 等价序列 12 步 | 全部 EXIT 0；pytest **1061 passed / 3 skipped / 0 failed** |
| 前端 lint / format / vitest / build | PASS；vitest **430 / 48 files** |
| Playwright 全量 | **40 passed / 3 skipped / 0 failed** |
| gitleaks / trivy fs | no leaks（517 commits）/ EXIT 0 |
| 协议漂移 | EXIT 0（线协议未改） |

## 4. 交付物清单（`evidence/web-first-hardware-ready/`）

| 文件 | 说明 |
|---|---|
| `WEB_FIRST_HARDWARE_READY_REPORT.md` | 本报告 |
| `WEB_BASELINE_CI_REPAIR_REPORT.md` | G0 |
| `WEB_MAP_EDITOR_REPORT.md` / `WEB_MAP_EDITOR_UAT_REPORT.md` | G1 |
| `WEB_V2_PATROL_PLAN_REPORT.md` | G3（= 任务书 `WEB_V2_SCENE_PATROL_PLAN_REPORT.md`） |
| `WEB_VEHICLE_ADAPTER_CONTRACT_REPORT.md` | G4 |
| `WEB_TASK_REPORT_CLOSURE_REPORT.md` | G5 |
| `WEB_FINAL_QA_REPORT.md` | G6 |
| `API_CONTRACT_MATRIX.md` | 新增/扩展/消费的 API 合同 |
| `VEHICLE_CAPABILITY_MATRIX.md` | 能力分级矩阵 |
| `WEB_FEATURE_ACCEPTANCE_MATRIX.csv` | 逐项验收状态（PASS/PARTIAL/HOLD/NOT_RUN） |
| `REAL_VEHICLE_INTEGRATION_CHECKLIST.md` | 实车接入清单 |
| `OWNER_DECISIONS_REQUIRED.md` | 待授权事项（含动作/目标/风险/回滚） |
| `g0/` `g1-c01-uat/` `g4/` `g6/` | 原始证据（日志、C01 前后 JSON、能力矩阵 JSON、截图） |
| `final-backend-ci-local.log` `final-e2e-full.log` `final-security.log` `g6-frontend-gates.log` | 最终门禁日志 |

## 5. 未完成与风险

1. GitHub CI 结果未知（推送后查看）；本地通过 ≠ CI 通过。
2. 真实车辆、真实传感器、真实视频、真实报告路径：NOT_RUN。
3. C01：checksum 未登记、未发布；V2 计划无法在 C01 验证（OWNER D1/D2）。
4. 语义区域 HOLD（车端 ROS1 无区域消费合同）。
5. 迁移 0014 未进入 C01 / 生产（OWNER D4/D5）。
6. C01 仍运行 `r4-0cee59c`，未部署本轮代码（OWNER D6）。
7. 测试栈后端为热部署模块，非重建镜像。

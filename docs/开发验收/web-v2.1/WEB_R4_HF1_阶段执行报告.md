# Firebot V2.1 阶段执行报告 — WEB-R4-HF1（部署前最小修复与封存）

## 阶段身份

| 项 | 值 |
|---|---|
| ROLE | 桌面 CC（Web 全栈 / 独立质量） |
| STAGE | WEB-R4-HF1（HF1-0 … HF1-4） |
| BASE_SHA | `3a2f1249a076f8b5bb6d87779f43dda84fa911a1`（CI 46331745580 attempt 1：9/10，e2e 失败 job 141564182058） |
| CODE_SHA | `b403963`（本报告与文档提交位于其后，即候选封存 SHA） |
| ENVIRONMENT | 隔离沙箱 loopback：PG 18.4、Redis 7.2.7、mosquitto、uvicorn、mqtt-ingress、task-worker、mock-robot（非 Gazebo）、MediaMTX 1.18.2、chrome-headless-shell 151。**本机无 docker**：compose.test.yml full profile 未在本机执行，由 GitHub CI 复验 |
| CONTRACT_VERSION | 2.1.0-draft.3 + R4 增补 + HF1 语义修订 H1–H4（不升版本） |
| REAL_CONTROL | NO-GO |
| PRODUCTION_MUTATION | NONE（无迁移，head 0013；无部署；无下行恢复；无新增真实控制能力） |

## 实际完成

HF1-0 CI 收口：`multi-vehicle.spec.ts:116` 仍要求 R002 显示“停车场二维地图”，与 R4 P0-01 相反。本地用最新构建复现同一失败（R4 本地 E2E 当时使用了 UI 提交前的旧构建，是 R4 漏检原因）。修正后保留切换、刷新、路由、设备快照、localStorage 断言，并要求刷新前后均为“运营地图”标题、无旧地图标题、显示 SCENE_V2 明确状态（未配置/地图错配/已绑定场景）；新增 R001 旧地图兼容用例。readiness-race 改为必跑：较新的应答在网络层强制为冻结拒绝，不再依赖环境 `DOWNLINK_FROZEN`，过期的放行应答仍未启用任何控件。

HF1-1 静止证据：按 10 Hz 合同增加间隔（≥50 ms）、跨度（≥180 ms）、接收时间合法性（不超前、不早于观测、延迟 ≤2 s、不逆序）。指挥部 3 个反例 + 2 个补充反例先红后绿。

HF1-2 任务结束：执行器 FAILED/REJECTED/CANCELLED 与过期未领取都只是结束声明；平台在声明后取得 3 帧合格静止证据才结束任务并释放运动资格，否则 NEEDS_REVIEW（TERMINAL_STOP_UNVERIFIED / EXPIRED_UNCLAIMED_UNVERIFIED）持续阻断，证据到达后自动结束或人工处置。

HF1-3 锁顺序：处置原为 Task→Robot，与 ingress/worker 的 Robot→Task 在真实 PG 上死锁（DeadlockDetected，处置 500）。统一为 MapVersion→Robot→Task→SceneLoadRequest；取消/处置先无锁定位再按序加锁重读；ingress 在任务处理前显式锁 Robot。

HF1-4 界面：急停通道未核实而运动可准入时，状态栏显示“可用 · 准入·急停未核实”（警告级，完整说明在 title），不再是绿色“就绪”；首页布局不变（布局门禁 1680×900 地图 ≥520 px 通过）。

提交（3a2f124..b403963，6 个）：3d4c3dc、35e9bd3、0c25a21、910eb92、b403963（+ 本文档提交）。

## 验证证据

| 门禁 / 流程 | 退出码 | 结果 |
|---|---|---|
| ruff check / format --check；mypy（app + 12 services） | 0 | 通过 |
| 迁移清单 | 0 | 13 修订，无新增 |
| 后端 pytest（CI 顺序 7 段，同库） | 全 0 | **909 passed, 2 skipped**（R4 899） |
| 合同向量 | 0 | **257**（R4 251） |
| vue-tsc / eslint 0 warn / prettier | 0 | 通过 |
| Vitest | 0 | **301/301** |
| E2E CI 同集（baseline+layout+multi+race+mutants+states+vehicle-agent-mock，MEDIA） | 0 | **15 passed, 3 skipped**（skipped = CI 中同样 opt-in 的 mutants/states/vehicle-agent-mock）；mutants 单独 1/1 |
| 修复前红：e2e multi（3a2f124 构建） | 1 | 1 failed（与 CI 同一断言） |
| 修复前红：合同 HF1 向量 | 1 | 5 failed（均为 True/OK） |
| 修复前红：test_web_r4_hf1（HF1-2） | 1 | 3 failed |
| 修复前红：真实 PG 并发（HF1-3） | 1 | DeadlockDetected，处置 500 |
| R4 SIM 生命周期 A/B/C（3 次真实 boot） | 0 | **39/39** |
| R3 回归 SIM / 编辑器 / 业务 | 0 | 30/30、10/10、7/7（编辑器第 1 次在第 7 步本机超时一次，重跑通过；两次日志均保留在 reg_editor_run1 / reg_editor） |
| 媒体（真实 MediaMTX） | 0 | 10/10 |

所有退出码为真实值，未用管道掩盖。

## 跨端交接

- 合同：`R4_CONTRACT_AMENDMENT.md` HF1 节（H1 采样规则、H2 结束语义、H3 执行器能力、H4 锁顺序）。向量含 `HF1_*`。
- 车端：location 须带真实速度、独立递增 seq、真实观测时间，频率按合同 ≤10 Hz；任务被取消/失败后，平台要看到车辆静止后才放行新任务——车端不需新增接口，但速度数据缺失会使任务停在“待人工核实”。
- 服务器候选部署：仅可在同 SHA CI 10/10 后进行；本轮无迁移，无配置新增（`SCENE_V2_VEHICLES` 默认值已含 R002 / firebot-vehicle-02）。

## 风险及状态

- P0：无。
- P1：compose full profile 未在本机执行（无 docker），以 GitHub CI 为准；编辑器流程本机偶发超时 1 次（非 CI 用例）。
- P2：静止证据规则不代表真实制动性能；右车道实际执行未完成、不计入完成。
- 矩阵：99 PASS / 2 PARTIAL / 9 BLOCKED；真实车辆层 0 项。
- REAL_CONTROL: NO-GO　PRODUCTION_MUTATION: NONE

## 下一阶段

- 最小实施：按 OWNER 授权流程推送；读取同 SHA CI，须 10/10（含 e2e、readiness-race）后方可作为服务器候选 SHA。
- 需独立审查：H1 参数（50 ms / 180 ms / 2 s）、H2 自动结算条件、H4 锁顺序。
- 需 OWNER 专项授权：任何生产部署、下行恢复、真实控制。

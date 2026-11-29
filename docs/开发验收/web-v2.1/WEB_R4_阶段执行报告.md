# Firebot V2.1 阶段执行报告 — WEB-R4（功能收口、任务完整性与系统级验收）

## 阶段身份

| 项 | 值 |
|---|---|
| ROLE | 桌面 CC（Web 全栈 / 产品实现 / 独立质量） |
| STAGE | WEB-R4（R4-0 … R4-5） |
| BASE_SHA | `b114b4f971cdd5e6bdb5477344e8af8a67caea9d`（CI Run 46260791387：同 SHA 10/10 作业 success，经 GitHub 公共 API 逐项核实） |
| CODE_SHA | `7bdb49c`（本报告与合同增补提交位于其后） |
| ENVIRONMENT | 隔离沙箱 loopback：PG 18.4、Redis 7.2.7、mosquitto、uvicorn API、mqtt-ingress、task-worker、mock-robot（非 Gazebo）、MediaMTX 1.18.2、chrome-headless-shell 151 |
| CONTRACT_VERSION | 2.1.0-draft.3 + R4 增补 A1–A4（仅可选字段，见 `docs/技术合同/web-v2.1/R4_CONTRACT_AMENDMENT.md`） |
| REAL_CONTROL | NO-GO |
| PRODUCTION_MUTATION | NONE（无迁移，head 仍 0013；未部署；未恢复下行；未改导航算法） |

## 实际完成

R4-0：R3 CI 10/10 已核实，无需最小修复。

R4-1（P0，先红后绿）：
- P0-01 车辆业务模式由配置决定（`app/core/vehicle_mode.py`）：R002 / firebot-vehicle-02 / firebot-sim-* 为 SCENE_V2，首页不回退旧停车场（显示“未配置业务场景/地图错配”），旧任务入口 /tasks/patrol、patrol-plan、return-dock、extinguish、/commands/return-dock、navigate-preset、计划创建及任务构建器（含调度器）全部 409 `VEHICLE_REQUIRES_SCENE_V2`；R001 不变；`LEGACY_MAP_TEST_VEHICLES` 仅 APP_ENV=test。
- P0-02 `apply_feedback` 必须带车辆当前 boot；重启时未结束任务 → NEEDS_REVIEW/INTERRUPTED_REBOOT（不推断已停车、不静默取消）。
- P0-03 连续 3 帧独立静止证据（ingress 维护观测窗口，速度时间为样本自身时间）。
- P0-04 快照不再固定 MATCH；任务冻结 `nav_map_code`；准入与终态均按 code+checksum；`nav_map.map_version` 改为导航栅格内容派生。
- P0-05 场景任务读取/取消/处置按车辆站点范围（越权 404），加载与创建要求场景与车辆同站点。

R4-2（生命周期）：接收时间过期回执拒绝并置 EXPIRED；新加载使旧确认失效；有任务拒绝加载；加载/归档行锁串行、加载中拒绝归档；DISPATCHED→CANCELLED；未领取过期 → EXPIRED_UNCLAIMED；终态确认超时、取消未确认 → NEEDS_REVIEW；受控处置入口（说明 + 现场确认 + 平台 3 帧证据，结果 FAILED）；task-worker 周期收口。闭合路线单圈、走廊引用、点位容差进入任务快照；执行器不支持走廊 → 命名拒绝；目标须在空闲栅格。Idempotency-Key（同键异体 409，响应丢失重试复用原键）。场景按钮资格复用 OperationReadiness 时效规则（`lib/readiness-validity.ts`），含车辆/boot/权限代次，点击时再核验。

R4-3（界面）：禁用主按钮灰化；状态栏“停止通道 · 运动可准入/未准入”；顶部留白避免遮挡点位；重叠点位选择列表（真实浏览器 WP08/HOME 截图）；五类点位图形+颜色+文字；编辑器提示分级；任务条显示待核实原因、链路中断、处置入口；取消按权限。

R4-4（业务页面）：任务管理按 SIM_V21_MISSION/NEEDS_REVIEW 筛选与中文化，任务详情场景追溯（地图身份、场景摘要、目标/路线快照、终态证据或核实记录、取消链）；通用取消接口拒绝场景任务（R3 会生成 cancel_task 下行）；历史/审计标签。媒体：推流恢复后自动重连回到实时、离开页面释放全部 WHEP 会话。

R4-5：本报告、RQ 与 110 场景逐项矩阵、合同增补、证据 ZIP。

提交（b114b4f..7bdb49c，6 个）：05c0442、e70e2de、47894c7、f7bf448、d4af442、7bdb49c。

## 验证证据

| 门禁 / 流程 | 命令 | 退出码 | 结果 |
|---|---|---|---|
| ruff check / format --check | `ruff check apps/api services scripts` 等 | 0 | 通过 |
| mypy | `mypy apps/api/app services/protocol.py` + 12 个 services/*/main.py | 0 | 无问题 |
| 迁移清单 | `scripts/check_migration_manifest.py` | 0 | 13 个修订，无新增 |
| 后端 pytest（CI 顺序 7 段，同库） | `ci_order.sh` | 全 0 | **899 passed, 2 skipped**（R3 859；合同向量 231→251） |
| vue-tsc / eslint 0 warn / prettier | `npm run typecheck/lint/format:check` 等价 | 0 | 通过 |
| Vitest | `vitest run` | 0 | **300/300**（R3 285） |
| R4 反例修复前 | 后端 b114b4f | 1 | **7/7 失败**（`red/r4_red_b114b4f.txt`） |
| R4 反例修复前 | 前端 b114b4f | 1 | **9/9 失败**（`red/r4_red_web_b114b4f.txt`） |
| R4 SIM 生命周期（3 次真实 boot） | `r4_sim_lifecycle_flows.py A/B/C` | 0 | **39/39**（`r4sim/`） |
| 媒体（真实 MediaMTX） | `r3-media-flow.mjs` | 0 | **10/10**（含断流恢复、会话释放） |
| R3 回归 | SIM / 编辑器 / 业务 | 0 | 30/30、10/10、7/7 |
| E2E | baseline(MEDIA) / multi+layout / mutants / readiness-race | 0 | 5/5、12/12、1/1、1/1 |

说明：所有门禁以真实退出码判定，未使用管道过滤掩盖。d4af442 单行修复后执行了场景相关切片（161 passed）与 R3 SIM 回归，随后在 HEAD 7bdb49c 上重跑全量后端得到上表数字。

## 跨端交接

- 合同：`R4_CONTRACT_AMENDMENT.md`（A1 motion.evidence、A2 nav_map_code、A3 闭合/走廊/容差、A4 生命周期）。向量 `vectors/*.json` 已重生成，handoff.json 同步。
- 车端/VM 所需：location 中真实速度（linear/angular）与独立 seq（否则永远无法确认终态）；MissionFeedback 的 boot 必须为当前会话；平台暂停/恢复、保护停车、车辆启动关闭、防火罩接口仍待定义。
- 执行器能力：SIM 执行器声明“闭合=单圈、走廊不支持”；Gazebo/真实执行器接入时需各自声明。
- 不兼容影响：缺 nav_map_code 的历史在途任务不可确认（会走确认超时 → 人工核实）；R002 若此前在测试环境使用旧停车场任务，需显式 `LEGACY_MAP_TEST_VEHICLES`。

## 风险及状态

- P0：无未关闭项。
- P1：告警地图投影（有合法坐标/另一地图/旧 boot）无可信数据源，G06-12 PARTIAL；执行器链路中断仅派生提示（G04-14 PARTIAL）。
- P2：未领取过期在真实栈因 120 s 有效期未跑（API 级已测）；中文提示分级按文本规则判定。
- 未完成：平台暂停/恢复、保护停车、启动关闭、防火罩、真实车报表（BLOCKED 9 项，矩阵逐项列出）。
- REAL_CONTROL: NO-GO　PRODUCTION_MUTATION: NONE

## 下一阶段

- 最小实施建议：推送 7bdb49c 及报告提交，核实同 SHA CI 全部作业；之后冻结 Web 主体，资源转 VM 位姿/速度接口与车端只读联调。
- 需独立审查：合同不升版本的增补方式；闭合=单圈；NEEDS_REVIEW 处置权限与 30 s 超时；空闲栅格规则；车辆业务模式配置。
- 需 OWNER 专项授权：任何生产部署/迁移、下行恢复、真实车辆控制。

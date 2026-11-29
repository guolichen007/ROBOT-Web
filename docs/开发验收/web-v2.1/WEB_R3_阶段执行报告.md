# Firebot V2.1 阶段执行报告 — WEB-R3（真实地图全业务闭环与系统验收）

## 阶段身份

| 项 | 值 |
|---|---|
| ROLE | 桌面 CC（Web 全栈 / 产品实现 / 质量） |
| STAGE | WEB-R3（R3-0 … R3-6） |
| BASE_SHA | `78d283d7ffe974d83d7593d10b61643822e672ff`（CI Run 46235016313：10/10 作业 success，含 e2e 与 vehicle-agent-container-e2e） |
| CODE_SHA | `991eac0`（本报告与矩阵提交位于其后） |
| ENVIRONMENT | 隔离沙箱 loopback：PG 18.4、Redis 7.2、mosquitto、uvicorn、ingress、mock-robot、MediaMTX 1.18.2、chrome-headless-shell |
| CONTRACT_VERSION | 2.1.0-draft.3（本轮无合同 schema 变更；MissionRequest 既有 NAVIGATE_TO_POINT / RETURN_HOME 枚举首次接线） |

## 实际完成

R3-0（指挥部发现 A–E，先红后绿）：A 场景车辆不再查询 /patrol-plans、不按 RIGHT_SIDE_S_CRUISE_PLAN 选计划、不走 /tasks/return-dock；B 前往该点按服务端准入启用；C 草稿/未加载/未核实时开始巡检禁用（截图 corp/first_corp_default_1366x768）；D 导航地图身份 = map_code + map_checksum，不再比较业务场景版本；E 新增 `pose_quality.py` 单一规则（首页、状态栏、示教、平台 VehicleSnapshot 共用）：24 h 前观测→STALE、身份未核实→UNVERIFIED、缺朝向→UNKNOWN、frame≠map→HIDDEN。函数级反例修复前 5/5 错误、修复后 5/5 正确（red_console_before/after.json）。历史 scene-digest/1 场景拒绝加载与任务，要求发布新版本，不改历史资产。

R3-2（统一场景任务入口）：`missions.py` 一条服务端准入同时驱动首页按钮与创建接口：SIM 隔离、已发布 digest/2、当前 boot 加载确认、身份 MATCH、位姿 LIVE、无任务冲突、OperationReadiness。PATROL / NAVIGATE_TO_POINT / RETURN_HOME 目标只取自已发布 manifest；client_request_id 幂等，车辆行锁防并发创建；取消为请求，终态只由执行器回执决定。首页新增路线确认对话框、任务条（执行器类型、待终态确认、取消请求）。R001 旧路径不变。

R3-1（编辑器）：版本复制为新草稿、归档；点位中心栅格检查（空闲/占用/未知/范围外，明确不代表整车可通行）；五类点位分组折叠、类型修改；方向手柄旋转（单步撤销）；路线改名、闭合、参考连线长度；反向保留朝向并提示。

R3-3/4/5：状态栏场景任务语义（不显示虚假 100%）；烟雾单位服务端语义统一，未验证不套 300 ppm；真实 MediaMTX 媒体栈取证；点位标签避让、车辆标记不拦截点击、场景模式标题改为场地地图编码。

提交（78d283d..991eac0，8 个）：af56c67、689a1e6、40c5090、cfd0844、3e77168、6ea47a4、cbab9a0、991eac0。

## 验证证据

| 门禁 | 结果 |
|---|---|
| ruff / mypy / 迁移清单（无新迁移，head 仍 0013） | 通过 |
| 迁移矩阵 7/7、downgrade→upgrade | 通过 |
| 后端 pytest（CI 同集合，切片同库） | 859 passed，2 skipped，0 failed |
| 合同向量 | 231 passed |
| 前端 eslint / prettier / vue-tsc / vitest / build | 通过；vitest 285 passed，退出码 0 |
| 既有 E2E：baseline（含 WHEP 匿名 401，真实 MediaMTX）+ layout + multi-vehicle | 13 passed |
| 既有 E2E：layout mutants / readiness-race / console-states live+offline / vehicle-agent-mock | 全部 passed（vehicle-agent-mock 在 R2 被跳过，本轮实际执行通过） |
| SIM 任务真实链路（真实浏览器点击） | 30/30 |
| 编辑器业务 / 媒体 / 业务流程 6-9 / corp 首页 | 10/10、8/8、7/7、12/12 |

R2 遗留的 WHEP 404 已在完整媒体栈下复测：匿名、伪造、过期票据均 401；R001/R002 双路首帧；切车不显示上一车视频；单路断开不影响另一路。

## 自查更正

cbab9a0：689a1e6 起 console-scene-tasks-r3 测试产生 6 个未处理 Promise 拒绝，vitest 以非 0 退出；当时门禁命令用 `vitest | grep` 掩盖了退出码。已补快照桩修复（断言未改）。991eac0：状态栏新增的位姿质量字段使 1680×900 位姿行换行，地图高度 518.9 < 520，R1C 状态矩阵 offline 用例同时失败；改为单行并沿用“旧数据”标记后两项恢复通过。

## 跨端交接

新增 API：`GET /scenes/console/{vehicle}` 增加 `mission_admission`；`POST /scenes/{id}/sim-missions` 支持 `mission_kind` / `point_id` / `client_request_id`；`POST /scenes/sim-missions/{id}/cancel`；`POST /scenes/{id}/drafts`；`POST /scenes/{id}/archive`；`GET /scenes/{id}/point-checks`。VM CC：SIM 执行器需读取 `cancel_requested_at` 并回 CANCELLED；NAVIGATE_TO_POINT / RETURN_HOME 使用 `target`。车端：位姿需带 `frame_id=map`、观测时间与 map_checksum（见 R2 交接文档）。

## 风险及状态

P0：无。P1：平台发起的暂停/恢复无 SIM/车端合同；启动/关闭、防火罩、保护停车无车端接口（均为禁用+原因）。P2：corp 路线 8 点全部停靠仍是导入默认；VM 位姿与 Gazebo 未接入（流程均为 SIM 模拟执行器）。未完成：push 与 78d283d 之后的远端 CI。

REAL_CONTROL: NO-GO　PRODUCTION_MUTATION: NONE

## 下一阶段

OWNER push 后读取同 SHA CI；VM 实现取消回执与 target 型任务后复跑 sim 流程；车端提供位姿/校验和证据后切换真实只读联调。需独立审查：missions.py 准入顺序与 TASK_CONFLICT 对“待终态确认”任务的阻塞策略。

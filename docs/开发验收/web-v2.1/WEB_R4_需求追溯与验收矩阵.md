# WEB-R4 / HF1 需求追溯与逐项验收矩阵（RQ-01 … RQ-23 · 110 场景）

基线 b114b4f（R3 CI 46260791387 10/10）→ R4 3a2f124（CI 46331745580 e2e 失败 9/10）→ **HF1 b403963**。HF1 更新处以【HF1】标注。状态：**PASS** 已执行通过；**PARTIAL** 部分能力；**BLOCKED** 等车端/真实环境；**FAIL** 实际失败。成熟度：E1 单元/合同向量，E2 API + 真实 PG/Redis，E3 真实浏览器，E4 隔离 SIM 真实反馈链（SIM 模拟执行器，**非 Gazebo**），E5 真实车辆（未授权，不适用）。

证据目录（相对 ZIP 根）：`red/` 修复前红色记录；`r4sim/` r4_sim_lifecycle_flows A/B/C（16+11+12=39 步，三次真实 boot）；`media/` r3-media-flow（真实 MediaMTX，10 步含断流恢复）；`reg/` R3 既有流程回归（sim 30、editor 10、biz 7）；`e2e/` Playwright；`gates/` 门禁日志。环境均为本沙箱隔离 loopback 栈（PG 18.4、Redis 7.2、mosquitto、uvicorn、ingress、task-worker、mock-robot、chrome-headless-shell 151）。

本表**未**为凑数新增重复测试：每个场景映射到已存在的测试或流程步骤；同一测试可覆盖多个场景。

## 一、RQ 追溯（R4 更新）

| RQ | 需求 | 状态 | 成熟度 | R4 变化 / 证据 |
|---|---|---|---|---|
| RQ-01 | 综合控制台布局 | PASS | E3 | e2e current-monitor-layout + mutants 1/1；r4sim 1366/1920 截图 |
| RQ-02 | 车辆选择 + REAL/SIM 标识 | PASS | E3 | multi-vehicle 12/12（含 R002 无旧图） |
| RQ-03 | 一键启动/关闭 | BLOCKED | E1 | 无车端设备生命周期接口，按钮禁用+原因 |
| RQ-04 | 巡检/暂停/继续/目标导航/返航/取消 | PARTIAL | E4 | 新增正常 HOME 成功（r4sim c2）、排队取消（a1）；平台暂停/恢复仍未接入 |
| RQ-05 | 人工控制 + 独占 | PARTIAL | E3 | reg/biz f7；真实速度等车端 |
| RQ-06 | 停止入口 + 保护停车 | PARTIAL | E3 | 状态栏改为“停止通道 · 运动可准入/未准入”；保护停车未实现 |
| RQ-07 | 真实位姿 + 时间 + 质量 | PASS | E2/E3 | P0-04：快照不再固定 MATCH，终态按 map_code+checksum |
| RQ-08 | 火情弹窗 + 地图定位 | PARTIAL | E3 | 无可信火源坐标→独立未定位告警，不画伪坐标；有坐标告警的地图投影无数据源 |
| RQ-09 | 防火罩 | BLOCKED | E1 | 无驱动/限位合同 |
| RQ-10 | 导航地图导入 | PASS | E3 | reg/editor |
| RQ-11 | 坐标变换 | PASS | E1/E3 | vitest 坐标向量 |
| RQ-12 | 点位 CRUD/拖动/旋转/示教 | PASS | E3 | reg/editor 10/10；点位图形按类型区分 |
| RQ-13 | 车位/路线/走廊 | PASS | E2/E3 | 闭合=单圈语义写入任务快照；走廊不受执行器支持→拒绝 |
| RQ-14 | 撤销重做/草稿/发布 | PASS | E3 | reg/editor；提示按成功/警告/错误分色 |
| RQ-15 | 地图/场景版本分离；加载确认 | PASS | E2/E4 | P1-01：接收时间过期回执拒绝、加载过期、新加载使旧加载失效 |
| RQ-16 | 发布不可改；版本演进 | PASS | E3 | 归档与加载串行；有进行中加载拒绝归档 |
| RQ-17 | 任务身份、幂等、快照 | PASS | E2/E3 | P1-04 Idempotency-Key（同键异体 409，重试复用键） |
| RQ-18 | 障碍等待/Goal/停车确认/失败/取消 | PARTIAL | E4 | P0-02/03 + 生命周期收口（超时、待核实、受控处置）；平台暂停/恢复未接入 |
| RQ-19 | 设备健康/阈值 | PARTIAL | E2/E3 | 无变化（烟雾单位未验证不套 300 ppm） |
| RQ-20 | 告警确认与处理记录 | PASS | E3 | reg/biz f6 |
| RQ-21 | 定时任务 PREVIEW_ONLY | PASS | E3 | reg/biz f8 |
| RQ-22 | 车云 SIM 联调 | PARTIAL | E4 | r4sim 38 步跨 3 次真实 boot；执行器非 Gazebo |
| RQ-23 | 下行最终门禁 | PASS | E2 | 无新增下行；/tasks/{id}/cancel 对场景任务拒绝（不再生成 cancel_task 下行） |

汇总：PASS 14，PARTIAL 7，BLOCKED 2，FAIL 0（RQ-08 由 PASS 下调为 PARTIAL：地图定位只完成“无可信坐标不定位”一侧）。

## 一·五、成熟度分层（HF1 新增，不混算）

| 层 | 含义 | 本轮状态 |
|---|---|---|
| Web 层（E1–E3） | 单元 / API + 真实 PG/Redis / 真实浏览器 | 99 个场景在此层通过 |
| SIM 层（E4） | 隔离 SIM 真实反馈链；执行器为 SIM 模拟执行器（非 Gazebo，车辆不会真的移动） | r4sim 39/39、R3 SIM 30/30 |
| 真实车辆（E5） | 真实车端执行 | **0 项**；全部未授权、未执行 |

右车道走廊：Web 层只完成“对象保存 + 冻结引用 + 执行器不支持时命名拒绝”；**右车道实际执行未完成，不计入完成**（G03-12）。车辆实际制动/停车性能未验证：静止证据规则只评价证据质量（HF1-1）。

## 二、110 场景逐项

### G01 登录/权限/车辆选择（8）

| 编号 | 场景 | 测试 / 证据 | 环境 | 结果 |
|---|---|---|---|---|
| G01-01 | 管理员登录 + 首次改密 | test_web_r1_min::activate；e2e baseline | E2/E3 | PASS |
| G01-02 | 弱密码/重名拒绝 | test_web_r1_min::test_weak_password_and_duplicate_username_rejected | E2 | PASS |
| G01-03 | 角色授予防自我提权 | test_web_r1_min::test_role_grant_limits_self_escalation_and_unknown_role | E2 | PASS |
| G01-04 | 跨站点 API/WS/媒体/导出隔离 | test_web_r1_min::test_cross_site_api_ws_media_and_export_blocked | E2 | PASS |
| G01-05 | 跨站点读取/取消场景任务 404 | test_web_r4_counterexamples::test_p0_05_* | E2 | PASS（R3 红） |
| G01-06 | 跨站点创建/加载/处置场景任务拒绝 | test_web_r4_lifecycle::test_other_site_operator_cannot_create_load_or_dispose | E2 | PASS |
| G01-07 | 取消/处置按权限（非固定 canCancel） | test_operator_role_cannot_dispose；console-scene-r4 P1-02 | E2/E3 | PASS（R3 红） |
| G01-08 | 多车选择 A→B→A 持久化 | e2e multi-vehicle | E3 | PASS |

### G02 地图显示/坐标/图层/多车（12）

| 编号 | 场景 | 测试 / 证据 | 环境 | 结果 |
|---|---|---|---|---|
| G02-01 | corp 底图原尺寸 + 9 点坐标/朝向 | console-scene-r2 SceneMapCanvas | E1 | PASS |
| G02-02 | 全图/默认视窗 | console-scene-r2 camera | E1 | PASS |
| G02-03 | 地图错配隐藏位姿 | console-scene-r2 mismatch；test_web_r2_console_map | E1/E2 | PASS |
| G02-04 | 离线显示带时间的残影 | console-scene-r2 offline | E1 | PASS |
| G02-05 | R002 不回退旧停车场；刷新后仍为 SCENE_V2 状态【HF1】 | test_r002_*；e2e multi-vehicle（CI 46331745580 失败项已修正）；r4sim a3 | E2/E3 | PASS（R3 红） |
| G02-06 | R002 未配置/错配空态 | console-scene-r4 P0-01；r4sim a3_r002_console_not_configured.png | E3 | PASS |
| G02-07 | R001 旧地图兼容 | r4sim a3_r001_legacy_kept；e2e baseline | E2/E3 | PASS |
| G02-08 | 重叠点位（WP08/HOME）选择列表 | console-scene-r2 WEB-R4 overlap；r4sim a2_overlap_picker（真实浏览器） | E1/E3 | PASS |
| G02-09 | 点位类型图形+颜色+文字 | console-scene-r2 glyph 断言 | E1 | PASS |
| G02-10 | 状态浮层不遮挡顶部点位 | 默认视窗上方留白 16%；r4sim c2 截图 | E3 | PASS（目视） |
| G02-11 | 车辆标记不拦截点位点击 | R3 回归 reg/sim f3 | E3 | PASS |
| G02-12 | 参考路线/规划路径/轨迹区分 | 图例“参考路线（非规划路径）/规划路径/轨迹：无数据源” | E3 | PASS |

### G03 点位/路线/走廊/持久化（20）

| 编号 | 场景 | 测试 / 证据 | 环境 | 结果 |
|---|---|---|---|---|
| G03-01 | 地图点击新增点位 | reg/editor | E3 | PASS |
| G03-02 | 类型修改 | reg/editor | E3 | PASS |
| G03-03 | 拖动 | reg/editor | E3 | PASS |
| G03-04 | 旋转手柄单步撤销 | reg/editor | E3 | PASS |
| G03-05 | 精确坐标输入 | test_web_r1b_scene_persistence；R2 editor | E2/E3 | PASS |
| G03-06 | 引用点删除拒绝 | reg/editor；合同 can_delete_point | E1/E3 | PASS |
| G03-07 | 撤销/重做 | reg/editor | E3 | PASS |
| G03-08 | 路线反向（朝向不变+提示） | reg/editor | E3 | PASS |
| G03-09 | 闭合属性保存 | reg/editor | E3 | PASS |
| G03-10 | 闭合 = 单圈回起点（任务快照） | test_closed_route_single_loop_tolerance_and_corridor | E2 | PASS（新定义，待审） |
| G03-11 | 走廊对象保存/引用 | test_web_r1c_scene_publish_load | E2 | PASS |
| G03-12 | 走廊路线：执行器不支持→命名拒绝（**右车道实际执行不计入**） | test_closed_route_*（EXECUTOR_CORRIDOR_UNSUPPORTED）；巡检对话框原因 | E2/E3 | PASS（仅拒绝语义） |
| G03-13 | 点位容差进入任务快照 | test_closed_route_*（xy/yaw_tolerance） | E2 | PASS |
| G03-14 | 最终航点必须 STOP | 合同向量 ROUTE_FINAL_WAYPOINT_NOT_STOP | E1 | PASS |
| G03-15 | 相邻重复点拒绝 | 合同 ROUTE_REPEATED_ADJACENT_POINT | E1 | PASS |
| G03-16 | 唯一 HOME | test_web_r3_scene_missions（HOME_AMBIGUOUS 规则） | E2 | PASS |
| G03-17 | 栅格检查（空闲/占用/未知/越界） | test_web_r3_scene_versions::test_point_grid_checks_* | E2 | PASS |
| G03-18 | 未知区/越界目标不得建任务 | test_target_on_unknown_grid_is_refused | E2 | PASS |
| G03-19 | 刷新恢复 | reg/editor | E3 | PASS |
| G03-20 | 编辑器成功/警告/错误样式区分 | SceneEditorView noticeLevel | E3 | PASS（未单独截图） |

### G04 巡检/目标导航/返航/任务状态（18）

| 编号 | 场景 | 测试 / 证据 | 环境 | 结果 |
|---|---|---|---|---|
| G04-01 | 巡检对话框选路线并创建 | reg/sim f2 | E4 | PASS |
| G04-02 | 巡检全程含障碍等待→平台确认 | reg/sim f2 | E4 | PASS |
| G04-03 | 目标导航 WP08 成功（3 帧独立证据） | r4sim a2（seq 连续 3 帧；重叠选择列表真实浏览器截图 a2_navigate_wp08_overlap.png） | E4 | PASS |
| G04-04 | 正常 HOME 返航成功 | r4sim c2；test_home_return_full_success_then_next_mission_allowed | E2/E4 | PASS（R3 缺） |
| G04-05 | HOME 差 1.4 m 永不成功 | r4sim b1；reg/sim f4 | E4 | PASS |
| G04-06 | 终态确认超时→待人工核实 | r4sim b1（worker 真实超时） | E4 | PASS |
| G04-07 | 待核实受控处置→失败（非成功）；处置与回执并发无死锁【HF1】 | r4sim b1/c1；test_web_r4_hf1::test_disposition_and_ingress_lock_in_the_same_order | E2/E3/E4 | PASS（HF1-3 修复前死锁） |
| G04-08 | 无静止证据拒绝处置 | test_home_claim_1_4m_off_* | E2 | PASS |
| G04-09 | 排队任务取消（DISPATCHED→CANCELLED，平台见静止后结束）【HF1】 | r4sim a1；test_p1_02_* | E2/E4 | PASS（R3 红） |
| G04-10 | 执行中取消：执行器确认 + 平台静止证据后才结束，否则待核实且阻断新任务【HF1】 | test_web_r4_hf1::test_cancel_after_execution_*；reg/sim f5 | E2/E4 | PASS（3a2f124 红） |
| G04-11 | 取消未确认→待核实 | test_cancel_not_confirmed_goes_to_review | E2 | PASS |
| G04-12 | 未领取过期：无静止证据不视为未执行（待核实阻断），有证据才结束；迟到 ACCEPTED 拒绝【HF1】 | test_web_r4_hf1::test_unclaimed_expiry_*；test_unclaimed_mission_expires_* | E2 | PASS（3a2f124 红；真实栈因 120 s 有效期未跑） |
| G04-13 | 车辆重启→原任务中断待核实 | r4sim c（真实新 boot） | E4 | PASS（R3 红） |
| G04-14 | 执行器链路中断提示 | SceneMissionStrip linkLost（派生，不改状态） | E1 | PARTIAL（未在真实断链下截图） |
| G04-15 | REJECTED/FAILED→平台静止证据后结束，否则待核实【HF1】 | test_web_r4_hf1::test_failed_after_execution_*；reg/sim f5 | E2/E4 | PASS（3a2f124 红） |
| G04-16 | 终态后迟到反馈拒绝并记录 | reg/sim f2（R4 回归修复 d4af442） | E4 | PASS |
| G04-17 | 平台发起暂停 | — | — | BLOCKED（车端接口未定） |
| G04-18 | 平台发起继续 | — | — | BLOCKED |

### G05 人工控制/停止/设备（12）

| 编号 | 场景 | 测试 / 证据 | 环境 | 结果 |
|---|---|---|---|---|
| G05-01 | 人工租约互斥 201/409/释放 | reg/biz f7 | E3 | PASS |
| G05-02 | 停止资格独立于场景状态 | test_web_r3_scene_missions::test_stop_readiness_is_independent_of_scene_state | E2 | PASS |
| G05-03 | 停止链等待取消+ACK+静止帧 | e2e baseline stop patrol | E3 | PASS |
| G05-04 | 软件急停按住确认 | e2e baseline / mutants | E3 | PASS |
| G05-05 | 停止通道≠运动准入；急停未核实时运动准入显示警告【HF1】 | console-v21 WEB-R4-HF1；current-monitor-layout 3 档 | E1/E3 | PASS |
| G05-06 | 禁用按钮明显禁用视觉 | r4sim b1_needs_review.png（禁用为灰色，对比 R3 蓝色填充） | E3 | PASS |
| G05-07 | 车辆启动 | — | — | BLOCKED |
| G05-08 | 车辆关闭 | — | — | BLOCKED |
| G05-09 | 防火罩展开 | — | — | BLOCKED |
| G05-10 | 防火罩停止 | — | — | BLOCKED |
| G05-11 | 防火罩回收 | — | — | BLOCKED |
| G05-12 | 保护停车 | — | — | BLOCKED（服务端未实现） |

### G06 视频/火情/告警（12）

| 编号 | 场景 | 测试 / 证据 | 环境 | 结果 |
|---|---|---|---|---|
| G06-01 | 匿名 WHEP 401 | media/ | E3 | PASS |
| G06-02 | 伪造票据 401 | media/ | E3 | PASS |
| G06-03 | 过期票据 401 | media/ | E3 | PASS |
| G06-04 | 未注册流 404 | media/ | E3 | PASS |
| G06-05 | R001 双路首帧 | media/ | E3 | PASS |
| G06-06 | 切 R002 不串流 | media/ | E3 | PASS |
| G06-07 | 单路断开不影响另一路 | media/ | E3 | PASS |
| G06-08 | 推流恢复后自动重连回到实时 | media/ thermal_auto_reconnect | E3 | PASS（R4 新增） |
| G06-09 | 离开页面释放全部 WHEP 会话 | media/ players_released_on_leave（MediaMTX 0 会话） | E3 | PASS（R4 新增） |
| G06-10 | 火警确认→核实→处理，终态 409 | reg/biz f6 | E3 | PASS |
| G06-11 | 无可信位置告警不绘制伪坐标 | console-scene-r2 LIVE+alarm | E1 | PASS |
| G06-12 | 有合法地图位置/另一地图/旧 boot 告警的地图投影 | — | — | PARTIAL（告警无可信地图坐标数据源，未实现投影） |

### G07 定时/数据/历史/审计（10）

| 编号 | 场景 | 测试 / 证据 | 环境 | 结果 |
|---|---|---|---|---|
| G07-01 | 计划预览 | reg/biz f8 | E3 | PASS |
| G07-02 | preview-run 历史 | reg/biz f8 | E3 | PASS |
| G07-03 | enable → PLAN_EXECUTION_FORBIDDEN | reg/biz f8 | E3 | PASS |
| G07-04 | 任务列表按 SIM_V21_MISSION/状态筛选 | test_task_pages_know_scene_missions_* | E2 | PASS |
| G07-05 | 任务详情场景追溯（地图身份/场景摘要/目标/证据/取消链） | 同上 scene_mission | E2 | PASS |
| G07-06 | 通用取消接口不对场景任务下行 | 同上 USE_SCENE_MISSION_CANCEL | E2 | PASS（R3 缺口） |
| G07-07 | 历史页任务类型/状态中文 | HistoryView 模板 | E1 | PASS |
| G07-08 | 审计：场景任务创建/取消请求/处置 | test_task_pages_*（history/audit SIM_MISSION_ADMIT） | E2 | PASS |
| G07-09 | 报表 PDF/Excel 下载 | e2e baseline | E3 | PASS |
| G07-10 | 基于真实车任务的报表数据 | — | — | BLOCKED |

### G08 版本/并发/时效/安全反例（18）

| 编号 | 场景 | 测试 / 证据 | 环境 | 结果 |
|---|---|---|---|---|
| G08-01 | 旧 boot 反馈拒绝 | test_p0_02_*；向量 R4_P0_02_*；r4sim c BOOT_NOT_CURRENT | E1/E2/E4 | PASS（R3 红） |
| G08-02 | 单帧零速度不确认；1 ms 间隔帧、跨度不足不计【HF1】 | test_p0_03_*；向量 R4_P0_03_*、HF1_1、HF1_4 | E1/E2 | PASS（R3 红；HF1 3a2f124 红） |
| G08-03 | 同帧重复读取不累计；接收时间超前/早于观测/逆序无效【HF1】 | 向量 R4_P0_03_same_frame_*、HF1_2、HF1_3、HF1_5 | E1 | PASS（HF1 3a2f124 红） |
| G08-04 | map_code 错配同 checksum 不确认 | test_p0_04_*；向量 R4_P0_04_* | E1/E2 | PASS（R3 红） |
| G08-05 | 无冻结 map_code 的历史任务不可确认 | 向量 R4_P0_04_request_without_map_code | E1 | PASS |
| G08-06 | 过期加载请求迟到回执拒绝 | test_p1_01_*；向量 R4_P1_01_* | E1/E2 | PASS（R3 红） |
| G08-07 | 同键不同请求 409 | test_p1_04_*；test_idempotency_header_* | E2 | PASS（R3 红） |
| G08-08 | 响应丢失后重试复用原键 | console-scene-r4 P1-04；readiness-validity-r4 | E1/E3 | PASS |
| G08-09 | 场景资格过期禁用 | console-scene-r4 P1-05 | E1 | PASS（R3 红） |
| G08-10 | 场景资格旧 boot/他车作废 | console-scene-r4 P1-05 | E1 | PASS（R3 红） |
| G08-11 | 资格轮询失败立即失效 | console-scene-r4 P1-05 | E1 | PASS（R3 红） |
| G08-12 | 有任务时拒绝加载新场景 | test_load_refused_with_open_mission_* | E2 | PASS |
| G08-13 | 新加载未确认，旧加载不再准入 | 同上 | E2 | PASS |
| G08-14 | 加载进行中拒绝归档（行锁串行） | 同上 SCENE_LOAD_PENDING | E2 | PASS |
| G08-15 | 车辆行锁防并发创建；全平台锁顺序 MapVersion→Robot→Task→SceneLoadRequest【HF1】 | test_web_r3_scene_missions；test_web_r4_hf1 真实 PG 并发 | E2 | PASS（HF1 修复前 DeadlockDetected） |
| G08-16 | 读取资格竞态 A→B→A（HF1 起 CI 必跑，不依赖冻结环境）【HF1】 | e2e readiness-race | E3 | PASS |
| G08-17 | 最终发布门禁/无未门禁下行 | test_web_r1a_final_publish_gate；test_web_r1b_no_ungated_downlink | E2 | PASS |
| G08-18 | R002 旧任务入口服务端拒绝 | test_r002_*；r4sim a3（4 个入口 409） | E2/E4 | PASS（R3 红） |

### 汇总

| 组 | 场景 | PASS | PARTIAL | BLOCKED |
|---|---|---|---|---|
| G01 | 8 | 8 | 0 | 0 |
| G02 | 12 | 12 | 0 | 0 |
| G03 | 20 | 20 | 0 | 0 |
| G04 | 18 | 15 | 1 | 2 |
| G05 | 12 | 6 | 0 | 6 |
| G06 | 12 | 11 | 1 | 0 |
| G07 | 10 | 9 | 0 | 1 |
| G08 | 18 | 18 | 0 | 0 |
| 合计 | 110 | 99 | 2 | 9 |

99/110 与 R3 报告数字相同但构成不同：R3 中被指挥部质疑的项（排队取消、正常 HOME、跨站点、旧 boot、单帧静止、map_code、过期回执、幂等、资格时效、R002 旧路径）现均有修复前红色记录与修复后证据；G04-14、G06-12 如实降为 PARTIAL。BLOCKED 9 项均依赖车端接口或真实车辆，不在本轮伪造。

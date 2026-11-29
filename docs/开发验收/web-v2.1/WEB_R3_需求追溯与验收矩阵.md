# WEB-R3 需求追溯与产品验收矩阵（RQ-01 … RQ-23）

基线 78d283d → 代码 991eac0。状态定义：**PASS** 已执行并通过（附证据）；**PARTIAL** 部分能力完成；**SPEC** 合同/设计存在；**BLOCKED** 等待车端或真实环境；**FAIL** 实际失败。成熟度：E1 单元、E2 API+真实 PG/Redis、E3 真实浏览器端到端、E4 隔离 SIM 真实反馈链（SIM 模拟执行器，非 Gazebo）、E5 真实车辆（未授权，不适用）。

证据路径均相对于证据 ZIP 根目录。`sim/` = r3_sim_mission_flows（30 步），`editor/` = r3-editor-flow（10 步），`media/` = r3-media-flow（8 步），`biz/` = r3-business-flows（7 步），`corp/` = r2-corp-capture（12 检查），`gates/` = 门禁与既有 E2E 日志。

## 一、RQ 追溯

| RQ | 需求 | 状态 | 成熟度 | 证据 / 说明 |
|---|---|---|---|---|
| RQ-01 | 综合控制台：地图主导、视频辅助、状态栏、任务栏常驻 | PASS | E3 | gates/e2e_baseline_media.txt（current-monitor-layout 三档）、gates/e2e_mutants.txt、corp/ 三档截图 |
| RQ-02 | 车辆选择 + REAL/SIM 标识 | PASS | E3 | multi-vehicle E2E；corp/ A→B→A；sim/ 截图“部署 SIM / 车辆 SIM” |
| RQ-03 | 一键启动/关闭 + 设备健康 | BLOCKED | E1 | 服务端 start/shutdown_vehicle 恒不可用并给出原因（ACTION_NOT_SUPPORTED_BY_PROTOCOL）；等车端设备生命周期接口 |
| RQ-04 | 巡检、暂停、继续、目标导航、返航、取消 | PARTIAL | E4 | 巡检/目标导航/HOME 返航/取消：sim/ f2–f5、f4 PASS（SIM 执行器）；暂停/恢复：车端上报 PAUSED 可显示（f5），平台发起的暂停/恢复 SIM 合同未接入 → 按钮禁用并显示原因 |
| RQ-05 | 人工控制 + 独占控制权 | PARTIAL | E3 | biz/ f7 租约互斥 201/409/释放；baseline 租约 E2E；真实速度执行等车端 |
| RQ-06 | 固定停止入口 + 独立保护停车 | PARTIAL | E3 | 停止/软件急停常驻、资格独立于地图状态（test_web_r3_scene_missions::test_stop_readiness_is_independent_of_scene_state、biz/ f7）；保护停车服务端未实现 → 禁用+原因 |
| RQ-07 | 真实 X/Y/yaw + 数据时间 + 质量 | PASS | E3 | R3-0 E：pose_quality 单一规则；red_console_before/after.json；状态栏/地图/示教一致；真实车数据源 BLOCKED（见 R2 交接文档） |
| RQ-08 | 火情弹窗 + 地图定位；原因解释 | PASS | E3 | biz/ f6 横幅；corp/ 无可信位置时独立告警（R2 fire 截图）；资格原因中文化 |
| RQ-09 | 防火罩面板 + 真实限位反馈 | BLOCKED | E1 | 面板存在，fire_shield_* 恒 DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED；无车端驱动/限位 |
| RQ-10 | PGM/PNG + YAML 安全导入 | PASS | E3 | R2 已验收；R3 corp 导入在 sim/ editor/ corp/ 均经服务器 API |
| RQ-11 | 世界↔屏幕变换 | PASS | E1/E3 | 16 组坐标向量 + 非零 yaw（vitest）；9 点浏览器对拍（R2） |
| RQ-12 | 点位 CRUD、拖动、旋转、精确输入、示教 | PASS | E3 | editor/ 10 步：地图点击新增+类型、拖动/旋转单步撤销、引用删除拒绝、栅格检查；示教资格（test_web_r2_teach_trust 14 例） |
| RQ-13 | 车位、路线排序/方向、走廊 | PASS | E3 | editor/ 路线改名/闭合/长度/反向（朝向不变+提示）；排序/停靠属性（R2 editor flow）；走廊对象保存（R1C） |
| RQ-14 | 撤销重做、草稿保存、发布校验 | PASS | E3 | editor/；REVISION_CONFLICT（R2） |
| RQ-15 | 导航地图与业务场景版本分离；发布≠加载；无回执不作任务依据 | PASS | E4 | R3-0 D（身份=code+checksum）；sim/ f1：草稿/发布未加载拒绝，旧 boot 回执不确认，确认后才准入 |
| RQ-16 | 禁止改 PUBLISHED；版本演进 | PASS | E3 | editor/ 发布后只读→复制新草稿→归档；test_web_r3_scene_versions |
| RQ-17 | 任务唯一身份、幂等、路线快照 | PASS | E2/E4 | client_request_id 幂等、车辆行锁、TASK_CONFLICT（test_web_r3_scene_missions）；路线快照冻结（sim/ f2） |
| RQ-18 | 障碍等待、暂停/恢复、Goal 关联、真实停车确认、失败/取消 | PARTIAL | E4 | WAITING_OBSTACLE、PAUSED 显示；乱序 STALE_SEQ、终态迟到 TASK_ALREADY_TERMINAL 拒绝；REJECTED→FAILED；取消需执行器回执；车端声称完成但位姿差 1.4 m → 待终态确认（f4）。平台发起暂停/恢复未接入 |
| RQ-19 | 设备健康与观测时间；电量/温度/烟雾阈值 | PARTIAL | E2/E3 | 烟雾单位服务端语义统一、未验证不套 300 ppm（measurements-r3 测试、状态栏截图）；温度传感器不配置（G3-R2）；真实单位待车端 |
| RQ-20 | 告警确认与处理记录 | PASS | E3 | biz/ f6：确认→核实→处理，actions 含操作人/时间，终态再操作 409 |
| RQ-21 | 定时任务配置、预演、历史；PREVIEW_ONLY | PASS | E3 | biz/ f8：预览、preview-run 历史、enable → PLAN_EXECUTION_FORBIDDEN |
| RQ-22 | 车云 SIM 联调（真实 API/PG/Broker/WS） | PARTIAL | E4 | sim/ 30 步真实 API/PG/Redis/mosquitto/ingress；执行器为 SIM 模拟执行器，Gazebo/VM 位姿未接入 |
| RQ-23 | dispatcher 最终门禁覆盖 | PASS | E2 | 既有 test_web_r1a_final_publish_gate / no_ungated_downlink 全绿；R3 未新增任何下行 |

汇总：PASS 15，PARTIAL 6，BLOCKED 2，SPEC 0，FAIL 0。

## 二、八组产品验收（复用既有测试，按业务场景计）

| 组 | 场景数 | 已执行 PASS | BLOCKED | 主要证据 |
|---|---|---|---|---|
| G01 登录/权限/车辆选择 | 8 | 7 | 1（角色细分操作权限真实车下） | baseline、multi-vehicle、test_web_r1_min、首登改密 |
| G02 地图显示/坐标/图层/多车 | 12 | 12 | 0 | corp/ 12 检查、vitest 坐标、R2 mismatch/offline |
| G03 点位/路线/走廊/持久化 | 20 | 20 | 0 | editor/ 10 步 + R2 editor 12 步、scene 单测 |
| G04 巡检/目标导航/返航/任务状态 | 18 | 15 | 3（平台暂停、平台恢复、真实车执行） | sim/ 30 步、test_web_r3_scene_missions |
| G05 人工控制/停止/设备 | 12 | 6 | 6（启动/关闭/防火罩×3/保护停车） | biz/ f7、baseline 停止链 |
| G06 视频/火情/告警 | 12 | 12 | 0 | media/ 8 步（真实 MediaMTX）、biz/ f6 |
| G07 定时/数据/历史/审计 | 10 | 9 | 1（基于真实任务记录的报表数据） | biz/ f8、baseline 报表下载、审计记录 |
| G08 版本/并发/时效/安全反例 | 18 | 18 | 0 | R3-0 反例、R2-3 反例、readiness-race、receipt 向量 |
| **合计** | **110** | **99** | **11** | 测试数量不等于场景数；BLOCKED 项均为车端接口或真实环境依赖 |

## 三、九条关键端到端流程

| # | 流程 | 结果 | 证据 |
|---|---|---|---|
| 1 | 导入 corp→编辑→保存→发布→SIM 加载→首页确认 | PASS（E4） | sim/ f1_*（含旧 boot 回执拒绝）、editor/ |
| 2 | 选择路线→准入→执行反馈→终态 | PASS（E4） | sim/ f2_*（路线对话框、等待障碍、平台确认、终态迟到拒绝） |
| 3 | 选择地图点→目标任务→反馈 | PASS（E4） | sim/ f3_* |
| 4 | HOME 返航→反馈 | PASS（E4，负例） | sim/ f4_*：目标=场景 HOME；车端声称完成但位姿不符 → 待终态确认，阻塞新任务 |
| 5 | 暂停、恢复、取消及异常回执 | PARTIAL | sim/ f5_*：车端 PAUSED、取消请求→CANCELLED、乱序拒绝、REJECTED→FAILED；平台暂停/恢复 BLOCKED |
| 6 | 火情→确认→处理→归档 | PASS（E3） | biz/ f6_* |
| 7 | 人工租约与安全冻结 | PASS（E3） | biz/ f7_* |
| 8 | 定时预演与历史 | PASS（E3） | biz/ f8_* |
| 9 | R001 原有业务回归 | PASS（E3） | biz/ f9、corp/ r001_legacy_map、baseline/multi-vehicle/console-states |

三档分辨率：corp/（1366/1680/1920）、sim/ f4_pending_1366x768 / 1920x1080、editor/ draft_1366x768 / 1680x900。

# C02 夜间实施切片台账 — 2026-12-02（北京）

基线：`5027dcec64a471ee2d54a67675fe9122b01c9d5d`
分支：`feature/firebot-r002-web-closure-01`（工作树 C:\Users\13576\Desktop\web_robot_c02）
提交（本地恢复点，未推送）：22089d7 → 4b334d5 → 55320ec → f16fba8 → 4e5be0f → 78d127d → d7af319 → 153bb15
门禁：REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=NONE · VEHICLE_MUTATION=NONE · SCHEDULE_EXECUTION=PREVIEW_ONLY
（本夜未获新推送授权：以上提交全部为本地提交，未 push）

## W1 地图与车位（LOCAL_TEST_PASS）
- lib/scene-editor：validatePolygonRing（自交/重复顶点/零面积/非有限）、rectangleCorners、
  detectRectangle、updateSlot（rename 原子同步关联点引用 K02）、moveSlot/rotateSlot、
  nextFreeCode 自动编号（删除可复用）、RETURN_HOME 歧义提示
- SceneEditorView：车位画布渲染/选择、矩形绘制+手绘多边形工具（双击/回车完成、Esc 取消）、
  拖拽/旋转（一次撤销一步）、属性检查器（编号/启用/中心/朝向/顶点编辑/长宽识别）、
  beforeunload 保护、FIRE_OPERATION 20–30cm 待验证提示
- SceneMapCanvas：V2 车位图层 + slotClick（仅预览不运动）+ 键盘可达 + 图例
- SceneSlotBar：关联检测/作业点目标、无目标提示+编辑器入口（map.edit）、停用标记；
  选点后仍走 ScenePointBar 单一确认
- contracts_v21：polygon_ring_issues 共享规则；发布恰好 1 HOME（0→MISSING、>1→AMBIGUOUS）
- router _validate：保存路径车位多边形校验（同一共享规则）
- 测试：前端 scene-editor 28/28、scene-slot-bar 5/5；后端 W1 反例 9/9；既有场景回归 101 过 1 跳

## W2 任务与语音（LOCAL_TEST_PASS）
- 服务端 mission_view.mission_policy 投影（按 kind 固定 FOLLOW_ROUTE_STOP/GOAL_NAV_AVOID/
  RETURN_ROUTE_STOP；非 wire 字段，前端不得作为输入）
- voice-profile 纯函数：V1/V2/V3 映射、障碍仅巡检/返航、事件键去重、稳态重复（SIM 10s）、
  终态/暂停/boot 变更停循环、安全事件无合同不播；useVoiceAnnouncer + VoiceStatusChip（试听带非执行标记）
- SceneMissionStrip 策略展示；障碍相位（WAITING_OBSTACLE）沿用既有状态机展示
- 测试：voice-profile 11/11、chip 4/4；后端 r3 策略断言（原文件扩展）5/5

## W3 监测火情（LOCAL_TEST_PASS）
- preview_alarms 纯函数（服务端权威严格 >：电量<50%、温度>80℃、烟雾>300ppm 且单位已验证；
  49.9/80.1/300.1 触发，50/80/300 不触发；raw/% 永不触发）
- robot_state 投影：每通道独立 CONNECTED 时效（心跳不续期旧通道）；温度无已验证来源→
  basis=NO_VERIFIED_SOURCE 不造值
- 前端 measurements 严格 > 同步 + OWNER 文案；DeviceSnapshot 电量/烟雾/温度行显示服务端提示或 basis
- 测试：后端 11/11；前端 6/6

## W4 人工控制与机械面板（LOCAL_TEST_PASS）
- device-presentation 冻结投影：伸缩杆/水阀/前后升降/门帘/防火罩，全动作 allowed=false +
  未接入真实设备合同原因；反馈恒 UNKNOWN；SIM fixture 明确「模拟设备反馈」
- 后端合同反例：readiness 动作表无任何机械动作键（无后门端点）；
  fire_shield_* 保持 DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED
- 测试：前端 4/4；后端 3/3

## W5 定时计划（LOCAL_TEST_PASS；持久化 BLOCKED）
- plans/v2-preview 只读端点：未来 5 次（Asia/Shanghai）+ 冻结身份快照 + 计划期原因 +
  运行期门禁清单；persistable=false；零副作用（不写计划/occurrence/Task/Command/Outbox）
- PatrolView V2 预演面板 + 「启用自动执行（未授权）」禁用按钮
- 持久化与真实自动执行：U19 迁移未获批准 → BLOCKED（已按任务书在本地实现预演闭环）
- 测试：后端 7/7

## W6 记录与报表（LOCAL_TEST_PASS）
- SIM_V21_MISSION 任务可生成 HTML/PDF/XLSX（中文）；数据源标注 SIM 闭环非真实巡检报告；
  无采样 observation_total=0；未终态标注不视为成功；FAILED 如实；legacy 路径不变
- 测试：后端 5/5

## W7 整体 QA（LOCAL_TEST_PASS + 环境差异已定性）
- 前端：eslint 0、prettier 全绿、vue-tsc 0、vitest 359/359（42 文件）、生产构建通过
- 后端：干净库全量 apps/api/tests + 脱敏脚本（去 1 项 Windows 平台限制用例），
  唯一失败 teach_trust[POSE_FROM_FUTURE] 在干净 5027dce 基线同样复现 → 零回归
  （顺序依赖为既有问题；CI Ubuntu 新库不受影响）
- 迁移清单：check_migration_manifest.py PASS（13 revisions）；宿主/本地 manifest 规范化哈希一致
- E2E（Playwright 真实浏览器 + compose 全栈）：
  - W1 车位闭环 spec 通过（绘制/改名/保存重载/点关联/发布门禁）
  - 全量：32 过 2 跳 2 败；两败项（baseline stop-patrol、report downloads）在干净
    5027dce 基线包上同样失败 → 环境依赖既有问题，非本夜回归
  - 布局门禁曾失败 → 修复（导航禁收缩）后通过；基线包对照证实修复有效性
- 本轮修复：apiErrorText 具体原因展示、以选中点建车位回写关联、侧栏导航禁压缩、
  e2e 等待 router.replace 落定

## 未实现/明确 BLOCKED（不冒充完成）
- E5 真实车辆：NOT_AUTHORIZED（全部保持）
- 右车道真实执行能力：SIM 执行器 corridor 不支持 → 保留拒绝（EXECUTOR_CORRIDOR_UNSUPPORTED）
- 导航遇障专用语音：未定义 → 不播（已测试 null 行为）
- 20–30cm 作业间隙：待现场验证（车体/门帘包络/定位误差），UI 仅提示
- 温度真实来源：平台无已验证摄氏温度源 → NO_VERIFIED_SOURCE
- 机械真实反馈/互锁/限位：车端合同缺失 → 全禁用
- 定时持久化/执行：U19 迁移与执行授权未获批准
- 视频真实解码（S07/U22）：需 MediaMTX 隔离栈 → NOT_RUN

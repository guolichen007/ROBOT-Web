# C02 夜间实施切片台账 — 2026-12-02（北京）

基线：`5027dcec64a471ee2d54a67675fe9122b01c9d5d`
分支：`feature/firebot-r002-web-closure-01`（工作树 C:\Users\13576\Desktop\web_robot_c02）
提交（本地恢复点，未推送）：22089d7 → 4b334d5 → 55320ec → f16fba8 → 4e5be0f → 78d127d → d7af319 → 153bb15 → 4e2b864 → 713f087
（本夜未获新推送授权：以上提交全部为本地提交，未 push）

## DAY06-A6 追加（2026-12-02 白天，本批）
提交：e3a1123（A1 后端）→ 6deee0a（A1 Web）→ 5cb496b（A2 收口），未推送，见
`web-c02-day06-a6-evidence/`。

### A1 右侧 1 m 作业（LOCAL_TEST_PASS / SIM_PASS 待 CI）
- 名义契约（OWNER 2026-12-02）：净距 1.0 m、门帘 0.5 m、车体 3.0×1.5（R3 候选），废止 20–30 cm
- 纯几何（前端 operation-geometry.ts / 后端 operation_geometry.py 同公式）：f=(cos,sin)、r=(sin,−cos)；
  车体四角、门帘候选带（整条右侧长边 0.5 m，CANDIDATE）、横向包络 1.5sin(a)+0.75cos(a)−0.75（a≤20°）
- 服务端权威预检 POST /scenes/{id}/operation-precheck：advisory 只读；planned 计算、measured/minimum 恒 null、
  safe_to_deploy 恒 false；DRAFT/PUBLISHED 均可读；栅格按包络多边形采样（未知区不可伪通过）
- 编辑页：选车位→选边界边（q=边中点非车位中心）→建议 p=q−1.75·r→预览/微调→确认草稿（一次 undo）→保存重载一致
- 运行页：选中 FIRE_OPERATION 点→服务端预检显示（名义/计划/实测null/验证状态/来源/map identity）+ 画布车体/门帘带
- 无迁移：复用 FIRE_OPERATION pose 持久化，0013 不变，旧 digest 不重算，历史任务不动
- 测试：前端 382/382（+23）、后端预检 6 项、E2E 编辑页闭环 1 项；G08 旧 20–30 cm 活跃文案清除

### A2 收口（LOCAL_TEST_PASS）
- teach_trust POSE_FROM_FUTURE：未来时间戳明确拒绝（future 先于 stale）；测试未来戳执行期求值（原 import 期
  求值在慢平台上过期，基线同样复现）
- 媒体票据禁用语义：compose MEDIA_TICKET_SECONDS=2 下，停用后断言改用同用户新签发票据 → 403（不再被过期 401 掩盖）
- mqtt-ingress：stop-operation 取消的巡检不再 resume_state=AVAILABLE（故意停止≠可续跑）；E2E fixture 增加
  return-dock 送回等待区（PATROL_START_REQUIRES_WAITING_AREA 资格断言保留）
- 后端 Linux 容器全量门禁：ruff/format/mypy + manifest/迁移矩阵 + 966 passed 3 skipped（CI 同源流程）
- E2E（compose 全栈 + 正确 E2E_ADMIN_PASSWORD）：夜间两败项（stop-patrol、report downloads）复跑通过；
  全量见 evidence 日志
- 协议 handoff schema sha 更新；协议资产 LF 归一；python-test 镜像对齐 CI（python3 路径/openssl）

## W1 地图与车位（LOCAL_TEST_PASS）
- lib/scene-editor：validatePolygonRing（自交/重复顶点/零面积/非有限）、rectangleCorners、
  detectRectangle、updateSlot（rename 原子同步关联点引用 K02）、moveSlot/rotateSlot、
  nextFreeCode 自动编号（删除可复用）、RETURN_HOME 歧义提示
- SceneEditorView：车位画布渲染/选择、矩形绘制+手绘多边形工具（双击/回车完成、Esc 取消）、
  拖拽/旋转（一次撤销一步）、属性检查器（编号/启用/中心/朝向/顶点编辑/长宽识别）、
  beforeunload 保护、FIRE_OPERATION 作业间隙提示（已更新为 1 m 名义）
- SceneMapCanvas：V2 车位图层 + slotClick（仅预览不运动）+ 键盘可达 + 图例 + A1 作业包络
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
- 作业间距现场验证：名义 1 m/门 0.5 m 为规划值，实测作业侧净距/门帘实际包络/机械状态
  待现场证据 → 保持 PENDING_VERIFICATION（FIELD_PENDING）
- 温度真实来源：平台无已验证摄氏温度源 → NO_VERIFIED_SOURCE
- 机械真实反馈/互锁/限位：车端合同缺失 → 全禁用
- 定时持久化/执行：U19 迁移与执行授权未获批准
- 视频真实解码（S07/U22）：需 MediaMTX 隔离栈 → NOT_RUN

# DECISIONS｜决策记录（终态）

区分：OWNER 决策 / 源码事实 / 假设（ASSUMPTION）。
资料优先级：OWNER 最新决策/STATE.json > 本执行包 > 原交接 > 指定 Git 基线 > 旧报告。

## OWNER 决策（执行包 V2.1，2026-12-03）

- D-001..D-008：连续执行、两轮修复、压缩协议（/compact 不支持→COMPACTION_CHECKPOINT 落盘继续）、不 commit/push、视觉不自行裁决、安全硬门禁（见 FINAL_REPORT §10）。

## 源码事实（本会话定向核对）

- F-001 远端基线 SHA identical；隔离 worktree 创建干净（EV-001）。
- F-002 原车 ZIP 本地副本 SHA=`75453862…` ≠ 包预期 `ca641359…` → **未使用**；Phase 5 依据=执行包已核验事实（02 文档 §6）。
- F-003 task-worker `reconcile_robot_states` 按 last_seen 将无心跳车辆降级 STALE→OFFLINE（e2e 需持续 keepalive）。
- F-004 pose_quality：robot 非 ONLINE 时 pose 直落 OFFLINE（本地 watchdog 显示 STALE 窗口很短）。
- F-005 R1C 布局合同：`.console-side > *` 只能有视频面板（新面板挂地图下方 strip，默认折叠）。
- F-006 SIM_V21_MISSION 重启 → NEEDS_REVIEW（interrupt_on_reboot，DB 实证）；车端自报 needs_review 被 schema 1.3 拒绝。

## 关键实现决策（本轮）

- 时间语义：ros_observed_at/bridge_received_at/server_received_at 三分；envelope 不冒充 ROS stamp。
- 车端 LAN 网关 stdlib-only（车端 Python 3.8，无 FastAPI）。
- 轨迹只入 LIVE 样本；boot/map/frame 任一变化即重置；HIDDEN 清轨。
- e2e 数据注入：mosquitto_pub（docker exec）+ psql 合成任务行；afterAll 清理 R2-E2E-% 任务并解绑控制台。
- 面板默认折叠（不挤占 R1C 视频列）；KPI 溢出通过 table-layout:fixed + min-width:0 修复。

## 假设（ASSUMPTION）

- 现场实际定位 Provider 未核验（实车默认 none）。
- 3.0×1.5m 为 URDF 源码名义值，非现场测量。

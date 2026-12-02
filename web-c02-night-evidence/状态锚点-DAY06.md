# Firebot R002 DAY06-WEB-CLOSURE-01 本地状态锚点（私有，不含凭证）

更新：2026-12-02（北京，Day06 夜间 + DAY06-A6 白天）｜执行者：桌面 CC（本工作树）

## 安全门（不变）
REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=NONE · VEHICLE_MUTATION=NONE ·
SCHEDULE_EXECUTION=PREVIEW_ONLY · 无新推送授权（全部本地提交未 push）·
无迁移授权（U19 未落地，云端未应用任何迁移）· C02 未上云

## C01（云，已授权隔离部署）
- 状态：SOURCE_VERIFIED + CLOUD_UAT_PASS（入口可访问，详见 C01-cloud-evidence.md）
- S3 恢复（首探已完成+指纹对拍）→ S4 0010→0013 迁移+seed → S5 旧镜像兼容 → S6 隔离/冻结/
  SIM 拒绝/火警注入/observer 零下行 → S6b corp 导入（DRAFT 9点）→ S6c OWNER 账号就绪
- OWNER 入口：https://localhost:28084（SSH 隧道，说明见 OWNER-ACCESS.md，服务器 mode 600）
- 生产与旧候选（28083）只读对照不变；候选 ready=503 为冻结态预期
- DAY06-A6 复核：五容器 Up、镜像 digest sha256:332d0da9…、下行冻结、登录页 200
  （隧道需本地重拉，见 firebot-c01-cloud 记忆）

## C02 DAY06-A6（本地分支 feature/firebot-r002-web-closure-01 @ 8135e81（证据包 HEAD ff24a29，docs-only））
- A1 1 m 右侧作业：LOCAL_TEST_PASS（前端 382/382、后端预检 6/6、E2E 编辑页闭环通过）
- A2 收口：LOCAL_TEST_PASS——后端 Linux 容器全量 966 passed 3 skipped；
  E2E 全量 35 passed 2 skipped（夜间两败项复跑通过）
- 证据：web-c02-day06-a6-evidence/（diff 5027dce..HEAD 与 713f087..HEAD、backend-linux-gate.log、
  e2e-full.log、frontend-gate.txt、SHA256SUMS）
- 未推送；新 SHA 推送/CI/隔离部署待 OWNER 授权（同 SHA 10/10 标准）

## C02（夜间历史 @ 4e2b864）
- W1 LOCAL_TEST_PASS｜W2 LOCAL_TEST_PASS｜W3 LOCAL_TEST_PASS｜W4 LOCAL_TEST_PASS｜
  W5 LOCAL_TEST_PASS（持久化 BLOCKED）｜W6 LOCAL_TEST_PASS｜W7 LOCAL_TEST_PASS
- 前端 vitest 359/359 + TSC/ESLint/Prettier/构建全绿
- 后端干净库全量：560 选中（去 1 项 Windows 平台限制）→ 559 过 1 败；
  该失败（teach_trust 未来位姿用例）在干净 5027dce 基线同样复现 → 零回归
- E2E 真实浏览器（compose 全栈）：32 过 2 跳 2 败；两败项在干净 5027dce 基线包上
  同样失败 → 环境依赖既有问题；W1 车位闭环 spec 通过；布局门禁修复后通过
- 未推送；新 SHA 推送/部署待 OWNER 授权

## 主要风险处置记录
- K02 车位改名丢关联：slot_id 稳定 + updateSlot 原子 rename 同步引用（前端）+ 服务端
  slot_id 权威（既有）；前后端反例齐备 → 关闭（Web 侧）
- K04 烟雾 raw/% 当 ppm：预览规则单位+verified 双门槛；raw/percent 永不触发；边界严格 >
  （合同变更日志：历史 >= 与本次 > 差异已在 preview_alarms 与 C02-slice-ledger 记录）
- K07 HOME 唯一：发布 0→MISSING、>1→AMBIGUOUS（contracts 层强制）；草稿可修复
- K08 调度绕过 PREVIEW_ONLY：v2-preview 只读零副作用 + 无执行端点 404/405 + 既有
  task-worker 硬拒 → Web 侧关闭（执行授权仍未放开）
- K09 机械 ACK 当物理完成：无端点、无反馈来源、恒 UNKNOWN → 保持 BLOCKED（车端合同）
- K06 候选凭证隔离：S4 lock-timeout 失败暴露默认 URL 风险后改为 effective_database_url
  （读 secret 文件）；候选 DB 凭证与 URL 一致性已核验

## 待授权/待确认（下一批最小清单）
1. OWNER：C01 登录体验与缺陷反馈（首登强制改密）
2. OWNER：C02 新 SHA 推送授权（同 SHA CI 10/10 后方可推送）
3. 总控：U19 迁移评审（本地 0014 草案未建——预演已无需迁移；持久化需批准）
4. 车端：温度 celsius 来源（/thermal/max_temp 合同）、烟雾 ppm 标定、机械互锁/限位、
   车载语音执行、20–30cm 展开包络
5. VM：右车道/避障/返航几何（R3/NAV-SIM-A/B），不重复发包

## 证据位置
- 云端证据：/srv/u-dao/projects/firebot/staging/r4-c01/evidence/（服务器）
- 本地证据：web-c02-night-evidence/（本工作树，未提交）

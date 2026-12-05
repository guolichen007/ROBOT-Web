# REPAIR-SIMULATION-R1 状态锚点

- 更新：2026-12-05（**终态：全部 Phase 0-8 PASS，交付完成；状态锚点 `R1_COMPLETE_WITH_QA_FOLLOWUPS`**）
- worktree：`C:\Users\13576\Desktop\web_robot_r002` @ `feature/firebot-r002-web-hardware-ready-02`
- HEAD：`1ce986f262b7cc6db40573db14a4be544f658e4b`（OWNER 已于 2026-12-04 16:00 提交并推送 R1 全量；本文件原“未 commit/push”记载 superseded，以 git 为准）
- R002-R11 A3（2026-12-05）交付卫生：FINAL_REPORT/NEXT_RESUME 明文测试凭据已占位符化；
  secret scan 记录范围/工具/规则/排除项/退出码（不再白名单为安全）；
  SHA256SUMS 100% 覆盖全部 payload（修复 manifest/scan 报告未覆盖与 FINAL_REPORT 哈希不符）；
  交付包重打包为 `artifacts/Firebot_R002_REPAIR_SIMULATION_R1_Delivery_20261205_rev2.zip`（101 成员、CRC PASS、无危险路径）；
  补齐 PDF 持久化原始证据（`07_report_pdf/`：pytest 2P exit 0 日志 + 真实 API 容器重启前后 PDF 字节级一致）；
  auth refresh 401 分类（`logs/auth-refresh-401-classification.md`：20/20 为登录态无 refresh cookie 模型的预期拒绝）。

## 终值

- 后端全量（fresh DB，Linux 容器）：**1073 passed / 1 failed / 2 skipped**（1F=CRLF 行尾基线，非回归）
- 后端定向（Windows）：R1 相关 38P + r1b/r3 修复后 14P
- Edge：52 测试 exit 0（gateway 16 / ros_typed_map 4 / typed_providers 10 / location_provider 17 / e2e_sim_chain 5）
- Web：vitest 479P、vue-tsc 0、eslint 0
- 浏览器本 spec：10/10（1920×1080，SIMULATED；双路真实解码首帧 + WHEP 释放/重连）
- 全链路统一入口：FULL_CHAIN_RESULT ALL_PASS 32/32 + 浏览器 spec（r1-official-entry）
- 全量 E2E：50 passed / 3 skipped / 0 failed
- 证据：93 文件 / 0 凭据命中 / SHA256SUMS 93 项；交付 ZIP `artifacts/Firebot_R002_REPAIR_SIMULATION_R1_Delivery_20261204.zip`（96 项，无 Trace/凭据/缓存）
- 栈：本轮 project 已按入口脚本停止；firebot-p1-pg/redis 保留；旧 firebot-test-*/fb-test-* 未动

## Phase 状态

| Phase | 状态 |
|---|---|
| 0 恢复与安全隔离 | PASS |
| 1 P0 Canonical Pose（R1-POSE-01） | PASS（17/17 矩阵；合并 31P 无回归） |
| 2 Edge State / LAN Gateway / Fake Command（R1-LAN-01..04） | PASS（gateway 16/16 等） |
| 3 ROS Typed Callback + Telemetry Normalization（R1-ROS-01 / R1-TEL-01） | PASS（Edge 4/4、API 5/5、vitest 12/12；浏览器部分待 spec 收口） |
| 4 视频唯一 owner + R002 双路合成首帧（R1-VIDEO-01/02） | 代码 PASS（vitest 9/9；compose R002 RGB/Thermal 源 healthy；spec 首帧用例待跑） |
| 5 地图 DRAFT 渲染与身份边界（R1-MAP-01） | 代码 PASS（SceneMapCanvas data-grid-loaded/元数据证据属性；spec 用例待跑） |
| 6 单次全链路 Edge→Web（R1-E2E-01） | **PASS**（full_chain_runner 32/32 ALL_PASS：S1-S6 + LAN 命令矩阵；浏览器 spec 在复跑收口） |
| 7 PDF 404 / Report Asset Persistence（R1-REPORT-01） | PASS（API 2/2 + 既有报告回归 22/22；named volume + READY fast-path 文件核验 + Asset 幂等更新） |
| 8 终局回归、安全收尾、证据封装 | PASS（Linux 全量 1073P/1F/2S——1F=CRLF 行尾基线；全量 E2E 50P/3S/0F；交付 rev2 见文件头） |

## R1 增量修改（Phase 3 之后新增）

- `apps/api/app/modules/reports/router.py`：`_report_files_exist`；generate READY fast-path 文件核验（缺失→幂等重建）；download 区分 REPORT_FILES_MISSING；Asset 行重建时更新而非重复插入
- `compose.test.yml`：api 挂 `firebot-test-assets:/data/assets` + `ASSET_ROOT=/data/assets`；nginx 端口 loopback（此前已改）；顶层 volumes 声明
- `apps/web/src/components/monitor/VideoSurveillancePanel.vue`：floatingTypes 互斥 owner；`MonitorView.vue`：floatingStreamTypes 计算与传参
- `apps/web/src/components/SceneMapCanvas.vue`：rasterLoaded/@load/@error + data-grid-loaded/data-map-{resolution,width,height,origin} 证据属性
- `apps/web/e2e/web-r2-hardware-ready-02.spec.ts`：ESM import.meta.url 仓库根；R2_COMPOSE_PROJECT 全链路化；beforeAll 走 workingPassword；R1 describe 新增（遥测单一数据源/pose 负例/地图绘制/map 错配/双路首帧+WHEP 释放重连）；activeBoot 独立 boot（旧 boot 会话终结后不得重建）
- 新测试：`apps/api/tests/test_web_r2_report_persistence.py`（2 用例）、`apps/web/tests/video-surveillance-exclusion.test.ts`（5 用例）
- 新脚本：`integration/ros1/vehicle-edge/tests/full_chain_runner.py`、`scripts/run-r2-repair-sim.ps1`

## 关键问题与修复（本阶段）

1. **spec beforeAll 硬编码 bootstrap 密码**：loginPage 的 designed 流程会把 bootstrap 密码轮换为 E2E_CHANGED_PASSWORD（must_change 强制改密）→ beforeAll 改用 workingPassword。
2. **named volume 权限**：/tmp 挂载点 root 属主 → ASSET_WRITE_FAILED(500)；改挂 /data/assets（镜像中 firebot 属主，named volume 初始化继承）→ 可写验证通过。
3. **ALLOWED_ORIGINS 回落**：api 容器重建未传 TEST_HTTP_PORT → Origin 403 → 页面 WS 全断（静默重连）。重建命令必须始终携带 TEST_HTTP_PORT=18182。
4. **ended_boot_session fail-closed 撞测试设计**：describe-1 测试 5 切换 boot 后模块级 BOOT 会话永久终结，R1 段复用 BOOT 的全部消息被拒（boot_not_established）→ R1 段使用独立 activeBoot（产品语义保持不变）。
5. 全链路 runner：python 镜像不含 integration/ → 挂载 `integration/ros1/vehicle-edge` 目录；Git Bash 路径转换 → MSYS_NO_PATHCONV=1（PowerShell 入口无此问题）。
6. **视频首帧链路（R1-VIDEO-02）**：浏览器 WHEP 从未真正解码（旧轮只断言浮窗可见）。修复链：mediamtx 宣告 127.0.0.1 附加候选 + ICE mux 端口 loopback 发布（18889 TCP / 18189 UDP，避开 firebot-dev 栈占用的 8889）；nginx /media 上游切到 mediamtx:18889；webrtcICETCPMuxAddress 与 webrtcAddress 同端口显式声明会双重绑定（已移除，默认共享）。
7. **web 镜像过期**：SceneMapCanvas 证据属性/互斥 owner 在 web 镜像构建之后才写入 → 重建 web 镜像（首次运行仍打在旧 bundle 上，9/10 中 map/video 失败即因此）。
8. 展示层（RAW）：发布不含展示层；spec 用 node zlib 生成与导航栅格逐像素一致的灰度 PNG 并 PUT display-layers/RAW（端点是 PUT 不是 POST）。

## 测试命令/退出码（新增部分）

- test_web_r2_report_persistence.py：2 passed；test_web_first_g5_tasks_reports + test_web_w6_v2_report：22 passed
- 浏览器 spec：describe-1 6/6 PASS（含 '86 %' 遥测断言）；R1 段在修 activeBoot 后待复跑
- Edge 回归复跑：local_gateway 16、ros_typed_map 4、typed_providers 10、location_provider 17 全 PASS
- git diff --check exit 0；schema 1.3 JSON OK

## 基础设施

- Compose project `firebot-r002-repair-r1`（HTTP 18182 loopback）全部 healthy；R002 RGB/Thermal 合成源 healthy（媒体源镜像加 fontconfig+ttf-dejavu 修复 drawtext 字体缺失）
- firebot-p1-pg/redis 继续服务本地 pytest；旧 firebot-test-*/fb-test-* 未动

## 安全边界（持续有效）

REAL_CONTROL=NO-GO / PRODUCTION_MUTATION=NONE / VEHICLE_MUTATION=NONE / DOWNLINK=false / FIELD_VERIFIED=NOT_RUN；OAG-01..09 HOLD；不 commit/push。

## 下一阶段入口

浏览器 spec 复跑（activeBoot 修复后）→ full_chain_runner 结果 → Phase 8：fresh DB 全量后端回归（Linux 容器优先）、Web 全量、全套 E2E、证据封装（SHA256SUMS/secret scan/zip）。

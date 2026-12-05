# COMPACTION_CHECKPOINT（R002-R11 执行包 2026-12-05）

CP-C（2026-12-05，Phase C 收尾时写入）｜上下文压缩由会话自动执行，以本文件落盘为准。

恢复入口：本文件 → `artifacts/R002-R11-20261205/phase-*/PHASE_*_RECEIPT.md` → 任务书 `.tmp/r002-pack-20261205/AGENT_TASKBOOK.md`（主工作区 web_robot 下）。

## 基线

- 工作树：`C:\Users\13576\Desktop\web_robot_r002`（worktree，勿 cd 到主工作区）
- 分支：`feature/firebot-r002-web-hardware-ready-02`
- HEAD：`fde7e2cba89b847607055bb78a7b8386d8a34288`（= origin，已推送——Phase 0–C 全部提交；交付包 `artifacts/Firebot_R002_R11_Delivery_20261205_phaseAC.zip` 268 文件 0 凭据 100% checksum）

## 完成状态

- **Phase 0 PASS**（phase0/）
- **Phase A1 PASS**：遥测单一数据源（phase-a1/）
- **Phase A2 PASS**：地图 RAW 后备+坐标投影（phase-a2/）
- **Phase A3 PASS**：R1 交付卫生（phase-a3/；rev2 交付包）
- **Phase B1 PASS**：定位点 CRUD（phase-b1/；模型层越界拒绝 POINT_OUTSIDE_NAV_MAP、NavMapGrid.contains 修正为 ROS 边界合同（右/上越界）、列表搜索 se-list-point-*、选中自动平移）
- **Phase B2 PASS**：车位语义 CRUD（phase-b2/；lib/slot-file.ts 版本化 envelope 导入导出+dry-run+幂等；proposeRenumber/applyRenumber；validate 新增 SLOT_VERTEX_OUTSIDE_NAV_MAP/SLOT_CENTER_INCONSISTENT/SLOT_OVERLAP；编辑器导出/导入/批量编号浮层面板）
- **Phase B3 PASS**：PGM/PCD 转换 POC（phase-b3/；scripts/r2_pcd_convert.py——ASCII/binary 解析、compressed 检测拒绝、NaN/高度/地面过滤、intensity 连通域候选恒 CANDIDATE、conversion-report+viz+fixture；PGM 部分复用既有严格解析零改动）
- **Phase C PASS**：ROS Noetic POC（phase-c/；integration/ros1/vehicle-edge/tests/ros_noetic_poc/ 全套 harness：Dockerfile（osrf/ros:noetic-desktop-full）+ 合成 msg 包 battery_sdk/smog_detect/igk_robot + fake_publisher + poc_runner S1–S8 + scripts/r2_ros_noetic_poc.ps1；97 项断言全 PASS + 容器内 pytest 75/0/0；test_edge_home.py 修 Path.readlink→os.readlink（Py3.8））

## 测试终值

- web vitest：59 files / 527 tests PASS；typecheck/lint/build 干净
- 后端定向：telemetry_views 7P、PCD 6P；compose 种子环境 35P
- 浏览器全量：**52 passed / 3 skipped / 0 failed**（含 B1/B2 新 spec；G6 数据敏感性经测试栈清理复跑通过——分类为环境失败）
- PCD selftest：SELFTEST PASS（53 候选）
- Phase C POC：**POC_RESULT PASS 97/97/0**；容器内 pytest **75/0/0**（28.7s）

## 环境锚点

- compose project `firebot-r002-repair-r1`（TEST_HTTP_PORT=18182 必须带）；E2E_BASE_URL=http://127.0.0.1:18182
- 改前端必须 `docker compose build web` + `up -d web --force-recreate`（**先本地 npm run build 验证**——历史上 docker 构建静默失败/缓存陈旧两次误导）
- p1 容器（pg 5433 / redis 6380 db 0）本地 pytest；登录夹具 422 用 compose tests 服务
- Phase C 重跑：`powershell -ExecutionPolicy Bypass -File scripts/r2_ros_noetic_poc.ps1`（镜像 firebot-r002-noetic-poc:local 已缓存；证据覆盖写 phase-c/）
- E2E 陷阱（全部踩过）：--grep 时第二个 describe 不设 siteId；套件末尾 token 过期需 getAccessToken；
  编辑器点位 bbox 顶角透明（点主圆点中心）；poly 工具双击完成需间隔 >400ms；number 输入框 1e999→空；
  导出 map_code 用 API 实际值；测试栈数据累积会破坏 G6 布局验收（清理 SQL 模式见 phase-b2 会话记录）
- Noetic POC 陷阱（全部踩过并写入 harness）：roscore 需 `-p 11339` 且 `ROS_HOSTNAME=127.0.0.1`
  （--network none 下容器 hostname 不可解析）；Noetic init_node 对死 master 静默无限阻塞（fail-closed 靠父层
  ready-timeout；SIGTERM 可中断并走 NODE_INIT_FAILED 分支）；rospy 发布端自动覆盖 header.seq（seq 恒单调，
  乱序守卫在状态层验证）；ROS1 节点不向重启后的 master 自动重注册（发布端随恢复重启）；fake publisher 必须
  等 master 就绪后再 spawn；Git-Bash 下 docker -e 路径会被 MSYS 转换（用 MSYS_NO_PATHCONV=1 或走 ps1）；
  powershell 5.1 读无 BOM UTF-8 脚本会乱码（.ps1 用纯 ASCII）
- 栈仍在运行；收尾时 `docker compose -p firebot-r002-repair-r1 -f compose.test.yml --profile full stop`

## 禁止与门禁（持续有效）

- 禁止：reset/clean/stash/rebase/强推/生产写入/真实车辆·传感器·控制
- REAL_CONTROL=NO-GO、FIELD_VERIFIED=NOT_RUN、PRODUCTION_MUTATION=NONE、VEHICLE_MUTATION=NONE、DOWNLINK=false、OAG-01..09=HOLD
- 例外：OWNER 已指示 Phase C 完成后提交并推送 feature 分支（2026-12-05 会话）

## 下一阶段入口

- **Phase D**：安全 LAN 跨主机模拟（任务书 §10）——两个隔离 host（Edge+ROS Fake Publisher+MQTT client / Web/API 或受控 LAN Gateway）；TLS/mTLS；只读 telemetry；Fake-only command（lease/boot_id/deadline/idempotency/seq/task lock/feedback timeout）；安全负例（重放/旧 boot/无 lease/过期/并发/证书过期）；生产 main 保持 loopback+CONTROL_DISABLED；不开放任意 ROS proxy。
- 之后：E（联合模拟全链路：ROS→Edge→MQTT→Ingress→API→Web + Fake command 闭环；run_id/boot_id/seq 可追踪；浏览器截图/ARIA/网络日志；machine-readable summary）。

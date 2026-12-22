# Firebot 智能灭火机器人平台 V1.0 全栈技术文档

> 适用范围：Firebot 云端 Web 前端、FastAPI 后端与数据服务、u-dao-cc 云端服务器部署、R002 车端 5G 直连与 ROS 桥接链路。
> 基线版本：`v1.0.0`（2026-12-22）｜生产域名：`https://firebot.youdaozd.com/`

---

## 1. 系统总体架构

平台采用「云端集中管控 + 车端边缘安全自治」分层架构。云端负责权限鉴权、任务编排、指令门禁、视频中转与审计存证；车端负责底盘实时运动控制、局部避障、限位保护与断链自动锁零。

| 层级 | 部署节点 | 核心组件 | 职责边界 |
|---|---|---|---|
| 前端展示层 | 浏览器（Chrome/Edge 1080p） | Vue 3 + TypeScript + Pinia + Vite | 管理员后台与操作员单屏工作台渲染、地图交互、WebRTC/WHEP 播放 |
| 网关与媒体层 | 云端 `u-dao-cc` | Nginx 1.30 + MediaMTX | HTTPS 443 终结、API/WS/WHEP 反代、SRT 推流接收与鉴权 |
| 后端业务层 | 云端 `u-dao-cc` | FastAPI + MQTT Ingress + Command Dispatcher + Task Worker | 认证鉴权、企业多租户、指令 Outbox 下发、遥测落库、实时推送 |
| 存储与消息层 | 云端 `u-dao-cc` | PostgreSQL 18 + Redis 8 + Mosquitto 2 | 业务持久化与按月分区、WebSocket 广播与租约锁、TLS 8883 MQTT |
| 车端边缘层 | R002 工控机（`/home/tl/ROBOT-Web/r002_cloud_uplink`） | `r002_ros_cloud_agent.py`、`video_uplink.py`、`lidar_depth_uplink.py`、`sensor_uplink.py` | 订阅云端指令桥接 ROS、采集遥测/电量/烟雾/热成像、按需视频推流 |

---

## 2. 前端系统架构（`apps/web`）

### 2.1 技术栈与构建
- **核心依赖**：Vue 3（Composition API）、TypeScript 5、Pinia、Vue Router 4、TDesign Icons、Vite 7。
- **验证命令**：`npx vitest run`（单元测试）、`npx vue-tsc -b`（类型检查）、`npm run build`（生产构建）。

### 2.2 双视图角色路由
系统根据登录账号的 `page.*` 权限自动分流界面：
- **客户现场操作员（仅含 `page.monitor`）**：隐藏侧边栏，进入单屏工业工作台 `src/components/monitor/OperatorWorkstation.vue`。
- **管理员 / 企业管理员**：显示完整导航栏，支持在顶栏一键切换「管理员视图 / 操作员视图」预览。

| 路由 | 页面组件 | 核心功能 | 权限键 |
|---|---|---|---|
| `/monitor` | `MonitorView.vue` / `OperatorWorkstation.vue` | 综合监控台 / 操作员单屏工作台 | `page.monitor` |
| `/tasks` | `TasksView.vue` | 任务调度与执行追溯、路线快捷派发 | `page.tasks` |
| `/patrol` | `PatrolView.vue` / `VehiclePatrolRoutesPanel.vue` | 实车巡检路径管理、操作员授权与定时计划 | `page.patrol` |
| `/parking` | `ParkingView.vue` | 园区地图与点位总览（52 车位、停靠点、返航线、原点） | `page.parking` |
| `/maps/editor` | `SceneEditorView.vue` + `PatrolRouteStudio.vue` | 巡逻路线可视化编辑器（直通车端）+ 高级底图版本管理 | `page.scene_editor` |
| `/history` | `HistoryView.vue` | 回传数据梳理、作业会话切片、多维时序曲线 | `page.history` |
| `/alarms` | `AlarmsView.vue` | 火警与异常告警中心（确认/核实/闭环） | `page.alarms` |
| `/audit` | `AuditView.vue` | 全量按钮点击日志、高危二次确认审计与 gzip 压缩归档 | `page.audit` |
| `/enterprises` | `EnterprisesView.vue` | 企业多租户、企业邮箱域名、车辆分配与企业管理员创建 | `page.enterprises` |
| `/users` | `UsersView.vue` | 账号管理（密码 ≥ 8 位）、页面/操作/车辆权限矩阵 | `page.users` |

### 2.3 地图配准与可视化路线编辑
- **坐标系基准**：与车端 `outdoor_2d.yaml` 1:1 严格配准（`3228 × 2912 px`，`0.05 m/px`，`origin = [-46.440819, -43.806923, 0.0]`），美化底图 `site_visual_2d.webp` 与 52 车位矢量层（`src/lib/site-visual-slots.ts`）分离渲染。
- **车位与车道安全停靠点**：`src/lib/r002-vehicle-points.ts` 内置 `parking.xml` 52 个车道前方停靠位姿、`origin.xml` 待命原点、`homing.xml` 6 级返航节点及主干道路口锚点。
- **可视化路线编辑（`PatrolRouteStudio.vue`）**：
  - 支持点击车位自动落点在车道安全停靠位、通道自由打点拖拽微调、远程视频遥控实车采点。
  - 航向角按车端 `patrol_resume.py -> build_goals()` 规则自动计算切线方向（途经点不停车旋转，仅终点精确对准停车朝向）。
  - 提供「智能补齐拐角」与「精简直线密集点」两项一键辅助。

---

## 3. 后端与数据服务架构（`apps/api` & `services/`）

### 3.1 核心微服务与职责
- **`apps/api`（FastAPI）**：对外提供 `/api/v1/*` REST API 与 `/api/v1/ws/monitor` WebSocket 实时推送，负责 JWT 认证、企业多租户数据隔离、任务与路线管理、命令入库（Transactional Outbox）。
- **`services/mqtt-ingress`**：订阅车端上报的 `telemetry`、`sensor`、`status`、`ack`、`event`、`alarm` 主题，写入 PostgreSQL 并同步至 Redis Stream 供 WebSocket 毫秒级推送。
- **`services/command-dispatcher`**：消费命令 Outbox，执行最终安全门禁 `services/dispatch_gate.py`（检查云端总开关、车辆在线、boot_id 防回滚、下行冻结状态），通过 Mosquitto 发布指令至车端。

### 3.2 关键业务接口一览

| 模块 | 典型接口 | 说明 |
|---|---|---|
| 认证与多租户 | `POST /api/v1/auth/login`、`GET/POST /api/v1/enterprises` | 支持用户名或企业邮箱登录；企业管理员仅可见并分配本企业车辆 |
| 实时监控与开关 | `GET /api/v1/monitor/snapshot`、`POST /api/v1/system/cloud-link` | 拉取全量快照；全站一键关断/重连云端接收与下行门禁 |
| 车辆控制与急停 | `POST /api/v1/robots/{id}/commands/action`、`/emergency-stop`、`/reset-estop`、`/stop-operation` | 统一 Canonical Action 下发与回执轮询（`GET /api/v1/commands/{cid}`） |
| 巡检路线与权限 | `GET/POST/PUT /api/v1/patrol-routes`、`POST /patrol-routes/{id}/grants`、`POST /patrol-routes/{id}/dispatch` | 路线 CRUD、操作员权限授权、派发时自动同步航点至车端 |
| 按需视频流控 | `POST /api/v1/media/streams/{stream_id}/demand` | 控制车端前/后雷达深度图（`view: front|rear`）与红外热成像按需启停（TTL 300 s） |
| 审计与压缩归档 | `POST /api/v1/history/ui-events`、`GET /api/v1/history/audit-archives` | 记录前端按钮点击与危险操作二次确认；支持 gzip 压缩留存与 SHA256 校验 |

### 3.3 数据库与缓存设计
- **PostgreSQL 18**：通过 Alembic 管理结构迁移（当前最新迁移至 `20261218_0018_enterprise_multi_tenant`），高频遥测与传感器表按月分区；`seq` 列采用 `BIGINT` 支持毫秒级单调序号。
- **Redis 8**：承载 `firebot:events` 实时事件流、手动遥控独占租约锁（Lease TTL）、云端链路总开关缓存与按需视频心跳保活。

---

## 4. 云端服务器架构与运维（`u-dao-cc`）

### 4.1 服务器与端口规划
- **云主机**：`124.223.220.182`（`u-dao-cc`，Ubuntu Linux，国内直连无需代理）。
- **部署目录**：`/srv/u-dao/projects/firebot/releases/<40位SHA>`，通过 `/srv/u-dao/projects/firebot/current` 软链指向当前运行版本，发布后自动清理旧版本目录释放磁盘空间。

| 端口 | 协议 | 服务 | 用途 |
|---|---|---|---|
| `443` | HTTPS / WSS | Nginx | 前端页面、`/api/v1/*`、WebSocket 与 `/media/whep/*` 反向代理 |
| `8883` | MQTTS (TLS 1.3) | Mosquitto | 车端 R002 国内直连安全通信（国内实测 RTT ~20–55 ms） |
| `8890` | UDP (SRT) | MediaMTX | 接收车端 H.264 视频推流（RGB / 雷达深度 / 红外） |
| `8189` | UDP / TCP | MediaMTX WebRTC | 浏览器低延迟 WHEP 视频拉流媒体传输 |

### 4.2 容器编排与证书自动化
- **Compose 组合**：`docker-compose.server.yml` + `deploy/u-dao/compose.u-dao.yml` + `deploy/u-dao/compose.u-dao-public.yml`。
- **环境变量**：固定显式加载 `/srv/u-dao/projects/firebot/runtime/env/.env.server` 与 `public-activation.env`。
- **Nginx 刷新规则**：重建 `api` 或 `web` 容器后必须执行 `sudo docker exec u-dao-firebot-nginx-1 nginx -s reload` 刷新容器上游 IP 缓存。
- **TLS 证书**：使用国内可直连的自动化证书签发脚本与自动续期机制，确保所有设备浏览器直接访问 `https://firebot.youdaozd.com/` 无证书告警。

---

## 5. 车端连接与安全互锁架构（R002）

> 严格隔离原则：云端对接代码全部部署在车端 `/home/tl/ROBOT-Web/r002_cloud_uplink/`，**不修改车端同事工作空间 `/home/tl/firerobot_ws` 的任何源码**。

### 5.1 5G 出口锁定与网络稳定性
- **路由策略**：通过 `NetworkManager` 锁定 5G 网卡（`wwan0` / 5G USB 网卡）为唯一最高优先级默认公网出口，设置 `MTU = 1380` 防止 5G 分片丢包。
- **调试 Wi-Fi 隔离**：仅保留调试用 `TCL-286143`，强制配置 `ipv4.never-default=yes`、`ipv4.ignore-auto-dns=yes`、`route-metric=900`，彻底消除边缘 Wi-Fi 抢占默认路由导致的视频断流。
- **开机自启与保活**：由 `ensure_uplink.sh` 与守护进程维持 MQTT 与视频代理常驻。

### 5.2 MQTT 通信与 ROS1 节点桥接
- **连接方式**：车端直连 `124.223.220.182:8883`（TLS 双向/服务端证书校验），摆脱海外中继。
- **主题规范（Schema 1.3）**：
  - 上行：`firebot/v1/firebot-vehicle-02/{telemetry,sensor,status,ack,event,alarm}`
  - 下行：`firebot/v1/firebot-vehicle-02/cmd`、`firebot/v1/firebot-vehicle-02/media/demand`

| 云端功能按钮 | Canonical Action | 车端 ROS / 文件对接路径 | 说明 |
|---|---|---|---|
| 启动车辆 / 关闭车辆 | `start_vehicle` / `shutdown_vehicle` | `/web_control/system` | 拉起/全量停止底盘与导航进程，带语音播报与启动防闪锁 |
| 开始/恢复巡逻 | `patrol_start` / `patrol_resume` | `navigation/config/waypoints{N}.xml` + `patrol_route.json` + `/web_control/task` | 自动写入云端最新航点并调用 `patrol_resume.py` |
| 前往车位 / 目标返回 | `navigate_slot` / `spot_return` | `navigation/config/parking.xml` + `/web_control/task` | 精准停靠 01~52 车位前方；返回时执行左移脱离回原点 |
| 一键返航 | `return_home` | `navigation/config/homing.xml` + `/web_control/task` | 沿 6 节点返航线返回 `origin.xml` 待命原点 |
| 停止任务 / 紧急停止 | `stop_motion` / `emergency_stop` / `reset_estop` | `/cmd_vel` 零速锁死 + 任务取消 | 立即取消任务并连续下发零速，消除残存速度 |
| 底盘模式切换 | `chassis_mode`（`3=ROS自动` / `0=手动`） | Modbus 寄存器 `0x0190` | 切换前后触发 `_cancel_all_motion_and_zero()` 零速互锁 |
| 全向手动遥控 | `manual_control` | `/teleop/cmd_vel`（高优先级覆盖导航） | 150 ms 心跳，650 ms watchdog 超时自动锁零 |
| 语音播报 / 停止 | `voice_speak` / `voice_stop` | `/voice/speak` | 车端离线 TTS 喇叭实时播报与静音 |
| 防火布与单机构 | `fire_shield_*` / `mechanism_regs` | Modbus 寄存器 `0x0196~0x019B` + 限位 `4x404` | 放绳 7.5 s / 左右门 6 s 定时控制，其余限位自动推进 |

### 5.3 视频与传感器采集防误报机制
- **RGB 主相机（`video_uplink.py`）**：默认开启 SRT 推流，断线自动重连；同时提供 6 帧采样去前 3 帧预热 + 中值滤波与高温像素面积统计（`hot_px`）。
- **前/后双路激光雷达深度图（`lidar_depth_uplink.py`）**：只读订阅 `/points_raw` + `/rslidar/scan`（前向 6.0 m 走廊）与 `/points_raw_rear` + `/rslidar_rear/scan`（后向 5.7 m 走廊），`queue_size=1` 丢旧保新绝不反压导航；严格按需启停，300 s 无观看自动休眠。
- **火警防抖（`sensor_uplink.py`）**：要求连续 3 个采样周期（约 6 s）同时满足 `max_temp >= 100 °C` 且 `hot_px >= 8` 才触发高温火警，杜绝冷启动/快门校准单帧跳变误报。

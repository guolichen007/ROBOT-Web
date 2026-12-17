# Firebot R002 云车对接架构、技术与接口文档

> 适用车辆：`firebot-vehicle-02`（R002）  
> 云端站点：`https://firebot.youdaozd.com`（主机 `u-dao-cc` / `124.223.220.182`）  
> 隔离原则：车端原有工作空间 `/home/tl/firerobot_ws` **严格只读零修改**；全部云车桥接代码位于 `/home/tl/ROBOT-Web/r002_cloud_uplink/`，局域网新版 UI 副本位于 `/home/tl/test_ws/src/web_nav/`。

---

## 1. 总体连接架构与核心技术

```text
[浏览器 (HTTPS/WSS/WebRTC)]
   │  HTTPS :443 / WSS /api/v1/ws / WebRTC WHEP
   ▼
[云端 u-dao-cc (124.223.220.182 / Tailscale 100.91.43.64)]
   ├── Nginx Ingress (TLS, Permissions-Policy: microphone=(self))
   ├── FastAPI API (鉴权 / RBAC / 审计 / 下行门禁 / 云端总开关)
   ├── PostgreSQL (任务/命令/火警/场景/审计) + Redis (实时投影/手动租约/事件流/总开关)
   ├── command-dispatcher (Outbox + 手动高速通道 -> MQTT 发布)
   ├── mqtt-ingress (MQTT 订阅 -> Schema 1.3 校验 -> DB/Redis/WS 广播)
   ├── Mosquitto (:18883 内部 / :8883 TLSv1.3 / Tailscale serve :8883)
   └── MediaMTX (SRT UDP :8890 入流 -> WebRTC WHEP 出流 + 逐会话鉴权/踢流)
   ▲                                          ▲
   │ MQTT TLSv1.3 over Tailscale (WireGuard)  │ SRT Live UDP (libsrt 1.4.2, 1316B MPEG-TS)
   │ 100.92.5.113 -> 100.91.43.64:8883        │ 5G wwan0 -> 124.223.220.182:8890
   ▼                                          ▼
[车端 R002 (tl-RaptorLake / 电信 5G wwan0 MTU=1380 / Tailscale 100.92.5.113)]
   ├── r002_ros_cloud_agent.py  ──(WS 127.0.0.1:9090)──▶ rosbridge_websocket ──▶ ROS Noetic
   ├── sensor_uplink.py         ──(串口只读 + mmcli)────▶ /dev/battery, /dev/smog, wwan0 5G
   └── video_uplink.py          ──(V4L2/OpenCV + libsrt)▶ /dev/video4(RGB), /dev/video0(深度), /dev/video6(红外)
```

### 关键网络与传输技术说明

| 通道 | 协议与端口 | 路由方式 | 关键技术与踩坑定型 |
|---|---|---|---|
| **控制与遥测信令** | MQTT v3.1.1/v5 over TLSv1.3 (`:8883`) + Firebot CA 校验 (`CERT_REQUIRED`) | 车端 → Tailscale `100.91.43.64:8883` → 云端 `tailscale serve` → `127.0.0.1:18883` (Mosquitto) | 中国电信 5G SIM 出口对直连 `124.223.220.182` 的 TCP 会注入伪造 RST（UDP 正常）；走 Tailscale WireGuard UDP 隧道彻底规避 TCP RST；`wwan0` 固定 `MTU=1380` 防止 GTP 隧道 PMTUD 黑洞。 |
| **三路视频上行** | SRT Live UDP (`:8890`, `SRTO_STREAMID=46`, MPEG-TS 1316B 分包) | 车端直连 `124.223.220.182:8890`（UDP 不受 RST 影响） | `video_uplink.py` 通过 `ctypes` 直调 `/opt/firebot-media/srt/1.4.2/lib/libsrt.so.1.4.2`，三路码率合计 ~1.8 Mbps；前端默认仅拉 RGB，深度与红外按需点击开启省 5G 流量。 |
| **浏览器拉流** | WebRTC WHEP (`https://firebot.youdaozd.com/mediamtx/...`) | 浏览器 ↔ Nginx ↔ MediaMTX | 绑定用户权限与逐会话撤权（`id` 字段踢流）。 |
| **浏览器静态与地图渲染** | HTTPS (`:443`) + CSP `img-src 'self' data: blob:;` | 浏览器 ↔ Nginx ↔ `u-dao-firebot-web-1` | 导航 PGM 栅格在前端解码为 PNG `blob:` URL 渲染于 SVG `<image>`，Nginx `Content-Security-Policy` 必须包含 `img-src 'self' data: blob:;`，否则浏览器拦截并报 `RASTER_LOAD_FAILED`。 |
| **浏览器实时推送** | WebSocket (`wss://firebot.youdaozd.com/api/v1/ws`) | 浏览器 ↔ Nginx ↔ FastAPI | 消费 Redis Stream `events`，经 `WsScope` 逐事件校验功能权限与数据范围。 |
| **语音对讲 (方案 A)** | HTTPS `getUserMedia` + `AudioContext` 音量条 + `SpeechRecognition` 转文字 → `voice_speak` → ROS `/voice/speak` | 浏览器 → FastAPI → MQTT → 车端串口 `/dev/voice` (9600bps GBK TTS 喇叭) | 车端物理功放为串口文字 TTS 喇叭（非音频流接口）；云端 Nginx 必须配置 `Permissions-Policy: microphone=(self)` 放行浏览器麦克风。 |
| **数据防乱序合同** | Schema 1.3 JSON Schema (`packages/protocol-schemas/firebot-message-1.3.schema.json`) | 双向 MQTT | `r002_ros_cloud_agent.py` 与 `sensor_uplink.py` 统一使用毫秒级单调纪元 `seq`（`int(time.time()*1000)`），避免多进程共享同一 `boot_id` 触发 `mqtt-ingress` 乱序丢包；`robot_status` 在入库前浅合并保留各子字段。 |

---

## 2. 核心文件清单

### 2.1 云端代码仓库（`ROBOT-Web`，分支 `feature/r002-map-site-visual-poc02`）

| 路径 | 职责 |
|---|---|
| `packages/protocol-schemas/firebot-message-1.3.schema.json` | Schema 1.3 MQTT 协议定义（`location`/`status`/`sensor`/`alarm`/`command`/`command_ack`/`capabilities`/`heartbeat`） |
| `apps/api/app/core/cloud_link.py` | **云端全局接收与控制总开关**（Redis 键 `platform:cloud_link:state`，关闭时撤销全部 `manual:lease:*`） |
| `apps/api/app/modules/system/router.py` | `GET/POST /api/v1/system/cloud-link`、`/api/v1/monitor/snapshot`、`/api/v1/system/status` |
| `apps/api/app/modules/commands/router.py` | 控制指令入口：`/commands/action`、`/commands/manual`（Lua 原子租约+序号）、`/commands/stop-motion`、`/commands/emergency-stop`、`/commands/reset-estop` |
| `apps/api/app/modules/commands/service.py` | 指令下发鉴权校验（`assert_robot_can_execute` 检查在线态、能力集、冻结门禁、云端总开关）与 Outbox 入队 |
| `apps/api/app/modules/commands/operation_readiness.py` | 服务端权威就绪态计算（`DOWNLINK_FROZEN`、`CLOUD_LINK_DISABLED`、能力集与通道新鲜度） |
| `apps/api/app/core/websocket.py` | WS 事件权限注册表（`EVENT_REQUIRED_PERMISSION`）与 `WsScope` 过滤 |
| `services/mqtt-ingress/main.py` | MQTT 上行消费：`is_cloud_link_enabled()` 拦截、`robot_status` 浅合并、火警入库、Redis/WS 广播 |
| `services/dispatch_gate.py` | 下行发布最终闸门（`FG_CLOUD_LINK_DISABLED`、`DOWNLINK_FROZEN`、白名单校验） |
| `apps/web/src/App.vue` | 全局顶栏、角色导航、单屏操作员切换、管理员顶部「关闭/打开云端全部连接」总开关与停机横幅 |
| `apps/web/src/views/MonitorView.vue` | 管理员综合监控页（顶部管理快捷条 + 云端总开关 + 2D 地图 + 双视频 + 实车告警横幅）及操作员工作台宿主与全部指令转发 |
| `apps/web/src/components/monitor/OperatorWorkstation.vue` | 客户场地单屏工业操作台（美化 2D 地图、1+2 按需视频墙、全向 7 键手动、5 组执行器+8 路限位、语音转文字、实时障碍距离与告警横幅） |
| `apps/web/src/components/monitor/SituationBanner.vue` | 管理员首页顶部态势与实时车端告警条（火警 / 烟雾高温 / 遇障接管 / 遇障停车 / 障碍预警 / 舵轮故障） |
| `apps/web/src/components/monitor/VideoSurveillancePanel.vue` | 管理员双路视频面板（支持 `cloudPaused` 维护态停流） |
| `apps/web/src/stores/monitor.ts` | Pinia 实时状态库（快照加载、WS 增量合并、`cloudLink` 状态同步） |
| `infra/nginx/nginx.server.conf` & `deploy/u-dao/ingress/conf.d/*.template` | Nginx 反向代理与 `Permissions-Policy: microphone=(self)` 配置模板 |

### 2.2 云端生产服务器运行目录（`u-dao-cc`）

| 路径 | 职责 |
|---|---|
| `/srv/u-dao/projects/firebot/releases/<SHA>` | 当前线上发布工作树（每次发布自动清理旧版本） |
| `/srv/u-dao/projects/firebot/runtime/env/.env.server` | 服务端环境变量（`DOWNLINK_FROZEN`、`CANONICAL_DOWNLINK_ALLOWLIST`、数据库/Redis/MQTT 凭据） |
| `/srv/u-dao/projects/firebot/runtime/toggle-r002-control-test.sh` | R002 控制测试门禁切换脚本（已包含 `compose.u-dao-public.yml` 保护 `0.0.0.0:8883`） |
| `/srv/u-dao/platform/ingress/conf.d/firebot*.conf` | 线上公网 Nginx 配置 |

### 2.3 车端 R002 新增文件（`/home/tl/ROBOT-Web/r002_cloud_uplink/`）

| 文件 | 职责 |
|---|---|
| `r002_ros_cloud_agent.py` | 双向 ROS↔MQTT 桥接代理：声明 19 项 `supported_commands`，执行下行命令与 500ms 手动看门狗，订阅位姿/热成像/障碍距离/停车状态/接管报警/Modbus 读回并即时推送上云 |
| `sensor_uplink.py` | 只读硬件直采：`/dev/battery`（JBD BMS）、`/dev/smog`（Modbus RTU 烟雾，超阈值 400 触发 `alarm`）、`mmcli -m 0`（5G 信号百分比与制式） |
| `video_uplink.py` | 只读三路视频 SRT 推流：`roof_rgb` (`/dev/video4`)、`depth_lidar` (`/dev/video0` Z16 伪彩+测距 HUD)、`roof_thermal` (`/dev/video6`) |
| `start_ros_gateway.sh` | 拉起本地 `rosbridge_websocket` (`:9090`)、`web_control_server.py` (`/web_control/task`) 与独立 `voice_sdk/voice_node.py` (`/voice/speak`) |
| `start_uplink.sh` / `stop_uplink.sh` / `ensure_uplink.sh` | 一键启停与保活守护三进程（`sensor_uplink`、`video_uplink`、`r002_ros_cloud_agent`） |
| `fix_5g_mtu.sh` | 设置 5G 网卡 `wwan0` MTU=1380 |
| `.env.uplink` | 车端连接参数（`FIREBOT_MQTT_HOST=100.91.43.64`, `FIREBOT_MQTT_PORT=8883`, 凭据路径，权限 `600`） |

---

## 3. 控制按钮全链路接口与车端对应文件路径映射表

> 公共前提：所有下行控制请求均带 `Idempotency-Key`（手动高频脉冲除外），经 FastAPI 鉴权与 `assert_robot_can_execute` 校验后，写入 `Outbox` 或 Redis 频道，由 `command-dispatcher` 经 `dispatch_gate` 发布至 MQTT 主题 `robot/firebot-vehicle-02/command`（Schema 1.3）；车端统一由 `/home/tl/ROBOT-Web/r002_cloud_uplink/r002_ros_cloud_agent.py` 经本地 `rosbridge` (`ws://127.0.0.1:9090`) 转发至实车既有 ROS 节点，回执发往 `robot/firebot-vehicle-02/command_ack`。

### 3.1 按钮 → 云端 API → MQTT → 车端实际执行文件对照表

| 界面功能块 / 按钮 | 权限 | 云端 HTTP API | MQTT `cmd` & `params` | 车端 ROS 话题 / 服务 | 车端实际控制文件（绝对路径） |
|---|---|---|---|---|---|
| **智能车状态 · 启动车辆** | `robot.control.task` | `POST /api/v1/robots/{id}/commands/action` | `start_vehicle`, `{}` | `/web_control/task`：`start_bringup` → 2s → `start_teb` | 入口：`/home/tl/firerobot_ws/src/web_control/scripts/web_control_server.py` (`START_TASKS`)<br>底盘与雷达：`/home/tl/firerobot_ws/src/smartcar_description/launch/bringup_dual_lidar.launch`（含 `igk_robot/launch/igk_robot.launch`、`simple_cmd_mux.py`、`voice_node.py`、`battery.launch`）<br>3D 定位与导航：`/home/tl/firerobot_ws/src/lio_3d/launch/lio_navigation_hybrid.launch`（含 `path_obstacle_stop.py`、`adaptive_waypoint.py`、`return_home.py`、`obstacle_timeout_guard.py`） |
| **智能车状态 · 关闭车辆** | `robot.control.stop` | `POST /api/v1/robots/{id}/commands/action` | `shutdown_vehicle`, `{}` | `/web_control/task`：`clear_all` | `/home/tl/firerobot_ws/src/web_control/scripts/web_control_server.py` (`_clear_all`，统一终止导航/底盘/传感子进程) |
| **固定路线巡检 · 开始巡逻** | `patrol.create` | `POST /api/v1/robots/{id}/commands/action` | `patrol_start`, `{}` | `/web_control/task`：`start_nav` | `/home/tl/firerobot_ws/src/web_control/scripts/web_control_server.py` → 拉起 `/home/tl/firerobot_ws/src/navigation/script/patrol_resume.py _resume:=false` |
| **固定路线巡检 · 恢复巡逻** | `patrol.create` | `POST /api/v1/robots/{id}/commands/action` | `patrol_resume`, `{}` | `/web_control/task`：`resume_nav` | `/home/tl/firerobot_ws/src/web_control/scripts/web_control_server.py` → 拉起 `/home/tl/firerobot_ws/src/navigation/script/patrol_resume.py _resume:=true`（读取 `/patrol/next_index` 断点续跑） |
| **固定路线巡检 · 停止巡逻 / 停止目标** | `robot.control.stop` | `POST /api/v1/robots/{id}/commands/stop-motion` | `stop_motion`, `{}` | `/teleop/cmd_vel=0` + `/move_base/cancel` + `/web_control/task(stop_nav)` | `/home/tl/firerobot_ws/src/web_control/scripts/web_control_server.py` (`_stop_nav`，先杀巡逻/返航脚本，再取消 `move_base` 并 50Hz 压零)<br>速度仲裁：`/home/tl/firerobot_ws/src/navigation/script/simple_cmd_mux.py` |
| **固定路线巡检 · 一键返航** | `patrol.create` | `POST /api/v1/robots/{id}/commands/action` | `return_home`, `{}` | `/web_control/task`：`start_homing` | `/home/tl/firerobot_ws/src/web_control/scripts/web_control_server.py` → 拉起 `/home/tl/firerobot_ws/src/navigation/script/homing.py _resume:=false`（并协同 `/home/tl/firerobot_ws/src/navigation/script/return_home.py`） |
| **车位航点 · 前往 N 号车位** | `robot.control.task` | `POST /api/v1/robots/{id}/commands/action` | `navigate_slot`, `{"slot_code":"03"}` | 发布 `/adaptive_waypoint/goal` (`PoseStamped`) | 坐标库：`/home/tl/firerobot_ws/src/navigation/config/parking.xml`<br>分段导航执行：`/home/tl/firerobot_ws/src/navigation/script/adaptive_waypoint.py`<br>遇障保护：`/home/tl/firerobot_ws/src/navigation/script/path_obstacle_stop.py` |
| **安全底栏 · 紧急停止 (E-STOP)** | `robot.control.estop` | `POST /api/v1/robots/{id}/commands/emergency-stop` | `emergency_stop`, `{}` | `/e_stop=True` + `/teleop/cmd_vel=0` + `/move_base/cancel` + `stop_nav` | 速度锁零仲裁：`/home/tl/firerobot_ws/src/navigation/script/simple_cmd_mux.py`<br>任务终止：`/home/tl/firerobot_ws/src/web_control/scripts/web_control_server.py` |
| **安全底栏 · 解除急停** | `robot.control.estop` | `POST /api/v1/robots/{id}/commands/reset-estop` | `reset_estop`, `{}` | `/e_stop=False` | `/home/tl/firerobot_ws/src/navigation/script/simple_cmd_mux.py`（解除软件急停锁零） |
| **手动遥控 · 全向 7 键（前进/后退/左移/右移/左旋/右旋/停）** | `robot.control.manual` | 先申请 `POST /api/v1/robots/{id}/manual-lease`，再 150ms 脉冲 `POST /api/v1/robots/{id}/commands/manual` | `manual_control`, `{"linear_x","linear_y","angular_z"}`（`ttl_ms=500`） | `/teleop/cmd_vel` (`Twist`) → `/cmd_vel` | 速度仲裁：`/home/tl/firerobot_ws/src/navigation/script/simple_cmd_mux.py`<br>底盘 485 下发：`/home/tl/firerobot_ws/src/igk_robot/scripts/turtle_485_correct_address_node.py` (`/dev/agv`)<br>500ms 零速看门狗：`/home/tl/ROBOT-Web/r002_cloud_uplink/r002_ros_cloud_agent.py` |
| **底盘运行模式 · ROS自动 (3) / 手动 (0)** | `robot.control.manual` | `POST /api/v1/robots/{id}/commands/action` | `chassis_mode`, `{"mode":3\|0}` | `/modbus_reg_cmd`：`[6, 0x0190, 3\|0]` | 写入与 1Hz 读回：`/home/tl/firerobot_ws/src/igk_robot/scripts/turtle_485_correct_address_node.py`（寄存器 `0x0190 = 4x400`，发布 `/robot_status`） |
| **防火布快捷控制 · 展开 / 收起 / 停止** | `robot.control.device` | `POST /api/v1/robots/{id}/commands/action` | `fire_shield_open` / `fire_shield_close` / `fire_shield_stop` | `/modbus_reg_cmd`：`0x019C=1` / `0x019A=2` / 全机构写 `2` | 485 寄存器执行：`/home/tl/firerobot_ws/src/igk_robot/scripts/turtle_485_correct_address_node.py`<br>寄存器定义对照：`/home/tl/firerobot_ws/src/igk_robot/scripts/register_table.md` |
| **机构详情 · 5 组执行器单步控制**（升降 `0x019B/C`、钢丝绳 `0x0198/9`、左右门 `0x019D/E`、伸缩架 `0x0196/7`、水阀 `0x019A`） | `robot.control.device` | `POST /api/v1/robots/{id}/commands/action` | `mechanism_regs`, `{"regs":[[addr,val],...]}` | `/modbus_reg_cmd`：`[6, addr, val]` | 驱动执行：`/home/tl/firerobot_ws/src/igk_robot/scripts/turtle_485_correct_address_node.py`<br>同源单步脚本参考：`/home/tl/firerobot_ws/src/igk_robot/scripts/switch_406.py` ~ `switch_414.py` |
| **语音转文字播报 · 播报 / 快捷短语 / 停止** | `robot.control.task` | `POST /api/v1/robots/{id}/commands/action` | `voice_speak` (`text, loop`) / `voice_stop` | `/voice/speak` (`voice_sdk/Speak`) / `/voice/stop` (`voice_sdk/Stop`) | 语音节点：`/home/tl/firerobot_ws/src/voice_sdk/scripts/voice_node.py`（写入串口 `/dev/voice` 9600bps GBK TTS 功放） |
| **云端总开关 · 关闭 / 打开云端全部连接** | `settings.manage` | `POST /api/v1/system/cloud-link` | 服务端 Redis 开关（不发车端指令） | 无车端 ROS 调用 | 云端实现：`apps/api/app/core/cloud_link.py`、`apps/api/app/modules/system/router.py`、`services/mqtt-ingress/main.py`、`services/dispatch_gate.py` |

---

## 4. 遥测上行与告警弹窗链路（含障碍物距离三级告警）

### 4.1 上行数据流

| 数据类型 | 车端来源 | MQTT 主题与关键字段 | 云端存储与 WS 推送 |
|---|---|---|---|
| **位姿定位** | ROS `/tracked_pose` (`PoseStamped`) | `robot/firebot-vehicle-02/location` (`x, y, theta, map_checksum, provider=cartographer_tracked_pose`) | Redis `latest` + `TelemetrySample` → WS `vehicle.location` |
| **电池 BMS & 5G 信号** | `/dev/battery` + `mmcli -m 0` (`sensor_uplink.py`) | `robot/firebot-vehicle-02/sensor` (`battery_info, cellular, robot_status.{battery_voltage, charge_state, signal_percent, cellular_rat}`) + `status` (`battery`) | Redis `latest`（`robot_status` 浅合并）+ `SensorSample` → WS `vehicle.sensor` |
| **烟雾监测** | `/dev/smog` (`sensor_uplink.py`, 阈值 `raw >= 400`) | `robot/firebot-vehicle-02/sensor` (`smoke, smog_status.{raw_value, percentage, alarm}`)；`alarm=true` 时同步发 `robot/firebot-vehicle-02/alarm` (`fire_type=smoke`) | Redis `latest` + PostgreSQL `FireEvent` → WS `vehicle.sensor` & `alarm.created` |
| **热成像最高温** | ROS `/thermal/max_temp` (`Float32`) | `robot/firebot-vehicle-02/sensor` (`top_ir_max, thermal.max_temp, robot_status.thermal_max_temp`)；`>=90°C` 同步发 `robot/firebot-vehicle-02/alarm` (`fire_type=flame`) | Redis `latest` + PostgreSQL `FireEvent` → WS `vehicle.sensor` & `alarm.created` |
| **障碍物距离与停车** | ROS `/path_obstacle_distance` (`Float32`), `/path_stop_state` (`Bool`), `/nav_paused` (`Bool`), `/obstacle_takeover` (`Bool`), `/navigation/obstacle_status` (`String`) | `robot/firebot-vehicle-02/sensor` (`robot_status.{path_obstacle_distance, path_stop_state, nav_paused, obstacle_takeover}`)，状态跳变或距离变化 `>=0.15m` 时 **即时推送**（无需等待 2s 心跳） | Redis `latest`（浅合并；障碍消失显式 `null` 清除）→ WS `vehicle.sensor` |
| **底盘模式 & 遥控器强制接管** | ROS `/robot_status` (`igk_robot/RobotStatus`，由 `turtle_485_correct_address_node.py` 每 1Hz 读 `0x0190`) | `robot/firebot-vehicle-02/sensor` (`robot_status.{chassis_mode, chassis_mode_str, chassis_mode_rc_override}`)，状态跳变即时推送 | Redis `latest` → WS `vehicle.sensor`；前端实时显示「ROS自动 / 手动模式 / 手动 (遥控接管)」，遥控接管时同步弹出顶栏警告 |
| **舵轮故障 & 限位 IO** | ROS `/modbus_reg_result` (`0x0144~0x014B` 舵轮故障, `0x0194` 8 路限位, `0x0190` 底盘模式) | `robot/firebot-vehicle-02/sensor` (`robot_status.{wheel_faults, io_inputs_4x404, chassis_mode}`)，故障变化即时推送 | Redis `latest` → WS `vehicle.sensor` |

### 4.2 障碍物距离告警与双端弹窗规则（`OperatorWorkstation.vue` + `SituationBanner.vue` + `test_ws/cockpit_v6.js`）

车端 `lio_navigation_hybrid.launch` 中 `path_obstacle_stop.py` 走廊监测参数：`lookahead = 6.0 m`，`corridor_half_width = 0.75 m`，`min_points = 4`；`obstacle_timeout_guard.py` 超时阈值 `timeout_s = 60 s`（正常导航超时自动返航，返航途中超时触发 `/obstacle_takeover = true`）。

前端按以下优先级实时弹出顶部非遮挡警告横幅，并在地图标题栏常驻显示实时距离胶囊（障碍消失自动复位收起态，下次遇障必重新弹出）：

| 优先级 | 触发条件 | 级别与视觉 | 显示文案 |
|---|---|---|---|
| 1 | 存在活动 `FireEvent` 或 `smog_status.alarm === true` 或 `thermal_max_temp >= 65°C` | 红脉冲 (`critical`) / 红 (`danger`) | `⚠ 现场火警` / `⚠ 烟雾火警` / `⚠ 高温预警 (XX.X °C)` |
| 2 | `obstacle_takeover === true`（返航途中阻塞超 60s） | 红脉冲 (`critical`) | `⚠ 遇障接管` · 障碍物超时未消散，请人工接管（最近障碍距离 `X.XX m`） |
| 3 | `path_stop_state === true` 或 `path_obstacle_distance <= 2.0 m` | 危险红 (`danger`) | `⚠ 遇障停车` · 前方 `X.XX m` 检测到障碍物，车辆已自动制动停车 |
| 4 | `path_obstacle_distance` 为有限值（`2.0 m < d <= 6.75 m`） | 预警琥珀 (`warning`) | `⚠ 障碍预警` · 前方路径检测到障碍物 · 距离 `X.XX m` |
| 5 | `wheel_faults` 任一通道非 0 | 危险红 (`danger`) | `⚠ 舵轮故障` · 检测到 N 路舵轮故障码（`4x324~4x331`） |

---

## 5. 视频流与媒体标识

| 前端槽位 | `camera_type` | MediaMTX 流路径 | 车端设备 | 分辨率/帧率 | 默认策略 |
|---|---|---|---|---|---|
| 监控相机 (RGB) | `roof_rgb` | `firebot-vehicle-02-roof_rgb` | `/dev/video4` | `640×360 @ 15fps` (~825 kbps) | 默认开启 |
| 雷达深度图 | `depth_lidar` | `firebot-vehicle-02-depth_lidar` | `/dev/video0` (Z16 伪彩+HUD) | `640×360 @ 10fps` (~600 kbps) | 默认待机，按需点击开启 |
| 红外热成像 | `roof_thermal` | `firebot-vehicle-02-roof_thermal` | `/dev/video6` (UVC MJPG) | `640×512 @ 15fps` (~500 kbps) | 默认待机，按需点击开启 |

---

## 6. 联调启停与安全门禁操作速查

### 6.1 管理员一键断开 / 重连（统一运行期门禁，无需 SSH）
- 云端 `.env.server` 保持 `FIREBOT_DEPLOYMENT_ENV=REAL`、`DOWNLINK_FROZEN=false`、`CANONICAL_DOWNLINK_ALLOWLIST=firebot-vehicle-02`，`u-dao-firebot-command-dispatcher-1` 与 `tailscale serve :8883` 常驻运行。
- **界面操作**：管理员登录 `https://firebot.youdaozd.com` → 点击顶部栏或监控页「**关闭云端全部连接**」/「**打开云端并重新连接**」：
  - 关闭时：`mqtt-ingress` 丢弃入站、API/`OperationReadiness`/`dispatch_gate` 立即冻结全部下行（`CLOUD_LINK_DISABLED`）、撤销全部手动租约、暂停视频。
  - 重新打开时：立即恢复 MQTT 接收与视频拉流，并自动解除冻结（前端即时刷新 `OperationReadiness`，无需重启容器或 SSH 手动解冻）。
- **接口调用**：`POST /api/v1/system/cloud-link`（需 `settings.manage` 权限）。

### 6.2 云端服务器底层门禁（`u-dao-cc`）
```bash
# 开启 Tailscale MQTT 转发 + 放行 R002 控制测试门禁
sudo tailscale serve --bg --tcp=8883 tcp://127.0.0.1:18883
sudo bash /srv/u-dao/projects/firebot/runtime/toggle-r002-control-test.sh enable

# 冻结控制门禁 + 关闭 Tailscale MQTT 转发
sudo bash /srv/u-dao/projects/firebot/runtime/toggle-r002-control-test.sh disable
sudo tailscale serve --tcp=8883 off
```

### 6.3 车端 R002 上云网关启停（`tl@100.92.5.113`）
```bash
# 1. 启动本地 ROS 桥接 + 任务控制服务 + 语音服务（不自动启动底盘与导航）
bash /home/tl/ROBOT-Web/r002_cloud_uplink/start_ros_gateway.sh

# 2. 启动传感、三路视频、云控代理上云三进程
bash /home/tl/ROBOT-Web/r002_cloud_uplink/start_uplink.sh

# 3. 停止全部上云进程
bash /home/tl/ROBOT-Web/r002_cloud_uplink/stop_uplink.sh
```

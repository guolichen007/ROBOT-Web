# Firebot 智能灭火机器人云控平台（ROBOT-Web）

Firebot 云控平台（`ROBOT-Web`）用于管理、监控和远程调度园区自主灭火机器人（当前主对接机型 `firebot-vehicle-02` / R002）。平台覆盖管理员多租户运维后台、现场操作员单屏工业工作台、云端安全下发门禁、按需多传感器视频拉流及 5G 车端直连链路。

线上访问地址：`https://firebot.youdaozd.com/`

## 系统架构

```mermaid
flowchart LR
  subgraph Web["前端（Vue 3 + TypeScript + Vite）"]
    OP["操作员单屏工作台"]
    ADM["管理员监控与配置后台"]
  end

  subgraph Cloud["云端服务器 u-dao-cc（Docker Compose）"]
    NGX["Nginx 443 TLS / 反向代理"]
    API["FastAPI 核心服务"]
    PG["PostgreSQL 18"]
    RD["Redis 8（Stream / 租约 / 云开关）"]
    ING["MQTT Ingress"]
    DSP["Command Dispatcher"]
    MQ["Mosquitto 8883 TLS"]
    MTX["MediaMTX（SRT 入 / WHEP 出）"]
  end

  subgraph Edge["车端 R002（Ubuntu 20.04 / ROS Noetic）"]
    AG["r002_ros_cloud_agent.py"]
    VID["video_uplink.py + lidar_depth_uplink.py"]
    SEN["sensor_uplink.py"]
    ROS["ROS1 底盘 / 导航 / 雷达 / 机构 / 语音"]
  end

  Web --> NGX
  NGX --> API
  NGX --> MTX
  API --> PG
  API --> RD
  API --> DSP --> MQ
  MQ --> ING --> PG
  ING --> RD
  AG <-->|"5G 国内直连 TLS 8883 (Schema 1.3)"| MQ
  VID -->|"SRT 推流（RGB 常开 / 深度与红外按需）"| MTX
  SEN --> MQ
  AG <--> ROS
```

## 核心能力（V1.0 基线）

- **双角色工作台**：
  - **操作员单屏工作台**：集成 1:1 配准园区美化地图（52 车位）、1+2 按需视频墙（RGB、前/后雷达深度图、红外热成像）、单键启停、停止任务、主动 ROS 自动/手动模式切换、固定路线巡检、车位定点前往与返航、实时语音转文字喊话（TTS）、防火布 4 步联动与限位监测、ISO 13850 一键急停。
  - **管理员后台**：包含车队与设备状态、企业多租户与企业邮箱登录、细粒度页面与车辆权限分配、地图与点位总览（`/parking`）、巡逻路线可视化编辑器（`/maps/editor`）、数据回传分析、用户点击日志与 gzip 压缩归档审计、全站云端连接总开关。
- **车端零侵入直通**：云端可视化编辑的巡检路线在下发时由车端代理自动同步至 `waypoints{N}.xml` 与 `patrol_route.json`，无需改动车端底盘和导航源码。
- **工业安全门禁**：
  - ISO 13850 一键急停零延迟锁零，解除急停须二次安全确认。
  - ISO 3691-4 模式切换零速互锁（现场遥控器 `3→0` 接管与 `0→3` 归位自动取消任务并持续锁零）。
  - 手动全向遥控内置 150 ms 脉冲、650 ms 车端 watchdog 锁零与弱网 RTT 自动降速/停机。
  - 热成像火警采用多帧中值滤波 + 连续 3 周期（约 6 s）高温像素面积防抖，消除冷启动误报。

## 目录结构

```text
apps/
  api/                  FastAPI 后端、Alembic 数据库迁移、Pytest 测试
  web/                  Vue 3 + TypeScript 前端、Vitest 单测、Playwright E2E
services/
  mqtt-ingress/         MQTT 遥测/状态/回执入库与 Redis 实时广播
  command-dispatcher/   Outbox 事务发令与最终安全门禁（dispatch_gate.py）
  task-worker/          后台任务调度与状态收敛
packages/
  protocol-schemas/     MQTT Schema 1.2 / 1.3 协议定义与校验模型
deploy/u-dao/           u-dao-cc 云端 Docker Compose 与 Nginx 模板
infra/                  Mosquitto、MediaMTX、Nginx、容器镜像配置
scripts/                预提交门禁（pre-commit-check.sh）、测试与运维脚本
docs/                   系统技术文档、部署运维与协议文档
```

## 本地开发与验证

### 前端（`apps/web`）

```bash
cd apps/web
npm ci
npm run dev          # 本地开发
npx vitest run       # 单元测试
npm run build        # vue-tsc 类型检查 + 生产构建
```

### 后端（`apps/api`）

```bash
pip install -r requirements.lock
cd apps/api
python -m pytest -q
```

### 提交前门禁

```bash
bash scripts/pre-commit-check.sh
```

或安装 `pre-commit` 自动执行 `.pre-commit-config.yaml`：

```bash
pip install pre-commit && pre-commit install
```

## 云端部署（u-dao-cc）

生产服务器固定按 Git 提交 SHA 打包发布到 `/srv/u-dao/projects/firebot/releases/<SHA>`，禁止在服务器直接拉取未锁定分支：

```bash
git archive --format=tar.gz -o release.tar.gz HEAD
scp release.tar.gz u-dao-cc:/tmp/
# 服务器解压至 releases/<SHA>，更新 current 软链后执行：
sudo docker compose -p u-dao-firebot \
  --env-file /srv/u-dao/projects/firebot/runtime/env/.env.server \
  --env-file /srv/u-dao/projects/firebot/runtime/env/public-activation.env \
  -f docker-compose.server.yml \
  -f deploy/u-dao/compose.u-dao.yml \
  -f deploy/u-dao/compose.u-dao-public.yml \
  up -d --build api web
sudo docker exec u-dao-firebot-nginx-1 nginx -s reload
```

## 分支与发布规范

- `main`：主线发布分支，与线上生产环境保持一致。
- `feature/r002-map-site-visual-poc02`：当前保留的维护微调支线，后续小改动在此验证后合入 `main`。
- 提交信息遵循 Conventional Commits（`feat` / `fix` / `docs` / `chore` / `refactor` / `test`），版本记录见 [CHANGELOG.md](CHANGELOG.md)。

## 核心技术文档

- 全栈架构与车端对接规范：[docs/Firebot_V1.0_全栈技术文档.md](docs/Firebot_V1.0_全栈技术文档.md)
- R002 车端控制按钮与路径映射：[docs/R002_CLOUD_VEHICLE_INTEGRATION_GUIDE.md](docs/R002_CLOUD_VEHICLE_INTEGRATION_GUIDE.md)
- 文档总索引：[docs/README.md](docs/README.md)

## 许可说明

本仓库为私有商业项目，未经仓库所有者书面授权，不得复制、分发或用于其他项目。

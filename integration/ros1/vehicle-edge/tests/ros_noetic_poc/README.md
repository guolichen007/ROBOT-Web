# R002-R11 Phase C｜ROS Noetic POC（Ubuntu 20.04 / Noetic / Py3.8.10 隔离容器）

任务书 §9：以真实 rospy Subscriber 接收 Fake Publisher 消息，验证车端 bridge
（`integration/ros1/vehicle-edge/bridge/firebot_bridge`）在目标环境的行为与 fail-closed 合同。

## 安全边界（硬约束）

- 隔离容器，`--network none`：只有容器内回环，无宿主端口、无外网、无真实车辆 LAN。
- 隔离 roscore：`ROS_MASTER_URI=http://127.0.0.1:11339`（非默认 11311）。
- 仅 Fake Publisher（本目录 `fake_publisher.py`）；**禁止真实 ROS Master / 传感器 / 硬件 / 实车网络**。
- 不发布任何真实 ROS topic 到任何真实系统；消息包 `battery_sdk/smog_detect/igk_robot`
  是 POC 合成 msg（字段合同与 bridge 字段列表一致），**禁止用于实车**。
- 运行时不写 `/workspace`（只读挂载）；证据只写 `/out`（宿主 `artifacts/.../phase-c/`）。

## 文件

- `Dockerfile` — 基于 `osrf/ros:noetic-desktop-full`（Ubuntu 20.04 + Noetic + Python 3.8）
- `requirements.lock` — paho-mqtt（bridge 锁定依赖）+ pytest
- `ros_ws/src/{battery_sdk,smog_detect,igk_robot}` — POC 合成 msg 包（catkin_make 生成真实 message class）
- `fake_publisher.py` — Fake Publisher 节点（场景化合成消息，stdin 驱动）
- `poc_runner.py` — 编排器（S1–S8，exit 0=PASS，证据落 `/out`）
- `../../../scripts/r2_ros_noetic_poc.ps1` — 宿主侧一键构建+运行

## 宿主侧运行（Windows PowerShell）

```powershell
powershell -ExecutionPolicy Bypass -File scripts/r2_ros_noetic_poc.ps1
```

## 编排器场景

| 段 | 验证内容 |
|----|----------|
| S1 | 环境基线：`lsb_release`/`rosversion -d`/`python3 --version`/`pip freeze` 落盘 |
| S2 | Master 不可用真实行为基线：Noetic `rospy.init_node` 对死 master 静默无限阻塞（实测）→ 直接 spawn 15s 无 ready、不伪报就绪；真正 fail-closed 在父层 `RosChildManager`（TCP 探测不 spawn + ready 8s 超时 terminate/退避，S3 覆盖） |
| S3 | 真实 `RosChildManager`：无 master 不 spawn → master 出现 spawn/READY → 样本入栈（OK/cov/seq/session）→ 发布端 seq 单调递增 → invalid 清除 canonical pose（不续命）→ master 死亡 terminate+清 telemetry → 重启全新 generation 重注册（ROS1 节点不自动重注册：fake publisher 随恢复重启） |
| S4 | AMCL：ready providers 全量 True（typed 全订阅、cartographer 未订阅）；battery 七字段/smog/robot_status 11 字段/thermal/map（header 顶层、身份零推断）/path 回调证据；placeholder battery/status 类型白名单；feedback（含坏 JSON 不杀进程）；命令发布回路（MQTT cmd → `/firebot_bridge/command` 映射）；负例：缺 stamp/未来 stamp/错 frame/NaN/坏四元数全部 fail-closed；高协方差 DEGRADED；旧 stamp STALE；SIGTERM rc=0 |
| S5 | Cartographer 分开测试（PoseStamped，amcl 未订阅、AMCL 消息不收）；默认 none 无 typed location 订阅（placeholder 通道仍可用）；非法 provider 回落 none |
| S6 | 地图身份：checksum 只来自配置、ROS topic 零推断；`location_enabled=false` 不上行；wrong frame 不上行（真实 `make_location`）；seq 回退守卫（真实 `BridgeState.accept_location_sample` SEQ_REGRESSION） |
| S7 | 容器内跑车辆侧 bridge 单测套件（真实 ROS 环境下 `ros_types` 全部就绪；忽略需 mosquitto 的 `test_e2e_sim_chain.py`，属 Phase E） |
| S8 | 汇总 `summary.json`（machine-readable），exit code |

## 证据输出（/out）

`00-environment.txt`、`requirements.lock.txt`（完整依赖锁定）、`00-runner-transcript.log`
（原始编排日志）、`roscore.log`、`pytest-container.log` + `pytest-container.xml`、`summary.json`。

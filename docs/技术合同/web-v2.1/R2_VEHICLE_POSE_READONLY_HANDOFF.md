# WEB-R2 车云只读位姿联调交接（R2-4）

状态：DRAFT，未冻结。仅只读位姿；不新增任何生产 MQTT 下行主题，不恢复真实控制（REAL_CONTROL=NO-GO）。底层导航、Hybrid A*、TEB、障碍恢复与真实驱动由车端同事负责，不在本文件范围。

## 1. Web/服务器侧已就绪的接收面

服务器只认既有 canonical 1.3 `robot/{vehicle_id}/location` 上行（mqtt-ingress `handle_location`）或 vehicle_agent v1 telemetry 的 `pose`。R2 起，服务器在实时投影中为位姿单独记录来源字段，首页地图与“当前位置示教”只读取这些字段：

| 字段 | 含义 | 来源 |
|---|---|---|
| `pose_observed_at` | 车端观测时间 | canonical `timestamp`（车端填写）/ v1 `telemetry.ts` |
| `pose_received_at` | 服务器接收该位姿的时间 | ingress 接收时刻 |
| `pose_boot_id` | 位姿所属车端启动会话 | canonical `boot_id` / v1 当前 robot.boot_id |
| `pose_source` | `CANONICAL:location`、`MOCK:location`、`ROS_COMPAT:location`、`VEHICLE_AGENT_V1:telemetry` | ingress |

`server_received_at` 被 sensor/odom/status 共用，不再代表位姿新鲜度。地图契约未核验（ROS_COMPAT 未通过 `map_contract_verified`）时，坐标与上述字段一起移除。

首页 `GET /api/v1/scenes/console/{vehicle_id}` 给出：地图身份 `MATCH / UNVERIFIED / MISMATCH / UNKNOWN`（MATCH 需要场景已登记校验和且车端上报相同 `map_checksum`），位姿 `LIVE / STALE / OFFLINE / UNKNOWN / HIDDEN`。错配隐藏位姿；未知位姿不画、不放到 HOME；陈旧/离线显示带时间戳的最后位姿。

## 2. 需要车端只读证据才能闭环的事项

车端原始附件 autocar-main 中，Cartographer 以纯定位模式发布 `/tracked_pose`（`geometry_msgs/PoseStamped`，`cartographer_dual_lidar.lua: publish_tracked_pose = true`，`web_nav/INTERFACE.md §3.2`）。仓库内 ROS1 bridge（`integration/ros1/vehicle-edge/bridge/firebot_bridge/ros_adapter.py`）订阅的是 `/amcl_pose`（`PoseWithCovarianceStamped`），文档注释写的是 `/firebot_bridge/location`；附件中没有发现 `map_checksum` 生成代码，也没有发现 `/firebot_bridge/location` 的发布者。实际部署可能有额外适配，在拿到车端只读证据前，Web 不假设任何一种。

请车端同事只读提供（不改车端代码、不重启导航）：

1. `rostopic info /tracked_pose` 与 `rostopic hz /tracked_pose`，以及一条 `rostopic echo -n1 /tracked_pose`（含 `header.stamp`、`header.frame_id`）。
2. 是否存在 `/amcl_pose`、`/firebot_bridge/location`，各自的发布者节点（`rostopic info`）。
3. 现场 bridge 的 `FIREBOT_MAP_CODE / FIREBOT_MAP_VERSION / FIREBOT_MAP_CHECKSUM / FIREBOT_LOCATION_ENABLED` 实际值，以及 `map_checksum` 的计算方法（建议：corp.pgm 与 corp.yaml 的 sha256，或 pbstream sha256，需车端确认）。
4. 一条真实 `robot/{vehicle_id}/location` 上行样本（脱敏凭证），用于核对 `timestamp`、`boot_id`、`seq`。

拿到后，服务器侧只需在场景编辑器“导航地图校验和”登记同一 `map_checksum`（草稿、有审计），首页即可从 UNVERIFIED 变为 MATCH；示教资格随之可用。

## 3. SIM 与 REAL 隔离

同一组件同时支持真实 R002 与 `firebot-sim-r002-01`：每辆车各自的 Redis 投影、各自的场景绑定、各自的地图身份与 boot；视图永不互借（`test_sim_and_real_vehicle_views_never_mix_identity_or_pose`）。SIM 位姿接口由 VM CC 独立交付，走既有 SIM 凭证与 `_sim/v21/` 隔离命名空间；真实车辆不使用 SIM 凭证。

## 4. 明确不做

不为位姿联调新增下行主题；不为演示新开发临时导航；场景发布≠加载≠运动授权；不部署生产、不执行生产迁移。

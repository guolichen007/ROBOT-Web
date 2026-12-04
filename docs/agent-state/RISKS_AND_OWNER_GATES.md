# RISKS_AND_OWNER_GATES

## 安全硬门禁（本轮始终有效）

```text
REAL_CONTROL=NO-GO
PRODUCTION_MUTATION=NONE
VEHICLE_MUTATION=NONE
DOWNLINK=false
DOWNLINK_ALLOWLIST=[]
FIREBOT_LOCATION_ENABLED=false
FIREBOT_SUPPORTED_COMMANDS=[]
FIELD_VERIFIED=NOT_RUN
```

## OWNER 审批队列（全部 HOLD，只登记不等待）

| ID | 事项 | 状态 |
|---|---|---|
| OAG-01 | 真实 LAN 网络只读联调（reachability） | HOLD |
| OAG-02 | 真实 ROS Provider 启动（单一 Provider、只读订阅、车辆静止） | HOLD |
| OAG-03 | 静止定位核验（pose/TF/map identity 采集对照） | HOLD |
| OAG-04 | RGB/Thermal 真实采集（相机 owner 与设备占用方案） | HOLD |
| OAG-05 | LAN 真实控制（单一低风险动作、速度/时间/现场人员/停止方式） | HOLD |
| OAG-06 | MQTT/TLS 真实只读 uplink（凭据/设备身份/topic/ACL） | HOLD |
| OAG-07 | 真实命令/云端下行（白名单、lease、互锁、现场计划） | HOLD |
| OAG-08 | 地图发布/加载车辆（map_code/checksum、备份/恢复） | HOLD |
| OAG-09 | 生产部署/DB mutation/dispatcher/downlink | HOLD |

详见 OWNER_APPROVAL_QUEUE.md（动作/目标/前置证据/风险/停止条件/回滚方式/最小批准范围）。

## 主要风险

- R-001 现场实际定位 Provider 未核验：实现显式选择 `none | cartographer_tracked_pose | amcl_pose`，默认 none，禁止双 Provider 自动抢占。
- R-002 旧 Web rosapi 前置检查 fail-open：不复刻浏览器直连 ROS 控制；LAN 网关只读、无任意 ROS topic/service proxy；不暴露 11311/9090。
- R-003 软件 `/e_stop` 被误当硬件急停：状态/文档明确区分，不推断 estop_active。
- R-004 无 Header 消息（BatteryInfo/Float32）伪造 source stamp：只记录 receive time。
- R-005 模拟闭环被误报为现场验证：Fake accepted 标注 SIMULATED；生产配置 executor disabled、capability 空。
- R-006 无 Header 的 DTO 缺省 0/false 被误认为真实读数：缺 Provider=UNKNOWN/UNAVAILABLE，不填 0/false。

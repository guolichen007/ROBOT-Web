# OWNER_APPROVAL_QUEUE｜待批准事项

以下仅登记，不构成授权；未获 OWNER 对具体动作/目标/时机的当前明确批准，全部 HOLD。本轮不询问、不执行。

| ID | 事项 | 状态 | 最小批准范围 | 目标 | 前置证据 | 风险 | 停止条件 | 回滚方式 |
|---|---|---|---|---|---|---|---|---|
| OAG-01 | 真实 LAN 网络只读联调 | HOLD | 指定车辆管理 IP/维护 LAN/时间，只读连通性，不改网络 | 确认维护 LAN 可达性 | 本包 Phase 0-3 模拟闭环证据 | 误连 ROS 控制接口 | 只做批准范围 reachability，不扫描未知网段 | 停止探测即可，无状态变更 |
| OAG-02 | 真实 ROS Provider 启动 | HOLD | 指定单一 Provider、时间、现场停止方式 | 核对 type/rate/stamp/frame/covariance/TF | 电源/串口 owner 清单、启动/停止脚本审查 | 传感器/底盘误启动 | 指定 Provider 未确认前不启动；异常立即停 ROS launch | 关闭对应 launch；车辆静止 |
| OAG-03 | 静止定位核验 | HOLD | 指定车辆静止采集 pose/TF/map identity | 验证 map→odom、odom→base 唯一权威 | OAG-02 采集数据 | TF/帧混淆 | 静止状态下采集，不发布运动命令 | 停止采集进程 |
| OAG-04 | RGB/Thermal 真实采集 | HOLD | 指定相机 Provider 和设备占用方案 | 验证两路图像链路 | 单 owner 采集方案评审 | 双进程抢相机设备 | 不允许双进程打开同一设备 | 停止采集 owner |
| OAG-05 | LAN 真实控制 | HOLD | 指定单一低风险动作、速度/时间/现场人员/停止方式 | 验证控制链路与急停 | OAG-01..03 全 PASS + 硬件急停确认 | 车辆运动失控 | 任何异常/失联立即零速+急停 | 停止命令、切断 LAN、物理急停 |
| OAG-06 | MQTT/TLS 真实只读 uplink | HOLD | 指定凭据、设备身份、topic/ACL、只上行 | 验证遥测上行 | 证书/ACL 方案评审 | 误开启下行 | DOWNLINK=false、命令能力空 | 撤销凭据/断开 uplink |
| OAG-07 | 真实命令/云端下行 | HOLD | 单独命令白名单、lease、互锁、现场计划 | 验证受控命令执行 | L6 独立审查 + OAG-05 | 误动作/重复执行 | TTL/lease/互锁任一失效即拒 | 禁用执行器、恢复 allowlist 空 |
| OAG-08 | 地图发布/加载车辆 | HOLD | 指定 map_code/checksum、备份/恢复 | 验证地图加载安全 | 地图资产库 DRAFT 修正完成 | 错误地图致定位漂移 | 校验失败不加载 | 恢复上一版本地图 |
| OAG-09 | 生产部署/DB/dispatcher/downlink | HOLD | 单独生产任务书与授权 | 生产变更 | 全部本地验证证据 | 生产中断/数据污染 | 按任务书回滚窗口 | 按任务书回滚方案 |

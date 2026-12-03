# WEB_VEHICLE_ADAPTER_CONTRACT_REPORT（G4 · 统一车辆适配器与能力合同）

**执行端：Desktop CC**　**日期：2026-12-03**　**分支：`work/web-first-hardware-ready-01`（本地，未推送）**
**代码：`e1a3fe1`（适配器 + 能力分级 + 只读端点 + Schema + UI + 测试），修正 `1bc3a85`（MOCK 源不升级合同级）**
**门禁不变：REAL_CONTROL=NO-GO · VEHICLE_MUTATION=NONE · DOWNLINK=false · DOWNLINK_ALLOWLIST=[]**

**总体结论：合同 / mock 层 PASS；真实车辆验证 = NOT_RUN（本轮禁止接触车辆）。本报告中的任何 PASS 都不是实车证明。**

## 1. 架构：不新建下行路径

```
Web/API ──► 既有唯一派发链：Command → Outbox → dispatcher → 协议适配器（CANONICAL_MQTT / VEHICLE_AGENT_V1 / ROS_COMPAT / SIM_EXECUTOR）
              ▲ 门禁：OperationReadiness（服务端唯一权威）· freeze_state · DOWNLINK=false · allowlist=[]
VehicleAdapter（新，apps/api/app/modules/vehicle_adapter.py）
  ├─ 读：get_status / get_telemetry / get_capabilities / get_operation_readiness /
  │      get_scene_load_receipt / get_mission_feedback / get_command_status   —— 统一只读投影
  └─ 写：request_scene_load / submit_mission / cancel_mission / send_device_operation
         ├─ RealVehicleAdapter（R001/R002/firebot-vehicle-01/02 及一切非合成命名空间）
         │     → 恒 accepted=false, execution_state=REJECTED, reason=REAL_CONTROL_NOT_AUTHORIZED
         │       detail: command_created=false · outbox_written=false · mqtt_published=false · ros_called=false
         └─ ProtocolReadAdapter（仅 firebot-sim-* 合成命名空间）
               → ROUTED_TO_EXISTING_PIPELINE_ONLY（指向既有受门禁端点，本层不派发）
```

- 适配器选择 `adapter_for(robot)`：`is_synthetic_namespace(vehicle_id)` 为假 → **一律 RealVehicleAdapter**（名单 `REAL_VEHICLE_IDS` 显式排除，即使名字匹配 `firebot-sim-*` 也不放行）
- 本层**没有**任何 MQTT/ROS/HTTP 客户端调用；测试拦截 `paho.mqtt.client.Client.publish`（被调用即记录，断言为空），并对 Command/Outbox 等表逐表计数前后相等

## 2. 统一返回结构 `AdapterResult`

`request_id · correlation_id · vehicle_id · boot_id · protocol_version · adapter_name · accepted · execution_state · reason_code · source_timestamp · received_at · detail`

`execution_state` 严格区分（`EXECUTION_STATES`）：

| 状态 | 含义 | 不等于 |
|---|---|---|
| HTTP_RECEIVED | HTTP 已接收 | 服务端接受 |
| SERVER_ACCEPTED | 服务端接受（含 CREATED/QUEUED/**PUBLISHED**） | 车端收到 |
| VEHICLE_ACK | 车端 ACK | 开始执行 |
| VEHICLE_EXECUTING | 车端开始执行 | 完成 |
| SUCCEEDED / FAILED | 执行完成 / 失败 | — |
| UNKNOWN | 结果未知（TIMEOUT / PUBLISHED_UNCONFIRMED / EXPIRED / NEEDS_REVIEW） | 失败 |
| REJECTED | 门禁或车端拒绝，未执行 | — |

**HTTP 202 或 MQTT publish 成功都不等于执行成功**（`test_publish_is_not_execution`）。

## 3. 命令生命周期与安全语义

- 生命周期 `COMMAND_LIFECYCLE`：CREATED → QUEUED → PUBLISHED → ACK_ACCEPTED → EXECUTING → SUCCEEDED / FAILED / CANCELLED，另有独立状态 TIMEOUT / PUBLISHED_UNCONFIRMED / NEEDS_REVIEW（不折算为 FAILED/SUCCEEDED）
- 重发决策 `retry_decision`：终态 → `NEW_INTENT_REQUIRED`；结果未知 + 运动命令 → `RECONCILE_FIRST`（**禁止盲目重发**）；在途 → `IN_FLIGHT_DO_NOT_RESEND`
- 五种停止语义（`STOP_SEMANTICS`，绝不互相替代）：SOFTWARE_STOP · MISSION_CANCEL（CANCEL_REQUESTED ≠ CANCELLED）· NAVIGATION_STOP · MOTION_STOP（连续静止帧确认）· HARDWARE_ESTOP（车载独立安全回路；浏览器/普通 MQTT 不是唯一安全链路）

## 4. 状态新鲜度与准入

| 规则 | 实现 | 测试 |
|---|---|---|
| FRESH ≤ 2 s；STALE ≤ 10 s；OFFLINE；无时间戳 UNKNOWN | `freshness` | `TestFreshnessAndStatus` |
| 过期数据绝不显示为正常在线 | STALE 单列 | `test_stale_is_never_shown_as_normal_online` |
| 未来时间戳 = 时钟不可信 → UNKNOWN | `age < -1 s` | `test_future_timestamp_is_untrusted` |
| 急停 NULL = UNKNOWN，绝不当 false | `estop_display` | `test_estop_null_is_unknown_not_false` |
| 无 readiness = UNKNOWN，不是允许 | `get_operation_readiness` | `test_readiness_absent_is_unknown_not_allowed` |
| 上行准入：错车 / 缺 boot / boot 变更须 BOOT_SESSION / seq 重复或迟到 / 缺源时间 / 过期 / 未来 | `message_admissible` | `TestUplinkAdmission`（7） |
| 下行合法性：缺 request/command/correlation/idempotency / 错车 / 错 target_boot_id / 缺 expires / 已过期 | `command_admissible`（只判定不派发） | `TestCommandContract`（7） |

## 5. 能力分级 VehicleCapabilities

`UNKNOWN → DECLARED → CONTRACT_VERIFIED → FIELD_VERIFIED`，只能由证据单调升级：

- 车端自报（RobotCapability）**最多 DECLARED**
- CONTRACT_VERIFIED 只来自平台侧独立登记 `RobotIntegrationProfile.*_contract_verified`，且必须先有声明；**`source_kind=MOCK` 时忽略**（`1bc3a85`：种子与模拟代理写入的标志不是独立合同测试证据，证据中记 `MOCK_SOURCE_IGNORED`）
- FIELD_VERIFIED 只来自 `RobotSensorProfile.verified_at`，且必须先有声明（有现场记录无声明仍 UNKNOWN）
- 机械执行器（防火罩/伸缩杆/水阀/前升降/后升降/门帘）：命令/ACK/反馈/开限位/关限位/互锁/超时/停止方式/故障状态 9 项逐项 `NOT_VERIFIED`；`controllable=false` 恒成立；防火罩 `DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED`，其余 `NOT_IMPLEMENTED`

测试栈实测（`g4/capabilities-R001.json` / `R002.json`）：底盘前进、导航、路线执行、HOME、RGB、热成像、烟雾 = **DECLARED**；其余 UNKNOWN；无任何 CONTRACT_VERIFIED / FIELD_VERIFIED。完整矩阵见 `VEHICLE_CAPABILITY_MATRIX.md`。

## 6. 只读端点与 UI

| 端点 | 说明 |
|---|---|
| `GET /api/v1/robots/{id}/vehicle-capabilities` | 能力矩阵（站点范围，越权 404） |
| `GET /api/v1/robots/{id}/adapter-status` | 适配器名、状态投影、OperationReadiness、`real_control: "NO-GO"`、执行状态/生命周期/停止语义字典 |

UI：车辆管理 → 展开车辆详情 →「接入合同与能力分级」（`VehicleIntegrationContract.vue`）。**只有一个按钮「刷新」**（E2E 断言按钮集合 = `['刷新']`），显示 NO-GO、分级与机构合同状态。

## 7. JSON Schema 与样例

`packages/protocol-schemas/vehicle-adapter/vehicle-adapter.schema.json`（draft 2020-12）。样例：

| 文件 | 期望 |
|---|---|
| `real_submit_mission_rejected.json` | valid |
| `real_device_operation_rejected.json` | valid |
| `status_stale_estop_unknown.json` | valid |
| `sim_routed_to_existing_pipeline.json` | valid |
| `real_placeholder_claims_success.invalid.json` | **invalid**（真实占位声称成功被 Schema 拒绝） |
| `rejected_but_accepted.invalid.json` | **invalid**（REJECTED 却 accepted=true 被拒绝） |

测试 `TestSchemaGoldenFixtures`：样例逐个校验 + 运行时真实输出（真实车辆占位的 get_status / submit_mission / send_device_operation，及合成车辆 cancel_mission）现场校验通过。

线协议（canonical MQTT 1.2 / vehicle-agent v1 / ROS2 合同）**未修改**；`check_protocol_drift.py` EXIT 0。

## 8. 测试

| 层 | 结果 |
|---|---|
| `apps/api/tests/test_web_first_g4_vehicle_adapter.py` | 35 passed（含 `1bc3a85` 新增 MOCK 源不升级） |
| `vehicle-integration-contract.test.ts` | passed（只读、NO-GO 显示） |
| E2E `web-first-g6-acceptance.spec.ts` 业务主线 | passed（只有「刷新」按钮、NO-GO、防火罩 DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED） |
| 实车 | **NOT_RUN**（禁止） |
| GitHub CI | **NOT_RUN**（未推送） |

## 9. 实车接入时需要做的（不在本轮）

见 `REAL_VEHICLE_INTEGRATION_CHECKLIST.md`：实现车端 RealVehicleAdapter 的真实写方法（需 OWNER 授权与独立合同评审）、合同测试登记 CONTRACT_VERIFIED、现场验证登记 FIELD_VERIFIED、机构 9 项合同逐项验收。

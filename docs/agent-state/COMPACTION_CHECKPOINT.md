# COMPACTION_CHECKPOINT（REPAIR-SIMULATION-R1）

CP-Final（2026-12-04，Phase 8 收尾中写入）｜`/compact` 由用户侧执行，以文件落盘为准。

恢复入口：`docs/agent-state/REPAIR_SIMULATION_R1_STATE.md`（权威）→ `artifacts/REPAIR-SIMULATION-R1/NEXT_RESUME.md` → 本文件。

- Phase 0-7 全部 PASS；Phase 8：Linux 全量 1073P/1F/2S（1F=CRLF 行尾基线，非回归）；全量 E2E 在跑。
- 修改面/命令/env/Compose 锚点见 STATE 文件；全部测试日志在 `artifacts/REPAIR-SIMULATION-R1/{01_pose,02_gateway,03_ros_telemetry,06_full_chain,08_regression,browser,logs}/`。
- 收尾顺序：全量 E2E 结果 → 统一入口 run-r2-repair-sim.ps1 实测 → evidence 打包（r1_build_evidence.py：SHA256SUMS + secret scan + manifest）→ FINAL_REPORT 补全 → 只停止本轮 project。
- 禁止：真实 ROS/传感器/相机/MQTT/车辆 IP；生产写入；commit/push；reset/clean/stash；删测试/放宽断言；OAG-01..09 执行。
- 安全门禁：REAL_CONTROL=NO-GO、FIELD_VERIFIED=NOT_RUN、PRODUCTION_MUTATION=NONE、VEHICLE_MUTATION=NONE、OWNER_APPROVAL_QUEUE=HOLD。

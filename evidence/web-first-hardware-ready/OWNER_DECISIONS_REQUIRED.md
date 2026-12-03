# OWNER_DECISIONS_REQUIRED（需要 OWNER 当前明确授权的事项）

**日期：2026-12-03**　**分支：`feature/web-first-hardware-ready-01`（已推送 origin；未合并、未打 tag、未建 PR）**

下列事项超出本轮授权范围，本轮**均未执行**。每项列出动作、目标、风险、回滚方案，等待 OWNER 逐项明确授权。

| # | 事项 | 具体动作 | 目标 | 风险 | 回滚方案 | 建议 |
|---|---|---|---|---|---|---|
| D1 | C01 导航图校验和登记 | `PUT /api/v1/scenes/6554ecd0-…/nav-map-checksum`（corp NAV `b2790e08…`） | C01 DRAFT `corp-c01-webedit-01` | 低：仅元数据；登记错误会使发布/计划冻结错误身份 | 再次 PUT 正确值（DRAFT 阶段可改） | 先由车端确认 corp.pgm 与车载地图逐字节一致后登记 |
| D2 | C01 场景发布 | `POST /api/v1/scenes/{id}/publish` | `corp-c01-webedit-01`（需先清理 UAT 测试数据或另建干净 DRAFT） | 中：发布后成为可被计划/加载引用的不可变版本 | 发布版本不可改；以新 DRAFT 发布新版本替代，旧版归档 | D1 完成 + 规划器可达性验证后再发布；V2 计划在 C01 的验证依赖此项 |
| D3 | C01 DRAFT 测试数据处置 | 保留 / 归档 `corp-c01-webedit-01`（含 UAT-TEST-01、R-01、S-01、LANE-01） | C01 | 低 | 归档可恢复 | 建议保留作 UAT 证据，正式地图另建干净 DRAFT |
| D4 | 迁移 0014 到 C01 | `alembic upgrade head`（新增独立表 `scene_patrol_plans`，不改既有表） | C01 PostgreSQL | 低-中：新表 + 索引；与既有表无外键改动（仅引用 map_versions） | `alembic downgrade 20261127_0013`（表为空时可回退；有数据时迁移拒绝回退，需先导出） | 先在 C01 库备份后执行；生产暂不执行 |
| D5 | 迁移 0014 到生产 | 同上 | 生产库 | 中 | 同上 + 生产备份恢复 | 待 C01 运行验证后另行授权 |
| D6 | 部署本轮代码到 C01 | 构建镜像（api/web）替换 C01 `r4-0cee59c` | C01 栈 | 中：新端点 + UI 变更 | 回滚到 `r4-0cee59c` 镜像 | 推荐经 GitHub CI 通过后执行 |
| D7 | 合并 / PR / tag / Release | 合并到 main 或 R002 收口分支 | 仓库 | 低（代码层） | revert | 待 GitHub CI 结果与评审 |
| D8 | 是否快进 `feature/firebot-r002-web-closure-01` | 将该远端分支快进到本分支 HEAD（`beb0a91` 是本分支祖先，可快进） | origin | 低 | 强推回 `beb0a91`（需额外授权） | 本轮未做，避免改动共享分支 |
| D9 | 语义区域（KEEP_OUT / SPEED_LIMIT / ONE_WAY / 作业区 / 消防安全区） | 需车端确认 ROS1 move_base costmap 插件与下发方式，再定义合同 | 车端 + 平台 | 高：未经车端消费的区域会造成“看似生效”的假安全 | — | **HOLD**，本轮未实现存储与编辑 |
| D10 | 告警处理人字段 | 新增 `resolved_by / closed_by` 列（迁移） | 平台库 | 低-中：改动既有生产表 | downgrade 删列 | 现状：确认人已显示、处理人见审计日志；如需在详情直接显示需授权改表 |
| D11 | 历史报告重算 | 对 G5 之前已 READY 的报告重新生成以获得分类与追溯 | 平台库 | 低：覆盖旧报告文件 | 旧文件备份 | 现状 UI 标注“未分类，不得视为真实报告”；是否批量重算由 OWNER 定 |
| D12 | 真实车辆接入各阶段 | `REAL_VEHICLE_INTEGRATION_CHECKLIST.md` B1–B6 | 车辆 | 高 | 每阶段独立回滚（DOWNLINK=false + freeze） | 每阶段单独授权；firebot-vehicle-02 不作为目标除非 OWNER 指定 |
| D13 | 打开下行 | `DOWNLINK=true`、`DOWNLINK_ALLOWLIST=[单车]`、RealVehicleAdapter 写方法实现 | 平台 + 车辆 | 极高 | 一键 DOWNLINK=false + freeze_state | 最后一步，现场值守 |

保持不变：REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=NONE · VEHICLE_MUTATION=NONE · DOWNLINK=false · DOWNLINK_ALLOWLIST=[] · SCHEDULE_EXECUTION=PREVIEW_ONLY。

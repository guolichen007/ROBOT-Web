# Firebot R002｜WEB-HMI-UI-01 交付报告

**执行端：Desktop CC**　**日期：2026-12-02**
**基线：`0cee59c`（feature/firebot-r002-web-closure-01）→ 提交 `85aaba6` + `b10a09f`**
**门禁：REAL_CONTROL=NO-GO、DOWNLINK=false、PRODUCTION_MUTATION 仅限「媒体流登记」（官方事务工具，见 §5）**

---

## 1. 修改文件清单

| 文件 | 变更 |
|---|---|
| `apps/web/src/components/monitor/DeviceControlPanel.vue` | 标题与「详情」同一行（小字号右对齐）；默认折叠全部反馈数据（v-show）；关键原因常驻简短状态标识；按钮组 `device-actions--single-row` 恒单行 |
| `apps/web/src/components/monitor/VehicleAgentControls.vue` | 新增 `detailOpen`（任务状态/错误行折叠，离线提示常驻）；bar 变体目标车位改 SlotSelectDropdown |
| `apps/web/src/components/monitor/SlotSelectDropdown.vue`（新增） | 向上弹出 ARIA 列表框：Teleport 顶层、fixed+bottom 锚定、高度受屏幕剩余空间封顶、内部滚动、键盘/焦点/禁用/选中语义、选择只 emit change |
| `apps/web/src/components/monitor/slot-select-dropdown.test.ts`（新增） | 11 例：ARIA 角色/向上定位/键盘导航跳过禁用项/Enter 选择/Escape/外部点击关闭/菜单内点击与滚动不关闭/空值选项 |
| `apps/web/src/lib/device-presentation.ts` | 移除重复的 `fire_shield_mech` 投影条目（合同 §4 防火罩段保留 展开/停止/回收 唯一展示）；说明文字（限位/互锁备注）从标题移入详情区 `note` 字段；前/后升降装置改名 前升降/后升降（对齐任务按钮表） |
| `apps/web/src/lib/device-presentation.test.ts` | 设备列表断言更新 + 新增重复动作标识合同测试 + 详情折叠/独立展开/单行容器/常驻标识测试 |
| `apps/web/src/styles/responsive.css` | 设备按钮 32px（低高度 ≤860px 时 28px）；设备卡压缩；标题行/详情按钮/常驻原因单行截断/弹层样式 |
| `apps/web/src/views/MonitorView.vue` | VehicleDiagnosticsPanel 移入独立折叠详情区（默认折叠，`v-if=agentBound`） |
| `apps/web/e2e/current-monitor-layout.spec.ts` | 新增 WEB-HMI-UI-01 首屏验收（1675×1243/1920×1080 零滚动、1366×768 适配可滚动触达、按钮单行/高度、详情展开可滚动、测量报告写 artifacts）；视口切换后 KPI 行稳定轮询（消除 resize 中间态误判） |
| `apps/web/e2e/vehicle-agent-mock.spec.ts` | 车位选择适配新列表框（向上几何断言 + 选项点击） |
| `apps/web/tests/console-r1c-layout.test.ts` | 动作按钮选择器排除新增的详情入口 |
| `apps/api/app/dev/register_vehicle_streams.py` | 新增 **002 专项媒体流登记入口**（`python -m app.dev.register_vehicle_streams 002 [--apply] [--rollback]`，目标/流写死 firebot-vehicle-02，复用同一事务核心与审计） |
| `apps/api/tests/test_register_vehicle_streams_002.py`（新增） | 5 例：目标写死/dry-run 零写入/apply 幂等 REUSE/篡改 receipt 零删除/机器人不存在不创建 |

## 2. 防火罩重复动作标识——追踪结论

- 合同：`docs/技术合同/web-v2.1/R002_OPERATION_CONTRACT.md` §4 DeviceOperation 定义 `fire_shield_*`（开/关/停）为合同动作，`ACTION_MATRIX`：防火罩 开/关/停 = `fire_shield_*` HOLD；Web 只做面板与合同，REAL 恒 `DEVICE_FEEDBACK_CONTRACT_NOT_VERIFIED`。
- 问题：`defaultFirebotDevices()` 中的 `fire_shield_mech` 投影与 DeviceControlPanel 专用防火罩段渲染同一物理设备、重复 `fire_shield_open/close` 动作标识（DOM 出现两组同 data-device-action）。
- 处置：删除重复的**投影条目**，保留合同防火罩段（展开/停止/回收 三动作、OperationReadiness 驱动）为唯一展示。未删除任何动作（open/close 仍在合同段）、未改变设备身份（防火罩仍单组展示）。单元测试固化该合同断言。

## 3. 首屏空间验收（Playwright 真实测量）

**OWNER 基准 1675×1243（生产 firebot.youdaozd.com，车辆 firebot-vehicle-02）：**

- 左侧面板：247×920；控制区 clientHeight=873 = scrollHeight（**零滚动**）
- 7 组按钮全部完整可见，组内同 y（单行），高度 32px，实测坐标见
  `prod-device-tab-measurements-1675x1243.json`（例：防火罩 展开@(y=507.8,h=32)/停止/回收；门帘 @y=992.1）
- 无横向溢出（scrollWidth=innerWidth=1675）、页面未滚动（scrollY=0）、面板位于左侧导航之下不遮挡
- 详情展开后可正常滚动；折叠后关键原因常驻可见
- **1920×1080**：同样零滚动通过（e2e 断言 scrollHeight≤clientHeight+1）
- **1366×768 适配**：按钮 28px、单行、无横向溢出、无导航遮挡；面板可滚动触达全部按钮
  （低高度下侧栏导航占高，为适配模式；OWNER 基准为第一验收口径）
- 未使用固定高度/overflow:hidden 裁切按钮；折叠用 v-show（DOM 保留，展开即见）

## 4. 目标车位下拉框（向上弹出）

- 未采用 TDesign Select：1.20.5 的 trigger 无 combobox 角色、且需精确控制「高度≤屏幕剩余空间」，
  按任务要求实现符合 ARIA 的自定义列表框（listbox pattern）。
- 实测（V1 mock 浏览器 E2E + 1920×1080 截图 `dropdown-upward-1920x1080.png`）：
  菜单底边 ≤ 触发框顶边（向上）、菜单整体在可视区域内、Teleport 到 body 不受父级 overflow 裁剪。
- 选择只更新 selectedSlotId，不发导航命令（E2E 断言选择后 navigate 仍禁用）。
- 键盘：↑/↓/Home/End/Enter/Escape/Tab；关闭后焦点回触发框；禁用车位 aria-disabled 不可选；当前项 aria-selected。
- 关键修复：菜单内 pointerdown/scroll 不触发「外部点击关闭」，否则选项 click 事件丢失（E2E 捕获后修复，11/11 单测覆盖）。

## 5. 视频连接按钮恢复

- 现象：生产 firebot-vehicle-02 的「红外热成像」卡无「连接视频」按钮（监控相机正常）。
- 根因：firebot-vehicle-02 只有 `roof_rgb` 流登记，缺 `roof_thermal` 流行（数据缺失，非前端缺陷）。
- 处置：新增 002 专项登记入口（firebot-vehicle-02 在 transport-profiles.json 的 protected_vehicles，
  设计上只走专项入口）→ 生产 API 容器直传该工具文件（未重建镜像）→
  `python -m app.dev.register_vehicle_streams 002 --apply`（rgb=REUSE、thermal=CREATE，事务+审计）。
- 验收：生产两卡均显示「连接视频」；点击后进入连接流程（当前无真实视频源，按设计显示
  「视频连接异常」并保留重试按钮——车端视频源接入前为预期行为）。

## 6. 地图缺失只读调查

| 检查项 | 结果 |
|---|---|
| 生产 GET /scenes | **`[]`——生产零场景** |
| 生产 GET /scenes/console/firebot-vehicle-02 | `SCENE_V2_NOT_CONFIGURED`，binding=null，map_identity=UNKNOWN/NO_SCENE |
| 生产车辆 | firebot-vehicle-02（R002）存在、enabled、CANONICAL_MQTT、boot 有效 |
| C01 GET /scenes | 3 个 **DRAFT**（corp-c01-uat 及 2 个 SIM_A1 草稿），无 PUBLISHED |
| C01 绑定 | firebot-vehicle-02 → corp 场景 `BOUND_DRAFT_PREVIEW`（草稿预览）；地图身份 VEHICLE_MAP_UNKNOWN |
| **结论** | **地图未导入/场景未创建**——生产没有任何场景，不存在“车辆未绑定”的修复空间；需 OWNER 单独授权导入（本任务禁止 POST /scenes/import、禁止绑定/发布/整库复制） |

**官方导入接口所需资产清单（C01 corp 场景对应源文件，SHA256 与场景 display_layers 逐项一致）：**

```
/srv/u-dao/projects/firebot/staging/r4-cand/corp-resource/base/
  source/corp.pgm           b2790e0844a3529db7b99307f74176f9cb22bf7bedc7865d1ba7912ae9580e5f   （导航图，2122×1909，0.05 m/px）
  source/corp.yaml          c04015458f6dcafc2676cdd22034661fe43419cfc5312f1f87a4e5acda2a5208   （导航参数）
  corp_operational.png      024fbe34e1dd9452829f0875243304897ee85fbb9c43e1da88c25eaee5cc8aaa   （OPERATIONAL 图层）
  corp_raw.png              f8f295cf5d58652c2c2b83f45eaaee4f4111dc2cfa35124534514cc1643db525   （RAW 图层）
  corp_candidate.world      181014de59feb57dac5e937356566cdc892673899d06e5e5afa3d91723f761d2
  corp_manifest.json        af0ff46ded44b2fa094eafa047690776f23a19c2558c22219ea85ab1ef1b4bb7
  corp_points_preview.json  fae9c63d29be16aee06cee92ce27d789307f7fcea83ac6ba5c7bbf86a6c1f7d4
  source/homing.xml         a11e60258f1c196d49eed246eadd91d2af5857ced0590936f3fb187f6fd85ba5
  source/waypoints.xml      99d6bad8acdc3848a1634f53843d77b5de432ea7d1351b69f04fd88d13091eed
```
其余（README/build 脚本/URDF/spec）见同目录 `SHA256SUMS`。

## 7. 自动化测试原始结果

| 门禁 | 结果 |
|---|---|
| Web 单测（vitest） | **399 passed / 45 files** |
| 后端流登记 pytest（容器） | 002 新 5 例 + 001 15 例 + generic **20 passed** |
| typecheck / lint / format:check | 全过（ruff 全过） |
| build（vue-tsc + vite） | 通过 |
| Playwright 全量 E2E（测试栈） | **36 passed / 3 skipped（既有条件跳过）/ 0 failed** |
| vehicle-agent-mock 浏览器 E2E（隔离运行时） | **1 passed**（含向上弹层几何断言） |
| baseline.spec 首轮 1 例失败 | 定位为测试栈遗留任务状态（CANCELLED 巡检 resume=AVAILABLE 致服务端 409）；清理任务、回等待区后 6/6 通过——**非本次回归** |

## 8. 部署（已执行，未重建镜像）

- 生产（firebot.youdaozd.com / u-dao-firebot 栈 @0cee59cb）：
  - Web：本地 `npm run build` → dist 直传 `u-dao-firebot-web-1:/usr/share/nginx/html`（旧 dist 备份于容器 `/dist-backup-0cee59c`）
  - API：`register_vehicle_streams.py` 直传 `u-dao-firebot-api-1` 后执行 002 登记（--apply）
- 生产登入验收：admin / ydkj12345678，车辆切换 firebot-vehicle-02，截图与测量见证据目录；页面无 JS 错误。

## 9. 未解决问题与风险

1. **地图导入待 OWNER 单独授权**：生产零场景（§6），本任务按禁令未做任何导入/绑定/发布。
2. **视频源未接入**：双路流已登记，但车端/媒体源尚无推流，点「连接视频」会按设计报连接异常——接入视频源后即走 WHEP 会话。
3. **1366×768 低高度下左侧面板需滚动**：侧栏品牌区+7 项导航占高约 282px，7 张设备卡（32/28px 按钮下限）单列放不下；已按适配口径保证单行/无溢出/可滚动触达。若 OWNER 要求 1366×768 也零滚动，需改应用壳（导航折叠/换行），另立任务。
4. **部署形态**：生产 Web 为容器内直传 dist（未重建镜像）；容器镜像标签仍标 0cee59cb，与内部 dist（85aaba6+b10a09f）不一致——重建/回滚镜像前请勿仅凭标签判断版本。回滚路径：容器内 `/dist-backup-0cee59c` 拷回。
5. **V1 目标车位弹层**：生产 R002 为 CANONICAL_MQTT，不渲染 vehicle_agent bar；弹层已在隔离 V1 mock 浏览器 E2E 与单测中验证，真实 V1 车辆接入后再做现场验收。

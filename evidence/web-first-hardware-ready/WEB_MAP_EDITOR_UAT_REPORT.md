# WEB_MAP_EDITOR_UAT_REPORT（G1 · 地图管理与编辑器完善）

**执行端：Desktop CC**　**日期：2026-12-03**　**代码：`1610664`（基于 `0caf0a1`，分支 `work/web-first-hardware-ready-01`，本地未推送）**
**门禁不变：REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=NONE · VEHICLE_MUTATION=NONE · DOWNLINK=false**

## 1. C01 只读预检与隔离证明

**隔离证明**：本机 `127.0.0.1:28084` → SSH 隧道 → 云主机 `127.0.0.1:28084`（`r4c_forward.py 10.240.12.10 443 28084`）
→ `10.240.12.10` = 容器 `fb-r4c-c01-edge-1`，网络 `fb-r4c-c01-be`（C01 独立栈：`fb-r4c-c01-{api,web,postgres,redis,mosquitto,observer,task-worker,mqtt-ingress}`，
独立 PostgreSQL 库）。生产栈为 `u-dao-firebot-*`，未经过、未触碰。
C01 `/health/ready`：`control_plane=FROZEN`、`vehicle_control=DISABLED (downlink_enabled=false)`、`command_dispatcher frozen`。

**C01 场景（`GET /api/v1/scenes`，只读）**：

| version | scene_id | map_code | status | revision | scene_digest | 点/路线 |
|---|---|---|---|---|---|---|
| corp-c01-uat | `b1001df9-ea80-4429-aceb-b0d71ee7525e` | corp | DRAFT | 2 | null | 9 / 1 |
| dmx5ta4ne | `afe46f0f-…` | SIM_A1 | DRAFT | 2 | null | 1 / 0 |
| dmx5mpeg4 | `b3cd677a-…` | SIM_A1 | DRAFT | 2 | null | 1 / 0 |

无 PUBLISHED 场景（与交接一致）。站点唯一：`U-DAO`（`8cd6d2e2-…`）。

**corp-c01-uat 地图身份（逐项与历史 SHA256 一致）**：

| 资产 | SHA256 | 结果 |
|---|---|---|
| NAV 导航图 corp.pgm | `b2790e0844a3529db7b99307f74176f9cb22bf7bedc7865d1ba7912ae9580e5f` | 一致 |
| NAV YAML corp.yaml | `c04015458f6dcafc2676cdd22034661fe43419cfc5312f1f87a4e5acda2a5208` | 一致 |
| OPERATIONAL corp_operational.png | `024fbe34e1dd9452829f0875243304897ee85fbb9c43e1da88c25eaee5cc8aaa` | 一致 |
| RAW corp_raw.png | `f8f295cf5d58652c2c2b83f45eaaee4f4111dc2cfa35124534514cc1643db525` | 一致 |
| nav_map_checksum | null（未登记） | — |

分辨率 0.05 m/px，原点 (-6.3019, -9.95464, yaw 0)，2122×1909 px；点 9（HOME + WP01–WP08）、路线 1（CORP-REF，8 点全 STOP）、车位 0、走廊 0。

## 2. 独立 DRAFT（唯一一次写入授权范围内操作）

`POST /api/v1/scenes/b1001df9-…/drafts {"version":"corp-c01-webedit-01"}` → **201**，新 scene_id `6554ecd0-ed41-426e-b665-d25f829cf121`，DRAFT rev 1
（原始请求/响应：`g1-c01-uat/api-create-draft.json`）。复制后立即复核源场景：**完全一致**。

未执行：`POST /scenes/import`、发布、加载、console-binding、巡检任务、MQTT 下行。未以 firebot-vehicle-02 为任何场景加载/任务目标。

## 3. 编辑器功能补齐（代码，`1610664`）

| 项 | 状态 | 说明 |
|---|---|---|
| A 图层：NAV/RAW/OPERATIONAL 切换、底图显隐、透明度、覆盖层（点/路线/车位/走廊）显隐、身份 SHA | PASS | 所有图层共用同一 `scr()` map→屏幕变换；既有几何对拍 E2E 全过 |
| A 坐标：世界/地图/屏幕转换、原点/分辨率/旋转、缩放/平移/适配 | PASS（既有） | 几何对拍 spec 19/19 |
| B 点位：新增/删除/移动/旋转/精确坐标/朝向/类型/**容差**/车位关联，稳定 UID | PASS | 容差与服务端上限一致（xy≤2 m、yaw≤π），可清除；检查器显示 UID 与路线引用 |
| C 路线：新建（由巡检点生成 / **选点新建**）、**删除整条（二次确认）**、重命名、反向、增删航点、**插入航点**、排序、STOP/PASS_THROUGH、闭合、**复制**、**预览高亮**、引用校验 | PASS | 删除走本地草稿 + 整份 PUT（与 `DELETE /routes/{id}` 同语义，同受 expected_revision 保护） |
| D 车位：矩形/多边形绘制、移动、旋转、顶点编辑、**顶点插入/删除**、编号、启停、删除、点位引用校验 | PASS | <3 顶点、自交、重复顶点一律拒绝，不保存无效多边形 |
| E 走廊：创建（沿巡检点 / **绘制中心线**）、**宽度/顶点/编号编辑**、**删除**、**路线关联/解除**、**方向反转** | PASS | 被路线引用时拒绝删除；中心线顺序即通行方向 |
| F 编辑历史：Undo/Redo（含 Ctrl+Y）、保存、刷新恢复、乐观锁、revision 冲突提示、离开警告 | PASS | 新增**应用内路由离开确认**与**本地未保存备份**（保存失败/刷新后可恢复，限同 revision + 同地图身份） |
| 缺失 1：DRAFT 复制入口 | PASS | 对所有状态开放；DRAFT 有未保存修改时禁用（以服务器已保存版本为源） |
| 缺失 2：路线删除 | PASS | 见 C |
| 缺失 3：站点选择 | PASS | 移除 `sites[0]` 隐式选择；单站点预选但仍为显式下拉；未选拒绝 `SITE_REQUIRED` |
| 缺失 4：版本比较 | PASS | 稳定 UID 配对；地图身份（NAV/YAML/校验和/OPERATIONAL/RAW/几何参数）+ 点/路线/车位/走廊 新增/修改/删除，坐标 1 mm、角度 0.001 rad 容差 |
| 缺失 5：发布前分级检查 | PASS | 1 几何 · 2 点位坐标 · 3 栅格中心 · 4 路线拓扑（Web 可判定）· 5 车体扫掠 **NOT_VERIFIED** · 6 规划器可达性 **NOT_VERIFIED** · 7 现场验证 **NOT_RUN**；几何 PASS ≠ 导航 PASS |
| 缺失 6：1 m 右侧作业包络 | PASS | 名义 1.0 m；实测/最小验证恒 null；状态 PENDING_FIELD_VERIFICATION；旧 0.20–0.30 m 不作为依据（`/plans` 旧接口中该常量仅保留为历史兼容字段，未进入新逻辑） |
| 3.5 语义区域（KEEP_OUT/SPEED_LIMIT/ONE_WAY/作业区/消防安全区） | **HOLD** | 见 §6 |

**附带修复的既有缺陷**：`App.vue` 用 `<RouterView v-slot>` 渲染页面，App 模板读取的时钟/遥测每 ~200 ms 刷新会连带重渲染当前页面，
编辑器检查器中键入但尚未提交的 `:value` 输入被模型值覆盖（MutationObserver 取证：未改代码时 500 ms 内 8–15 次覆盖）。
改为无插槽 `<RouterView :key="route.path">`（按路径重建语义不变），修复后 0 次。工具条改为画布内换行，800×600 下不再覆盖资产树。

## 4. C01 DRAFT 浏览器 UAT（`g1-c01-uat/`）

方式：本地新版编辑器（vite dev，`1610664` 源码）→ 代理到 C01 隔离 API；Playwright 页面级**网络守卫**：
除 `auth/login|refresh|ws-ticket` 外，任何非 GET 请求只放行 `PUT /api/v1/scenes/6554ecd0-…`，其余一律 abort 并判失败。

| 步骤 | 结果 | 截图 |
|---|---|---|
| 打开 DRAFT（运营图底图），切 RAW、透明度 60%、身份 SHA 显示与 §1 一致 | PASS | 01、02 |
| 新增测试点位 UAT-TEST-01（30.5, -0.2） | PASS | 03 |
| 修改 WP01 坐标（x +0.25 m）、WP02 朝向（10°） | PASS | 03 |
| 选点新建路线 R-01（HOME→UAT-TEST-01→WP02），修改顺序 | PASS | 04 |
| 复制路线 R-01-C-01 → 二次确认删除 | PASS | 04 |
| 绘制车位 S-01、修改顶点 V1.x、插入顶点（5 顶点） | PASS | 05 |
| 绘制走廊 LANE-01、宽度 2.0 m、关联 R-01 | PASS | 06 |
| Undo（关联撤销）/ Redo（恢复） | PASS | 06 |
| 保存（PUT 200，rev 1→2） | PASS | 07 |
| 刷新 → 重新打开 → 路线顺序/车位 5 顶点/走廊宽度/WP02 朝向/新点坐标全部恢复 | PASS | 08 |
| 发布前分级检查（只读）：1–4 PASS，5/6 NOT_VERIFIED，7 NOT_RUN | PASS | 09 |
| 版本比较 corp-c01-uat → corp-c01-webedit-01：地图身份一致；点 +1 ~2 −0（UAT-TEST-01 新增，WP01 position、WP02 yaw 修改）；路线 +1；车位 +1；走廊 +1 | PASS | 10 |
| 网络守卫拦截 | **0 次**（`writes.json`：唯一写入 = PUT 草稿 200） | — |

**源场景零修改证明**：`source-corp-c01-uat.before.json` 与 `source-corp-c01-uat.after.json`（UAT 后重新 GET）
SHA256 均为 `47709f1c72471b3e5c82335893945207887ef4bf83fabf2df49e1d0664619e2d`；status DRAFT、revision 2 不变。
DRAFT 编辑前后：`draft-corp-c01-webedit-01.before.json`（rev 1：9 点/1 路线/0 车位/0 走廊）→ `….after.json`（rev 2：10 点/2 路线/1 车位/1 走廊），
导航图与两个展示层 SHA 与源一致。C01 PUBLISHED 场景数仍为 0。

## 5. 自动化测试

| 门禁 | 结果 |
|---|---|
| 新增单测 `scene-editor-g1.test.ts` | 20 passed（路线删除/复制/插入、走廊编辑/反向/删除、顶点增删与自交拒绝、容差上限、备份恢复身份校验、UID 版本比较、分级检查） |
| 前端单测全量 | **419 passed / 46 files** |
| lint / format:check / typecheck / build | PASS |
| 新增 E2E `web-first-g1-editor.spec.ts`（测试栈真实后端） | PASS（导入站点→点/容差→选点建路线/插入/排序/复制→删除确认/撤销重做→车位顶点→走廊→图层→保存刷新→分级检查→DRAFT 复制→版本比较→源不变→保存失败 500 后本地备份恢复） |
| Playwright 全量 E2E | **37 passed / 3 skipped / 0 failed**（`g0/e2e-full-g1.log`） |
| C01 UAT | 1 passed（见 §4） |

## 6. 语义区域调研（HOLD）

车端 ROS1 基线 `integration/ros1/ROS1实车接口基线.json`：导航接口仅 `move_base_msgs/MoveBaseAction`；
`firebot_control_adapter.py` 只调用车辆现有「开始导航」入口（waterplus/navi_pose → move_base），不消费任何区域/costmap 配置。
仓库中**不存在**车端 costmap 层（keepout/speed/prohibition layer）的配置或消费合同。ROS2 Nav2 Costmap Filter 不适用（车端为 ROS1）。

结论：KEEP_OUT / SPEED_LIMIT / ONE_WAY / 设备作业区 / 消防安全区在获得车端消费合同前只能是
`DRAFT_METADATA_ONLY`，不得宣称参与导航避障。本阶段**未实现**存储与编辑（避免产生「看似生效」的元数据），
列入 `OWNER_DECISIONS_REQUIRED.md`：需车端确认 move_base costmap 插件（如 costmap_prohibition_layer / 自定义 layer）与数据下发方式。

## 7. 未解决问题与风险

1. C01 运行的 web 镜像为 `r4-0cee59c`，**未部署本阶段前端**（按禁令不部署）；UAT 通过本地新版编辑器 + C01 API 完成。
2. `corp-c01-uat` 无 `nav_map_checksum`，仍不可发布（本任务也禁止发布）。
3. 语义区域 HOLD（§6）。
4. GitHub CI：NOT_RUN（未推送）。

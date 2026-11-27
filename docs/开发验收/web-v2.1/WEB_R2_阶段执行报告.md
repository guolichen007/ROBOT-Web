# Firebot V2.1 阶段执行报告 — WEB-R2（真实 corp 地图、场景业务与车云联调准备）

## 阶段身份

| 项 | 值 |
|---|---|
| ROLE | 桌面 CC（Web/服务器） |
| STAGE | WEB-R2（R2-0 … R2-5） |
| BASE_SHA | `0cccbba8df8a3588c04ee89bbe09e692986c2ace`（CI Run 45993135446：completed/success，10/10 作业成功） |
| CODE_SHA | `33bb08c`（本报告提交位于其后） |
| ENVIRONMENT | 隔离沙箱：PostgreSQL 18.4、Redis 7.2、mosquitto、uvicorn、mock-robot、vite preview、chrome-headless-shell；仅 loopback |
| CONTRACT_VERSION | 2.1.0-draft.3（SceneManifest 增加两个可选字段，向后兼容） |
| 资源包 | Firebot_MAP_SIM_R2_implementation.zip sha256 `8e520239c8b4c341286449cbac14857db3944c7ed0d82c693d2b5c03231775c8`；外层 33 项 + base 14 项内部 SHA256 全部 OK |

## 实际完成

R2-0：0cccbba 对应 CI Run 45993135446 最终全部 10 个作业成功，无需修复。

R2-1（真实 corp 首页）：0013 迁移新增 `scene_display_layers`（OPERATIONAL/RAW 展示层，服务器完整解码后与导航 PGM 逐像素对拍，内容寻址 URL，已发布版本只增不改）与 `robot_console_scenes`（车辆首页场景绑定，仅决定显示）。`GET /api/v1/scenes/console/{vehicle}` 返回 模式 / 地图身份 / 位姿状态。首页 `SceneMapCanvas` 在同一 SVG 像素空间绘制原尺寸底图与覆盖层：默认视窗（9 点包围盒 +6 m，含状态栏余量）、全图、滚轮按指针缩放、拖动平移、跟随、运营图/原始图切换、实算比例尺、未知/占用/空闲图例。R002 无匹配地图时显式空态，不回退示例停车场；位姿未知不放 HOME；R001 原地图不变。真实 corp 地图不入库，经 `scripts/r2_import_corp_scene.py` 通过服务器 API 导入。

R2-2（场景数据与点位）：导入 8 个巡检点（WP01–WP08，保留 XML 顺序/坐标/朝向/来源索引）与 HOME（仅 x/y/yaw）；parking.xml 不重复导入；无消防作业点时显示“未配置”。编辑器与首页共用已核验展示层；新增缩放平移、航点上移/下移/移出/追加、示教资格预检、“设为该车首页场景”。通用场景目标选择（ScenePointBar），旧 R001 车位选择保持。

R2-3（定点缺陷）：#1 回执所有结果先过身份/boot/加载/时间校验；#2 新发布 manifest 使用 `digest_alg=scene-digest/2` 绑定 `route_arrivals`，历史 scene-digest/1 资产原样校验；#3 示教只接受位姿专属接收/观测时间、当前 boot、已登记且车端回显一致的地图校验和，提供只读资格检查，人工编辑保留；#4 操作资格从请求发出时刻计龄、异常未来时间拒绝、窗口在两次轮询间照常到期、点击时重读时钟。

R2-4（车云只读准备）：ingress 为位姿写入 `pose_observed_at / pose_received_at / pose_boot_id / pose_source`（server_received_at 被 sensor/odom 共用）。交接文档 `docs/技术合同/web-v2.1/R2_VEHICLE_POSE_READONLY_HANDOFF.md` 列出车端 `/tracked_pose` 与仓库 bridge `/amcl_pose` 的差异及 map_checksum 生成缺口。SIM 与 REAL 视图互不借用（回归用例）。

提交（BASE..CODE，8 个，均独立可审查）：

| SHA | 内容 |
|---|---|
| 7b49b37 | ingress 位姿专属来源字段 |
| c5d8f44 | 0013 展示层 + 首页绑定 + corp 导入工具 |
| 6b8c6ca | 首页 SceneMapCanvas |
| 3115609 | R2-3 #1 回执校验顺序 + #2 版本化摘要 |
| c244af4 | R2-3 #3 示教可信位姿 |
| ccc1b57 | R2-3 #4 操作资格时钟边界 |
| c404386 | R2-2 编辑器业务 |
| 33bb08c | 车云只读交接文档 + SIM/REAL 隔离回归 |

## 验证证据

| 门禁 | 结果 |
|---|---|
| ruff check / format、mypy（app + services/*/main.py）、迁移清单 | 通过 |
| 迁移矩阵（empty/rev2/3/8/10/11/12 → head 0013） | 7/7 PASS |
| alembic downgrade base → upgrade head → seed | 通过 |
| 后端 pytest（CI 同集合，按字母切片同库） | 845 passed，2 skipped，0 failed |
| 真实 corp 展示层对拍（FIREBOT_R2_RESOURCE_DIR） | 1 passed（类别计数 free 1135174 / occupied 17500 / unknown 2898224，与资源 manifest 一致；柔化预览被拒绝） |
| 合同向量 | 231 passed（+8 R2 回执向量） |
| 前端 eslint / prettier / vue-tsc / vitest / build | 通过；vitest 273 passed |
| 红→绿 | R2 回执向量在 R1C 实现上 8 项中 7 项错误接受；R2 操作资格用例在 R1C 实现上 4/7 失败 |
| E2E current-monitor-layout + multi-vehicle | 8 passed |
| E2E console-layout-mutants（R1C_LAYOUT_MUTANTS=1） | 1 passed |
| E2E readiness-race（FROZEN=true） | 1 passed（enabled_after_stale_release=[]） |
| E2E console-states live/offline | 2 passed |
| E2E baseline | 4 passed，1 failed：WHEP 匿名请求期望 401 得到 404——沙箱无 MediaMTX/媒体反代，非本轮改动；CI e2e 作业使用完整 compose 栈 |
| 真实浏览器 corp 取证（r2-corp-capture.mjs） | first 13/13、mismatch 1/1、offline 1/1、fire 3/3 检查通过；页面错误 0 |
| 真实浏览器编辑器闭环（r2-editor-flow.mjs） | 12/12 步通过 |

截图覆盖：三档分辨率首屏、原始图、缩放（指针下点位保持）、平移、全图、跟随、点位选择、R001 旧地图、A→B→A 最终 R002、地图错配、离线、火警未定位独立告警（1680/1366，安全按钮未被遮挡）、编辑器三档、编辑后/刷新后、REVISION_CONFLICT、发布被拒、首页共享数据、TEST-ONLY 发布后首页“已发布·未加载”。

## 跨端交接

合同：SceneManifest 新增可选 `digest_alg`（`scene-digest/2`）与 `route_arrivals`；车端加载回执须回显发布时的 digest。回执校验顺序变更已写入向量（R2_ 前缀）。服务器 API 新增：`PUT/GET /scenes/{id}/display-layers/{kind}`、`PUT /scenes/{id}/console-binding`、`GET /scenes/console/{vehicle}`、`DELETE /scenes/console/{vehicle}/binding`、`GET /scenes/{id}/teach-eligibility`。车端需只读提供 `/tracked_pose`、bridge 位姿来源、map_checksum 计算方法与一条真实 location 样本（见交接文档）。VM CC：SIM 位姿继续走 `_sim/v21/` 隔离通道，未改动。

## 风险及状态

P0：无。P1：车端位姿链路未取证（/tracked_pose vs /amcl_pose，map_checksum 无生成代码），corp 场景因此保持草稿、身份 UNVERIFIED、不可发布、不可自动示教——这是正确的拒绝状态。P2：顶部状态栏仍显示车辆原始 X/Y（R1C 组件），地图错配时地图已隐藏位姿但状态栏数字未随之标注；默认视窗为资源 [31,605,1617,1237] 加约 10% 上下余量并按视口比例扩展（data-points-viewbox 精确保留资源值）。未完成：真实车辆只读联调、Gazebo 任务执行（按指令留待车端反馈）、push 与 CI。

REAL_CONTROL: NO-GO　PRODUCTION_MUTATION: NONE

## 下一阶段

最小建议：OWNER push 后读取同 SHA CI；车端提供只读证据后登记 corp map_checksum，复跑首页 MATCH 与示教资格。需独立审查：scene-digest/2 对车端回执的影响、展示层逐像素对拍规则。需 OWNER 授权：任何生产迁移/部署、真实车辆位姿接入配置变更。

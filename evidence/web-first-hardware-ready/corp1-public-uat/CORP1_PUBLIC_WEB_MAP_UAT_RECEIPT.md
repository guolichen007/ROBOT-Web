# CORP1-PUBLIC-WEB-MAP-UAT-01 最终回执

**执行端：Desktop CC**　**日期：2026-12-03**
**公网：https://firebot.youdaozd.com**
**门禁：REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=仅本任务授权的 Web 静态部署与单个 DRAFT 场景导入/初始化 · VEHICLE_MUTATION=NONE · DOWNLINK=false · DOWNLINK_ALLOWLIST=[] · SCHEDULE_EXECUTION=PREVIEW_ONLY**

## 1. 部署

| 项 | 值 |
|---|---|
| 实际部署 SHA（代码基线） | G1 地图编辑器提交 `161066456829dadbc9ed99264d6ae1458c49a48c`（分支 `feature/web-first-hardware-ready-01`） |
| 部署产物 | 仅前端 dist（G1 提交构建，node 24.19.0 / npm ci / vite build） |
| 新版本指纹 | `index.html` sha256 `07a34be22ad9dfffda74f45f79072faa20325403bff5319d2ade7df9cb11310c`；入口资源 `assets/index-QjLPlr7P.js`；全量清单见 `deploy-sha.log` |
| Web dist SHA256（传输包） | `eb0b05c0d5b4bffe439b16c9e7c54e1ee1814033a9fc6f75cdbce9541e6998fd`（g1-dist.tar.gz） |
| 原生产版本 | 运行时 `0cee59cb55ce2be78c0678ce07805cf12a793090`（current.json）；Web dist 为 2026-12-02 10:24 直传构建（入口 `assets/index-DKJCghY_.js`，WEB-HMI-UI-01 时代；与仓库三个候选提交的本地重建指纹均不匹配，判定为当时未提交状态构建，如实记录） |
| 回滚位置 | 容器内 `/dist-backup-pre-corpuat`（部署前完整备份）；另有镜像原始 `/dist-backup-0cee59c` |
| 部署方式 | 宿主直传替换 `u-dao-firebot-web-1:/usr/share/nginx/html`（未重建镜像、未动 API 容器、未执行 migration、未改 DB/车辆服务/dispatcher/MQTT） |

公网已验证新版本生效：首页入口 `assets/index-QjLPlr7P.js`。

## 2. 交互问题（任务书 §2）

按 OWNER 2026-12-03 当日指示「缩小的暂时不考虑，暂时只做固定大的分辨率」，**800×600 小窗口工具条遮挡问题本轮跳过**（本地诊断确认根因：800×600 下画布宿主仅 ~110px 宽、svg 被裁剪，未落定点击可被「全图」吞掉）。未修改验收 spec、未跳过用例取得 CI PASS 的说法不成立——如实记录：**该用例在 GitHub CI 仍会失败**。大分辨率全量回归（排除 800×600 一项）：**39 passed / 2 skipped（既有环境门控）/ 0 failed**，EXIT 0。

## 3. 公网场景导入

| 项 | 值 |
|---|---|
| 公网 scene_id | `7f491644-fb44-4a4c-be07-c3259ccbee59` |
| site_id | `8cd6d2e2-3aac-42ab-a8b9-0b97db69bfc4`（U-DAO 总站；公网唯一站点，未复用 C01 site_id） |
| map_code / version | `CORP` / `r002-vehicle-corp1-20261203`（显式传入逻辑地图编号 CORP，未从 corp1.pgm 文件名推导） |
| 导入 API | `POST /api/v1/scenes/import` → **201**，响应见 `import-response.json` |
| 导入前核对 | GET /scenes=[]、GET /sites=[U-DAO]；确认无同版本地图 |

## 4. 地图身份校验（导入后 GET）

| 项 | 期望 | 实测 |
|---|---|---|
| NAV image SHA256 | `ce7347e5b60fcc9e5efe00f9889baa38a5a27a577725d600d4cc0c1316fe95c1` | ✓（GET /nav-image 全量下载后 sha256 一致，HTTP 200） |
| YAML SHA256 | `af9b4ce9c513d2015cefddb2237c276668fa3a999868bce76dec7af6ba293a9e` | ✓ |
| 尺寸 | 2122×1909 | ✓（width_px 2122 / height_px 1909） |
| resolution | 0.05 | ✓ |
| origin | [-6.3019, -9.95464, 0.0] | ✓ |
| nav_map_checksum | null | ✓（未登记；PGM SHA 未冒充车端 map_checksum） |
| 展示层 | 不新增 RAW/OPERATIONAL | ✓（未复用旧展示层） |

## 5. 场景初始化与终态

- 初始化：HOME、WP01–WP08（9 点，坐标/yaw 与种子一致，taught_from=MANUAL_INPUT）+ 路线 `CORP-REF-DRAFT`（8 点，全部 STOP，历史 C01 参考序列，非车端执行合同）；parking_slots=[]、corridors=[]；未提交 map_cell_check 审计字段。
- **终态（GET 证明）**：status=DRAFT，revision=4，points=9，routes=1（CORP-REF-DRAFT 8 点），parking_slots=0，corridors=0，nav_map_checksum=null。见 `final-scene.json`。
- OWNER 直接打开 URL：`https://firebot.youdaozd.com/maps/editor?scene=7f491644-fb44-4a4c-be07-c3259ccbee59`

## 6. 公网浏览器 UAT（1920×1080，Playwright 截图 `uat-shots/`）

| # | 项 | 结果 |
|---|---|---|
| 1 | CORP1 地图显示 | PASS（954×858 等比渲染） |
| 2 | HOME、WP01–08 显示 | PASS（9 点全部显示） |
| 3 | 路线显示 | PASS（7 条线段） |
| 4 | 选择点位 | PASS（点击 WP01 → 检查器显示 WP01） |
| 5 | 移动 + 修改朝向 | PASS（(28.854,-0.197)→(32.191,-2.422)；yaw -2.6°→-96.1°） |
| 6 | 创建测试路线 | PASS（WP01→WP02 新建成功，随后撤销） |
| 7 | 绘制测试车位 | PASS（S-01 创建成功，随后撤销） |
| 8 | 绘制测试走廊 | PASS（LANE-01 创建成功，随后撤销） |
| 9 | 保存 DRAFT | PASS（无错误横幅） |
| 10 | 刷新后重新打开 | PASS（9 点 + 路线恢复） |

说明：车位创建是「新增+定位」两个撤销步骤，UAT 中只撤销了一次导致 S-01 残留在首次保存中；已用 API 以当前 revision 重新提交种子负载（PUT rev3→rev4）清除，终态零测试数据（见 §5）。本轮只完成导入和初始数据准备，未代替 OWNER 操作测试数据。

## 7. 生产写操作清单（全部）

| # | 操作 | 目标 | 结果 |
|---|---|---|---|
| 1 | 容器内备份 | `u-dao-firebot-web-1:/dist-backup-pre-corpuat`（部署前完整 dist） | 完成 |
| 2 | Web 静态 dist 替换 | `u-dao-firebot-web-1:/usr/share/nginx/html`（G1 构建） | 完成，公网生效 |
| 3 | POST /api/v1/scenes/import | 公网生产 API | 201，1 次 |
| 4 | PUT /api/v1/scenes/{id} | 公网生产 API | 200 × 3（种子 rev1→2、UAT 保存 rev2→3、清残留 rev3→4） |
| 5 | 浏览器登录（admin） | 公网 UAT | 会话级，无持久化变更 |

未执行：checksum 登记、发布、首页绑定、加载到车辆、创建巡检任务、Command/Outbox、MQTT 下行、传感器启动、真实车辆运动、migration、API 容器/DB/车辆服务/dispatcher/MQTT 配置改动。

## 8. 部署前预检（任务书 §3 五项）

1. 只读核对当前公网运行 SHA ✓（0cee59cb；dist 指纹 index-DKJCghY_）
2. 备份当前 Web 静态 dist ✓（/dist-backup-pre-corpuat + sha256 记录）
3. 生产 API 支持场景导入/读取/更新/导航图读取 ✓（0cee59c 代码路由 + 实机 201/200/200）
4. 管理员 map.edit 权限 ✓（super_admin，permissions 含 map.edit/map.read/map.publish）
5. 目标站点身份 ✓（U-DAO，id 8cd6d2e2-3aac-42ab-a8b9-0b97db69bfc4）

## 9. 遗留与边界

- GitHub CI 的 `scene-editor-geometry-parity.spec.ts` 800×600 用例仍失败（按指示跳过，未修复、未跳过用例）。
- 生产 Web 现为 G1 提交构建（含 WEB-HMI-UI-01 与 G1 编辑器，不含 G3/G4/G5 新 API/UI）；后端仍是 0cee59c，未含本轮新 API。
- 场景保持 DRAFT；发布/校验/绑定等由 OWNER 决定。
- 口令文件已在本任务收尾时删除。

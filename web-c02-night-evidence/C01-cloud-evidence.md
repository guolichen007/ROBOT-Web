# C01 云端候选（fb-r4c-c01）夜间交付证据 — 2026-12-02（北京）

> 证据链按固定 SHA 5027dcec64a471ee2d54a67675fe9122b01c9d5d 与独立运行日志核验；不含秘密。

## 主机与入口
- SSH：`u-dao-cc`（ubuntu@124.223.220.182:22，Windows OpenSSH + 系统 ssh-agent，专用 known_hosts）
- 候选项目：`fb-r4c-c01`（compose `-p fb-r4c-c01 -f /home/ubuntu/tmp-r5/cloud-v21/r4/c01/compose.c01.yml`）
- 回环入口：宿主 `127.0.0.1:28084`（`r4c_forward.py` → edge:443，TLS 候选 CA）
- 证据目录（服务器）：`/srv/u-dao/projects/firebot/staging/r4-c01/evidence/`

## S3 恢复（续跑，未重复 pg_restore）
- 首探即发现恢复已完成：alembic=20261122_0010，指纹与 `fp-prod.txt` 完全一致（FP_EQUAL_PROD）
- 落盘 `fp-restored.txt` + diff 通过；assets tar 仅含空目录条目（与生产 `assets|0` 一致）
- assets 卷原为无标签空卷 → 重建并补 compose 项目标签（零数据损失），tar 提取后 chown 10001
- dump/assets 哈希与 `s2.SHA256SUMS` 逐项一致（e823fd7e…/c36b833e…/e4852861…）

## S4 迁移 0010→0013 + seed（EXIT=0）
- HEADS_SINGLE_0013_OK（`20261127_0013 (head)`）；空闲连接 0；LOCK_TIMEOUT_OK（effective_database_url=5s）
- 迁移 elapsed=5.33s；FP_SEED_CONSISTENT（seed 不改业务数据）；ALEMBIC_0013_OK
- 10 张新场景表全空；robots 新列全 NULL；业务指纹与生产一致（users 3b2ba8…、audit 108）
- 脚本修正：CPG 补 `-c`；heads 精确匹配；time 不能执行 shell 函数 DC；effective_database_url

## S5 旧镜像兼容（EXIT=0）
- 旧镜像 webr1-23854b0 运行于 0013 结构：live 200 → 首登 200 → 428 改密门 → 改密 200 → 重登 200 → robots/alarms 200 → COMPAT_OK
- compat_check 升级：覆盖 428 强制改密路径；结束后容器已 rm

## S6 运行验收（EXIT=0）
- ISOLATION_LEAK_ZERO_OK：10 容器逐探针，生产 PG/Redis/Broker(8883)/R001 两栈(8884)/生产 api/
  公网 broker/外网/网关 28084 全部 blocked，仅候选 PG OPEN
- FLAGS_ALL_OK（api/ingress/task-worker：DOWNLINK_FROZEN=true、SIM_DOWNLINK_ENABLED=false、
  CANONICAL_DOWNLINK_ALLOWLIST=空、VEHICLE_AGENT_V1_DOWNLINK_ENABLED=false、…）
- dispatcher_defined=0；TLS 入口 live=200 / ready=503（冻结态预期）/ X-Firebot-Env: R4C-C01-ISOLATED
- 三命令源=0：outbox_unpublished|0、safety_commands XLEN 0、manual_commands 订阅 0
- SIM 注入拒绝（订阅层隔离）：observer_sim_msgs=8（消息进 broker 未被消费）；sim_load_requests=0 → SIM_REJECTED_OK
- 测试火警上行 C01-TEST-FIRE 入库；observer_downlink_events=0
- 修正：fire_events 查询列名（id/event_code/robot_id/state）；SIM 门禁改为验证真实隔离事实

## S6b corp 地图导入（EXIT=0）
- corp 资源 SHA256SUMS 全 OK；pgm/yaml/waypoints/homing 哈希与 STATE 身份前缀一致
- 导入成功：scene b1001df9-ea80-4429-aceb-b0d71ee7525e（DRAFT rev2，9 点=WP01-WP08+HOME，
  1 参考路线，OPERATIONAL/RAW 双层，parking=0 不虚构）
- 绑定首页预览车辆：firebot-vehicle-02（生产快照无 R002 行，脚本默认值修正）
- 回退点：corp.dump + corp-assets.tar + 哈希（72a7c214…/74d230d8…）

## S6c OWNER UAT 账号（EXIT=0）
- 独立随机 uat_admin_password（mode 600）；admin ACTIVE、must_change_password=true（首登强制改密）
- OWNER-ACCESS.md（mode 600）已写：隧道命令、候选 CA、口令文件路径（不打印秘密）

## 生产/旧候选对照（只读核验）
- 生产 api/web 镜像 ID 不变（e79bc2f6…/439f15ad…）；生产指纹 alembic 0010、users 3b2ba8…、audit 108 不变
- 旧候选 fb-r4c（28083）未动；R001 独立栈未动

## 迁移清单核验（D02）
- 本地 `check_migration_manifest.py` PASS（13 revisions）；宿主 src-c01 与本地
  migration-sha256.json 规范化 JSON 哈希一致（994d758f…，仅行尾字节差异）

## 遗留/说明
- 候选 ready=503 为 REAL 冻结态预期（运动 readiness 与只读业务健康分离；未启 dispatcher）
- 场景地图身份未核实（未登记车端 map_checksum）→ 草稿可预览、不可发布/不可用于任务
- 脚本修正在 `scripts/`（s3 未重跑——恢复已完成；s4/s5/s6/s6b/s6c 实际运行版本）

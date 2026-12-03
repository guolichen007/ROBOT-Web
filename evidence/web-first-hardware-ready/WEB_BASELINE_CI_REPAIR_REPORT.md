# WEB_BASELINE_CI_REPAIR_REPORT（G0 · CI 修复与代码基线收口）

**执行端：Desktop CC**　**日期：2026-12-03**　**分支：`work/web-first-hardware-ready-01`（本地，未推送）**
**门禁：REAL_CONTROL=NO-GO · PRODUCTION_MUTATION=NONE · VEHICLE_MUTATION=NONE · DOWNLINK=false · DOWNLINK_ALLOWLIST=[] · SCHEDULE_EXECUTION=PREVIEW_ONLY**

## 0. 基线核对（执行前）

| 项 | 结果 |
|---|---|
| 仓库 / remote | `guolichen007/ROBOT-Web` · `git@github.com:guolichen007/ROBOT-Web.git` |
| 远端分支 `feature/firebot-r002-web-closure-01` | `beb0a91d193aa6c1227339ea91a02d0f4289c0ff`（GitHub API 核实；SSH 当时被重置，改用 HTTPS 只读 API） |
| 本地工作树 `C:\Users\13576\Desktop\web_robot_c02` HEAD | `beb0a91d…`（与远端一致） |
| 本地未提交改动 | 31 个 `integration/ros2/*` 文件仅 CRLF/LF 差异（`--ignore-cr-at-eol` 无内容差异）+ 若干未跟踪报告/临时目录——**未 reset/clean/stash，原样保留** |
| Alembic heads | `20261127_0013`（单 head） |
| 开发分支 | `work/web-first-hardware-ready-01` 自 `beb0a91` 派生 |
| CI Run 46863198804 | 7 success / backend failure / e2e、vehicle-agent-container-e2e skipped（GitHub API 核实 jobs 列表；日志下载需仓库 admin 权限，未取得） |

## 1. 失败调查

**失败用例**：`apps/api/tests/test_register_vehicle_streams_002.py::test_apply_idempotent_single_transaction`（teardown error）

**本地复现（同 CI：PostgreSQL 18.4 + 同环境变量）**：

```
sqlalchemy.exc.IntegrityError: (psycopg.errors.ForeignKeyViolation) update or delete on table "robots"
violates foreign key constraint "stream_registry_robot_id_fkey" on table "stream_registry"
DETAIL:  Key (id)=(f20dd03f-…) is still referenced from table "stream_registry".
[SQL: DELETE FROM robots WHERE robots.id = %(id)s::VARCHAR]
ERROR apps/api/tests/test_register_vehicle_streams_002.py::test_apply_idempotent_single_transaction
```

**根因（测试代码，非生产代码）**：fixture teardown 在同一 Session 中 `db.delete(stream)` ×2 + `db.delete(robot)` 后一次 `commit()`。
`StreamRegistry` 与 `Robot` 之间**没有 ORM relationship**（仅 FK 列），SQLAlchemy unit of work 无法推断两表依赖，
DELETE 语句顺序不受外键约束保证——实际先发出 `DELETE FROM robots`，触发 `stream_registry_robot_id_fkey`。
附带缺陷：fixture 以 robot 行 id 记录「本测试创建」，而 `test_missing_robot_is_not_created` 会删除并重建同一
vehicle_id 的机器人（行 id 变化），旧逻辑会把重建出的机器人泄漏到共享库。

## 2. 修复（`79b6d47`，diff：`g0/fix-002-teardown.diff`）

- 清理放入 `try/finally`；按 **vehicle_id** 记录归属。
- 只删除本工具的两条流（`stream_id ∈ {firebot-vehicle-02-roof_rgb, firebot-vehicle-02-roof_thermal}` **且** `robot_id = 002 机器人`）→ `flush()` 保证 DELETE 先落库 → 再删除**本测试创建的**机器人 → `flush()/commit()`。
- teardown 末尾断言流已清空、本测试创建的机器人已删除。
- 未关闭外键、未跳过测试、未触碰其他车辆或其他流。

## 3. DEMO_PARKING 重复键日志

来源 `apps/api/tests/test_integration_hardening.py::test_commit_failure_does_not_publish_realtime_success`：
该用例**故意**插入重复 `Site(code="DEMO_PARKING")`，`pytest.raises(IntegrityError)` 断言提交失败时不发布实时事件。
PostgreSQL 服务端日志中的 `sites_code_key` 违约是**预期冲突测试**的副产物，不是失败。未修改 seed、未屏蔽约束。

## 4. 门禁结果（本地，隔离测试库 `firebot_wfhr01` @ fb-test-pg:5432，Linux 容器 python 3.12）

| 门禁 | 命令 | 结果 | 日志 |
|---|---|---|---|
| 002 专项 + 001 + generic 流登记 | pytest 3 文件 | **20 passed** | 会话记录 |
| ruff check / ruff format --check | `apps/api services scripts` | PASS | `g0/backend-ci-local.log` |
| mypy | `apps/api/app services/protocol.py` + `services/*/main.py` | PASS | 同上 |
| 迁移清单 / 迁移矩阵 | `check_migration_manifest.py` / `test_migration_matrix.py` | PASS | 同上 |
| alembic upgrade head + seed | — | PASS | 同上 |
| 后端全量（CI 同集合） | `pytest apps/api/tests services/protocol-tester/tests scripts/test_secret_redaction.py deploy/u-dao/r001-independent/tests` | **975 passed / 3 skipped / 0 failed / 0 error** | 同上 |
| downgrade base → upgrade head → seed | — | PASS | 同上 |
| protocol drift + protocol-tester | `check_protocol_drift.py` / `pytest services/protocol-tester/tests` | PASS | `g0/protocol.log` |
| 前端 lint / format:check / typecheck | npm | PASS | `g0/frontend-gates.log` |
| 前端单测 | vitest | **399 passed / 45 files** | 同上 |
| build | vue-tsc + vite | PASS | 同上 |
| gitleaks 8.24.2（.gitleaks.toml，redact=100） | 分支临时克隆 | **508 commits，no leaks** | `g0/security.log` |
| trivy 0.59.1 fs CRITICAL --ignore-unfixed | 分支临时克隆 | **exit 0** | `g0/trivy.log` |
| Playwright 全量 E2E（测试栈 18080） | 首轮 | 35 passed / 1 failed / 3 skipped | `g0/e2e-full.log` |
| Playwright 全量 E2E | 修复后 | **36 passed / 3 skipped / 0 failed** | `g0/e2e-full-rerun.log` |

### 4.1 E2E 首轮失败的根因与修复（`0caf0a1`）

`baseline.spec.ts › stop patrol…`：trace 取证 `POST /tasks/patrol-plan → 409 PATROL_START_REQUIRES_WAITING_AREA`（×22 次重试）。
上一轮全量 E2E 中 `patrol report` 用例跑完整巡检后，SIM 机器人停在路线终点；下一轮第一个用例 `stop patrol`
只在 `finally` 中送回等待区、**setup 未建立前置条件**。修复：setup 先执行与 patrol report 用例相同的
DAY06-A2 fixture（真实 `return-dock` 任务送回等待区）。**服务端门禁不放宽**。单跑与全量均通过。

## 5. 结论

| 任务 | 状态 |
|---|---|
| CI backend 失败根因修复 | **PASS**（本地复现 → 修复 → 本地全量通过） |
| DEMO_PARKING 日志调查 | **PASS**（预期冲突测试，未修改） |
| 本地全部门禁 | **PASS** |
| GitHub 新 CI | **NOT_RUN**（未获推送授权；本地通过 ≠ 远端 CI 通过） |

提交：`79b6d47`（测试清理修复）、`0caf0a1`（E2E 前置条件）。

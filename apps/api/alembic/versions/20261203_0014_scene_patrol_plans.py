"""WEB-FIRST G3 0014：V2.1 场景巡检计划（scene_patrol_plans，只加不改）。

- 独立于旧版 patrol_plans（Trajectory / MapVersion / PatrolSchedule）；旧表、旧接口、旧数据不变。
- 计划只引用 PUBLISHED 场景，并在保存时冻结身份：scene_id / scene_version(revision) / scene_digest /
  nav_map_code / nav_map_checksum / route 快照（航点顺序、停靠属性、闭合、走廊）——地图后续更新
  不会静默改变已保存计划的路线。
- execution_mode 恒 'PREVIEW_ONLY'（CHECK 约束兜底）；status 只有 DRAFT / PAUSED / ARCHIVED，
  没有任何「执行中/启用」状态，不建调度器、不建 occurrence、不连任务表。
- downgrade 删除新表：表中只存放预演计划（无执行副作用），降级会丢失这些草稿——
  降级前存在数据时拒绝静默降级（与 0010 同一原则），需显式导出/清空后再降级。
- 不回填历史数据；不执行生产迁移。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

JSON_T = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

revision = "20261203_0014"
down_revision = "20261127_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "scene_patrol_plans",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("plan_code", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("site_id", sa.String(36), sa.ForeignKey("sites.id"), nullable=False),
        sa.Column("robot_id", sa.String(36), sa.ForeignKey("robots.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("map_versions.id"), nullable=False),
        sa.Column("scene_version", sa.Integer(), nullable=False),
        sa.Column("scene_digest", sa.String(64), nullable=False),
        sa.Column("nav_map_code", sa.String(64), nullable=False),
        sa.Column("nav_map_checksum", sa.String(128), nullable=False),
        sa.Column("route_id", sa.String(36), nullable=False),
        sa.Column("route_code_snapshot", sa.String(64), nullable=False),
        sa.Column("route_snapshot_json", JSON_T, nullable=False),
        sa.Column("waypoint_actions_json", JSON_T, nullable=False),
        sa.Column("schedule_json", JSON_T, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="DRAFT"),
        sa.Column("execution_mode", sa.String(24), nullable=False, server_default="PREVIEW_ONLY"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("updated_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('DRAFT','PAUSED','ARCHIVED')", name="ck_scene_patrol_plan_status"
        ),
        sa.CheckConstraint(
            "execution_mode = 'PREVIEW_ONLY'", name="ck_scene_patrol_plan_preview_only"
        ),
        sa.CheckConstraint("revision >= 1", name="ck_scene_patrol_plan_revision"),
        sa.CheckConstraint("scene_version >= 1", name="ck_scene_patrol_plan_scene_version"),
        sa.CheckConstraint("length(scene_digest) = 64", name="ck_scene_patrol_plan_digest"),
    )
    op.create_index("ix_scene_patrol_plans_site_id", "scene_patrol_plans", ["site_id"])
    op.create_index("ix_scene_patrol_plans_robot_id", "scene_patrol_plans", ["robot_id"])
    op.create_index("ix_scene_patrol_plans_scene_id", "scene_patrol_plans", ["scene_id"])
    # 同一车辆下计划名唯一（不区分大小写；归档计划不占用名称）
    op.create_index(
        "uq_scene_patrol_plans_robot_name",
        "scene_patrol_plans",
        ["robot_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("status <> 'ARCHIVED'"),
        sqlite_where=sa.text("status <> 'ARCHIVED'"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    count = bind.execute(sa.text("SELECT count(*) FROM scene_patrol_plans")).scalar() or 0
    if count:
        raise RuntimeError(
            f"scene_patrol_plans 仍有 {count} 条 V2 巡检计划草稿；拒绝静默降级（会丢失草稿）。"
            "请先导出并清空后再降级。"
        )
    op.drop_index("uq_scene_patrol_plans_robot_name", table_name="scene_patrol_plans")
    op.drop_index("ix_scene_patrol_plans_scene_id", table_name="scene_patrol_plans")
    op.drop_index("ix_scene_patrol_plans_robot_id", table_name="scene_patrol_plans")
    op.drop_index("ix_scene_patrol_plans_site_id", table_name="scene_patrol_plans")
    op.drop_table("scene_patrol_plans")

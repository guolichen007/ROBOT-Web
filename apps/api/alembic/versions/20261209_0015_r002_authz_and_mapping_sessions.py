"""Firebot R002 B1 0015：权限覆盖/数据范围、独立建图会话与历史冻结归属。

- 新增 user_permission_overrides / user_site_scopes / user_vehicle_scopes；
  users 增加 scope_mode ('ASSIGNED'|'GLOBAL') 与可选人员展示字段。
- 新增 robot_config_snapshots / mapping_sessions（含 (robot_id, entry_event_id) 唯一、
  frame_instance_id 唯一、PostgreSQL 每车至多一个非终态部分唯一索引）。
- maps 增加 mapping_session_id (UNIQUE) / source_map_code / robot_id，保留 uq_map_site_code。
- robots 增加 current_mapping_session_id / context_revision。
- tasks / fire_events 增加 site_id_snapshot / mapping_session_id_snapshot / attribution_state
  （旧数据默认 LEGACY_UNRESOLVED，绝不静默归属 R001）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

JSON_T = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

revision = "20261209_0015"
down_revision = "20261203_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. User extensions
    op.add_column(
        "users",
        sa.Column("scope_mode", sa.String(16), nullable=False, server_default="ASSIGNED"),
    )
    op.add_column("users", sa.Column("employee_code", sa.String(64), nullable=True))
    op.add_column("users", sa.Column("department_label", sa.String(128), nullable=True))
    op.add_column("users", sa.Column("contact", sa.String(128), nullable=True))
    op.create_check_constraint(
        "ck_users_scope_mode",
        "users",
        "scope_mode IN ('ASSIGNED', 'GLOBAL')",
    )

    # 2. User permission overrides & explicit data scopes
    op.create_table(
        "user_permission_overrides",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "permission_id",
            sa.String(36),
            sa.ForeignKey("permissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("effect", sa.String(8), nullable=False),
        sa.Column(
            "updated_by",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("user_id", "permission_id", name="uq_user_permission_override"),
        sa.CheckConstraint("effect IN ('ALLOW', 'DENY')", name="ck_user_perm_override_effect"),
    )
    op.create_index(
        "ix_user_permission_overrides_user_id", "user_permission_overrides", ["user_id"]
    )
    op.create_index(
        "ix_user_permission_overrides_permission_id",
        "user_permission_overrides",
        ["permission_id"],
    )

    op.create_table(
        "user_site_scopes",
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "site_id",
            sa.String(36),
            sa.ForeignKey("sites.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "user_vehicle_scopes",
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "robot_id",
            sa.String(36),
            sa.ForeignKey("robots.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    # 3. RobotConfigSnapshot & MappingSession
    op.create_table(
        "robot_config_snapshots",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "robot_id",
            sa.String(36),
            sa.ForeignKey("robots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "vehicle_template_version",
            sa.String(64),
            nullable=False,
            server_default="firebot_ros1_standard_v1",
        ),
        sa.Column("config_sha256", sa.String(64), nullable=False),
        sa.Column("config_json", JSON_T, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "created_by",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_robot_config_snapshots_robot_id", "robot_config_snapshots", ["robot_id"])
    op.create_index(
        "ix_robot_config_snapshots_config_sha256", "robot_config_snapshots", ["config_sha256"]
    )

    op.create_table(
        "mapping_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "robot_id",
            sa.String(36),
            sa.ForeignKey("robots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("site_id", sa.String(36), sa.ForeignKey("sites.id"), nullable=False),
        sa.Column("boot_id", sa.String(64), nullable=False),
        sa.Column("entry_event_id", sa.String(128), nullable=False),
        sa.Column("frame_instance_id", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "config_snapshot_id",
            sa.String(36),
            sa.ForeignKey("robot_config_snapshots.id"),
            nullable=True,
        ),
        sa.Column("status", sa.String(24), nullable=False, server_default="CREATED"),
        sa.Column("session_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("manifest_sha256", sa.String(64), nullable=True),
        sa.Column("manifest_json", JSON_T, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("request_digest", sa.String(64), nullable=True),
        sa.Column(
            "validation_diagnostics_json",
            JSON_T,
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "created_by",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("sealed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("validated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("close_reason", sa.String(255), nullable=True),
        sa.UniqueConstraint("robot_id", "entry_event_id", name="uq_mapping_session_robot_entry"),
        sa.CheckConstraint(
            "status IN ('CREATED','CAPTURING','SEALED','UPLOADING','INGESTED',"
            "'VALIDATING','VALIDATED','REJECTED','ABORTED','CLOSED')",
            name="ck_mapping_sessions_status",
        ),
    )
    op.create_index("ix_mapping_sessions_robot_id", "mapping_sessions", ["robot_id"])
    op.create_index("ix_mapping_sessions_site_id", "mapping_sessions", ["site_id"])
    op.create_index(
        "uq_mapping_sessions_one_active_per_robot",
        "mapping_sessions",
        ["robot_id"],
        unique=True,
        postgresql_where=sa.text("status NOT IN ('REJECTED','ABORTED','CLOSED')"),
    )

    # 4. Map independent session identity columns
    op.add_column("maps", sa.Column("mapping_session_id", sa.String(36), nullable=True))
    op.add_column("maps", sa.Column("source_map_code", sa.String(64), nullable=True))
    op.add_column("maps", sa.Column("robot_id", sa.String(36), nullable=True))
    op.create_unique_constraint("uq_maps_mapping_session_id", "maps", ["mapping_session_id"])
    op.create_foreign_key(
        "fk_maps_mapping_session_id", "maps", "mapping_sessions", ["mapping_session_id"], ["id"]
    )
    op.create_foreign_key("fk_maps_robot_id", "maps", "robots", ["robot_id"], ["id"])
    op.create_index("ix_maps_robot_id", "maps", ["robot_id"])

    # 5. Robot context pointer & revision
    op.add_column(
        "robots", sa.Column("current_mapping_session_id", sa.String(36), nullable=True)
    )
    op.add_column(
        "robots",
        sa.Column("context_revision", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.create_foreign_key(
        "fk_robots_current_mapping_session_id",
        "robots",
        "mapping_sessions",
        ["current_mapping_session_id"],
        ["id"],
    )

    # 6. Frozen historical attribution on tasks & fire_events
    op.add_column("tasks", sa.Column("site_id_snapshot", sa.String(36), nullable=True))
    op.add_column(
        "tasks", sa.Column("mapping_session_id_snapshot", sa.String(36), nullable=True)
    )
    op.add_column(
        "tasks",
        sa.Column(
            "attribution_state",
            sa.String(24),
            nullable=False,
            server_default="LEGACY_UNRESOLVED",
        ),
    )
    op.create_foreign_key("fk_tasks_site_id_snapshot", "tasks", "sites", ["site_id_snapshot"], ["id"])
    op.create_foreign_key(
        "fk_tasks_mapping_session_id_snapshot",
        "tasks",
        "mapping_sessions",
        ["mapping_session_id_snapshot"],
        ["id"],
    )
    op.create_index("ix_tasks_site_id_snapshot", "tasks", ["site_id_snapshot"])
    op.create_index(
        "ix_tasks_mapping_session_id_snapshot", "tasks", ["mapping_session_id_snapshot"]
    )

    op.add_column("fire_events", sa.Column("site_id_snapshot", sa.String(36), nullable=True))
    op.add_column(
        "fire_events", sa.Column("mapping_session_id_snapshot", sa.String(36), nullable=True)
    )
    op.add_column(
        "fire_events",
        sa.Column(
            "attribution_state",
            sa.String(24),
            nullable=False,
            server_default="LEGACY_UNRESOLVED",
        ),
    )
    op.create_foreign_key(
        "fk_fire_events_site_id_snapshot", "fire_events", "sites", ["site_id_snapshot"], ["id"]
    )
    op.create_foreign_key(
        "fk_fire_events_mapping_session_id_snapshot",
        "fire_events",
        "mapping_sessions",
        ["mapping_session_id_snapshot"],
        ["id"],
    )
    op.create_index("ix_fire_events_site_id_snapshot", "fire_events", ["site_id_snapshot"])
    op.create_index(
        "ix_fire_events_mapping_session_id_snapshot",
        "fire_events",
        ["mapping_session_id_snapshot"],
    )


def downgrade() -> None:
    # Conservative: refuse silent downgrade that would widen permissions or drop session lineage.
    raise RuntimeError(
        "Refusing automatic downgrade of 20261209_0015 (authz isolation & mapping session lineage)."
    )

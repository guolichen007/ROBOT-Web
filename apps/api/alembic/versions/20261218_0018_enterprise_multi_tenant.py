"""Firebot 0018：企业多租户管理（enterprises、enterprise_robots）、用户企业邮箱登录字段及企业管理员角色。"""

from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261218_0018"
down_revision = "20261217_0017"
branch_labels = None
depends_on = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "enterprises",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ACTIVE"),
        sa.Column("email_domains_json", _json_type(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("contact_name", sa.String(length=64), nullable=True),
        sa.Column("contact_email", sa.String(length=128), nullable=True),
        sa.Column("contact_phone", sa.String(length=64), nullable=True),
        sa.Column("max_robots", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("max_users", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(length=36), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('ACTIVE', 'SUSPENDED')", name="ck_enterprises_status"),
        sa.CheckConstraint("max_robots >= 0 AND max_users >= 0", name="ck_enterprises_quotas"),
    )
    op.create_index("ix_enterprises_code", "enterprises", ["code"], unique=True)

    op.create_table(
        "enterprise_robots",
        sa.Column("enterprise_id", sa.String(length=36), sa.ForeignKey("enterprises.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("robot_id", sa.String(length=36), sa.ForeignKey("robots.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("assigned_by", sa.String(length=36), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("robot_id", name="uq_enterprise_robots_robot_id"),
    )
    op.create_index("ix_enterprise_robots_enterprise_id", "enterprise_robots", ["enterprise_id"], unique=False)

    op.add_column("users", sa.Column("email", sa.String(length=128), nullable=True))
    op.add_column("users", sa.Column("enterprise_id", sa.String(length=36), nullable=True))
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_enterprise_id", "users", ["enterprise_id"], unique=False)
    op.create_foreign_key(
        "fk_users_enterprise_id",
        "users",
        "enterprises",
        ["enterprise_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # 幂等写入新增企业权限与 enterprise_admin 角色（保障旧库升级后立即可用）
    conn = op.get_bind()
    new_perms = {
        "page.enterprises": "企业管理页面",
        "enterprise.manage": "管理企业与车辆配额",
    }
    perm_ids: dict[str, str] = {}
    for code, name in new_perms.items():
        pid = conn.execute(sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": code}).scalar()
        if not pid:
            pid = str(uuid4())
            conn.execute(
                sa.text("INSERT INTO permissions (id, code, name) VALUES (:id, :c, :n)"),
                {"id": pid, "c": code, "n": name},
            )
        perm_ids[code] = str(pid)

    # 给现有 super_admin / administrator 授予新企业管理权限
    for rcode in ("super_admin", "administrator"):
        rid = conn.execute(sa.text("SELECT id FROM roles WHERE code = :c"), {"c": rcode}).scalar()
        if not rid:
            continue
        for pid in perm_ids.values():
            exists = conn.execute(
                sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
                {"r": rid, "p": pid},
            ).first()
            if not exists:
                conn.execute(
                    sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                    {"r": rid, "p": pid},
                )

    # 创建 enterprise_admin 角色并授予企业级权限集合
    ent_role_id = conn.execute(
        sa.text("SELECT id FROM roles WHERE code = 'enterprise_admin'")
    ).scalar()
    if not ent_role_id:
        ent_role_id = str(uuid4())
        conn.execute(
            sa.text("INSERT INTO roles (id, code, name) VALUES (:id, 'enterprise_admin', '企业管理员')"),
            {"id": ent_role_id},
        )
    ent_admin_grants = (
        "page.monitor",
        "page.robots",
        "page.tasks",
        "page.patrol",
        "page.alarms",
        "page.maps",
        "page.parking",
        "page.history",
        "page.audit",
        "page.users",
        "robot.read",
        "robot.telemetry.read",
        "robot.location.read",
        "fleet.telemetry.read",
        "media.live.read",
        "media.thermal.read",
        "robot.control.manual",
        "robot.control.stop",
        "robot.control.estop",
        "robot.control.reset_estop",
        "robot.control.task",
        "robot.control.device",
        "robot.control.voice",
        "task.read",
        "patrol.create",
        "patrol.report.read",
        "patrol.report.export",
        "extinguish.create",
        "alarm.read",
        "alarm.ack",
        "alarm.confirm",
        "alarm.dismiss",
        "alarm.resolve",
        "map.read",
        "history.read",
        "audit.read",
        "user.manage",
        "role.manage",
        "permission.assign",
        "scope.manage",
    )
    for pcode in ent_admin_grants:
        pid = conn.execute(sa.text("SELECT id FROM permissions WHERE code = :c"), {"c": pcode}).scalar()
        if not pid:
            continue
        exists = conn.execute(
            sa.text("SELECT 1 FROM role_permissions WHERE role_id = :r AND permission_id = :p"),
            {"r": ent_role_id, "p": pid},
        ).first()
        if not exists:
            conn.execute(
                sa.text("INSERT INTO role_permissions (role_id, permission_id) VALUES (:r, :p)"),
                {"r": ent_role_id, "p": pid},
            )


def downgrade() -> None:
    raise RuntimeError("Refusing automatic downgrade of 20261218_0018 (enterprise multi-tenant).")

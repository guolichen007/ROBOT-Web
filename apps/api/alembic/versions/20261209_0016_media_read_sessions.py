"""Firebot R002 R2 0016：MediaMTX v1.18.2 持久逐会话媒体读登记表 media_read_sessions。"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261209_0016"
down_revision = "20261209_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "media_read_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("media_instance_id", sa.String(64), nullable=False, server_default="default"),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("protocol", sa.String(24), nullable=False, server_default="webrtc"),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("authz_revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "robot_id",
            sa.String(36),
            sa.ForeignKey("robots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stream_id", sa.String(96), nullable=False),
        sa.Column("camera", sa.String(32), nullable=False),
        sa.Column("ticket_jti", sa.String(64), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="ACTIVE"),
        sa.Column("reason", sa.String(255), nullable=True),
        sa.Column("kick_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "authorized_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "last_checked_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "media_instance_id", "session_id", name="uq_media_read_instance_session"
        ),
        sa.CheckConstraint(
            "state IN ('PENDING','ACTIVE','REVOKE_PENDING','CLOSED','UNKNOWN')",
            name="ck_media_read_sessions_state",
        ),
    )
    op.create_index(
        "ix_media_read_sessions_instance", "media_read_sessions", ["media_instance_id"]
    )
    op.create_index("ix_media_read_sessions_session_id", "media_read_sessions", ["session_id"])
    op.create_index("ix_media_read_sessions_user_id", "media_read_sessions", ["user_id"])
    op.create_index("ix_media_read_sessions_robot_id", "media_read_sessions", ["robot_id"])
    op.create_index("ix_media_read_sessions_stream_id", "media_read_sessions", ["stream_id"])
    op.create_index("ix_media_read_sessions_state", "media_read_sessions", ["state"])


def downgrade() -> None:
    raise RuntimeError("Refusing automatic downgrade of 20261209_0016 (media_read_sessions).")

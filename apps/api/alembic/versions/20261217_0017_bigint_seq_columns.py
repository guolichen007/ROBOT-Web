"""Firebot R002 0017：telemetry_samples / sensor_samples / scene_load_receipts / manual_control_sessions 的 seq 升级为 BIGINT，支持毫秒级单调序号。"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261217_0017"
down_revision = "20261209_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "telemetry_samples",
        "seq",
        type_=sa.BigInteger(),
        existing_type=sa.Integer(),
        existing_nullable=False,
    )
    op.alter_column(
        "sensor_samples",
        "seq",
        type_=sa.BigInteger(),
        existing_type=sa.Integer(),
        existing_nullable=False,
    )
    op.alter_column(
        "scene_load_receipts",
        "seq",
        type_=sa.BigInteger(),
        existing_type=sa.Integer(),
        existing_nullable=False,
    )
    op.alter_column(
        "manual_control_sessions",
        "last_seq",
        type_=sa.BigInteger(),
        existing_type=sa.Integer(),
        existing_nullable=False,
    )


def downgrade() -> None:
    raise RuntimeError("Refusing automatic downgrade of 20261217_0017 (bigint seq columns).")

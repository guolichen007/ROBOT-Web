"""WEB-R2 0013：真实 corp 底图展示层与车辆首页场景绑定（只加不改）。

- scene_display_layers：同一 scene/navmap 版本的展示资产（OPERATIONAL 运营图 / RAW 原始栅格图）。
  服务器在导入时完整解码并逐像素对拍导航栅格（运营图 = 三值分类的一一配色；原始图 = 灰度逐值相等），
  资产 sha256 落库；展示层不是导航资产，不参与 scene_digest，不改变原始 PGM/YAML。
  已发布/归档版本的展示层只增不改（触发器拒绝 UPDATE/DELETE 与替换）。
- robot_console_scenes：车辆首页显示哪个 V2 场景（服务器登记、有审计；草稿只能作为“草稿预览”显示）。
  绑定只决定显示，不是加载、不是任务准入、不是运动授权。
- 不涉及任何下行；不回填历史数据；不执行生产迁移。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

JSON_T = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

revision = "20261127_0013"
down_revision = "20261127_0012"
branch_labels = None
depends_on = None

LAYER_FN = """
CREATE OR REPLACE FUNCTION scene_display_layer_immutable() RETURNS trigger AS $$
DECLARE
  st varchar(16);
BEGIN
  SELECT status INTO st FROM map_versions
    WHERE id = COALESCE(NEW.map_version_id, OLD.map_version_id);
  -- parent already gone = whole-version cascade delete: allowed
  IF TG_OP <> 'INSERT' AND st IS NOT NULL AND st <> 'DRAFT' THEN
    RAISE EXCEPTION 'SCENE_PUBLISHED_IMMUTABLE: % on scene_display_layers of % version',
      TG_OP, st USING ERRCODE = 'P0001';
  END IF;
  RETURN COALESCE(NEW, OLD);
END $$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "scene_display_layers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "map_version_id",
            sa.String(36),
            sa.ForeignKey("map_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("asset_id", sa.String(36), sa.ForeignKey("assets.id"), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("width_px", sa.Integer(), nullable=False),
        sa.Column("height_px", sa.Integer(), nullable=False),
        sa.Column("nav_image_sha256", sa.String(64), nullable=False),
        sa.Column("palette_json", JSON_T, nullable=False),
        sa.Column("class_counts_json", JSON_T, nullable=False),
        sa.Column("source_note", sa.String(255), nullable=True),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("map_version_id", "kind", name="uq_scene_display_layers_kind"),
        sa.CheckConstraint("kind IN ('OPERATIONAL','RAW')", name="ck_scene_display_layers_kind"),
        sa.CheckConstraint("width_px >= 1 AND height_px >= 1", name="ck_scene_display_layers_dims"),
    )
    op.create_table(
        "robot_console_scenes",
        sa.Column(
            "robot_id",
            sa.String(36),
            sa.ForeignKey("robots.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "map_version_id",
            sa.String(36),
            sa.ForeignKey("map_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("bound_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("bound_at", sa.DateTime(timezone=True), nullable=False),
    )
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(LAYER_FN)
        op.execute(
            "CREATE TRIGGER trg_scene_display_layers_immutable "
            "BEFORE UPDATE OR DELETE ON scene_display_layers "
            "FOR EACH ROW EXECUTE FUNCTION scene_display_layer_immutable()"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS trg_scene_display_layers_immutable ON scene_display_layers"
        )
        op.execute("DROP FUNCTION IF EXISTS scene_display_layer_immutable()")
    op.drop_table("robot_console_scenes")
    op.drop_table("scene_display_layers")

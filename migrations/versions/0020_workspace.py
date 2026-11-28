"""Obsidian Workspace 2.0: saved views, without modifying existing records."""
import sqlalchemy as sa
from alembic import op

revision = "0020_workspace"
down_revision = "0019_commerce"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("workspace_views",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("operator_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("filters_json", sa.String(1000), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("guild_id", "operator_id", "title", name="uq_workspace_view_title"))
    op.create_index("ix_workspace_views_owner", "workspace_views", ["guild_id", "operator_id"])


def downgrade():
    raise RuntimeError("0020: restore a verified pre-upgrade backup instead of discarding saved views")

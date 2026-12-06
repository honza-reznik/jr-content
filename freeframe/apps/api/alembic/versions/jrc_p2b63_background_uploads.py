"""Deduplicate background video starts from Brightbean."""

import sqlalchemy as sa
from alembic import op

revision = "jrc_p2b63_background_uploads"
down_revision = "jrc_p2b51_pending_assets"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "jrc_background_uploads",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("job_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "version_id",
            sa.Uuid(),
            sa.ForeignKey("asset_versions.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_jrc_background_uploads_version_id", "jrc_background_uploads", ["version_id"]
    )
    op.create_index(
        "ix_jrc_background_uploads_created_at", "jrc_background_uploads", ["created_at"]
    )


def downgrade():
    op.drop_table("jrc_background_uploads")

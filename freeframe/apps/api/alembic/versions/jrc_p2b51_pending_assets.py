"""Keep videos of unfinished JR Content private until creation is confirmed."""

from alembic import op
import sqlalchemy as sa

revision = "jrc_p2b51_pending_assets"
down_revision = "jrc_p1b17_pending_transcodes"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "assets",
        sa.Column("jrc_pending_creation", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    op.drop_column("assets", "jrc_pending_creation")

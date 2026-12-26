"""Add last activity timestamps for site and bot users."""

from alembic import op
import sqlalchemy as sa

revision = "0019_user_activity_timestamps"
down_revision = "0018_admin_dashboard_preferences"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "web_accounts",
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade():
    op.drop_column("web_accounts", "last_activity_at")
    op.drop_column("users", "last_activity_at")

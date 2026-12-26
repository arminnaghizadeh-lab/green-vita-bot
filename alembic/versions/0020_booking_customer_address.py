"""Add optional customer address to online bookings."""

from alembic import op
import sqlalchemy as sa

revision = "0020_booking_customer_address"
down_revision = "0019_user_activity_timestamps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bookings",
        sa.Column("customer_address", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("bookings", "customer_address")

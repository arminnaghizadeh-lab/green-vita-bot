"""Preserve old booking tracking codes during normalization."""

from alembic import op
import sqlalchemy as sa

revision = "0029_booking_legacy_code"
down_revision = "0028_person_contact_phones"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bookings",
        sa.Column("legacy_tracking_code", sa.String(32), nullable=True),
    )
    op.create_index(
        "ix_bookings_legacy_tracking_code",
        "bookings",
        ["legacy_tracking_code"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_bookings_legacy_tracking_code",
        table_name="bookings",
    )
    op.drop_column("bookings", "legacy_tracking_code")

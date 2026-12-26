"""Add delivery and edit timestamps to support chat messages."""

from alembic import op
import sqlalchemy as sa


revision = "0032_chat_msg_receipts"
down_revision = "0031_support_chat_guest_token"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "support_chat_messages",
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "support_chat_messages",
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Existing messages were already delivered; preserve previous read states.
    op.execute(
        """
        UPDATE support_chat_messages
        SET delivered_at = COALESCE(read_at, created_at)
        WHERE delivered_at IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("support_chat_messages", "edited_at")
    op.drop_column("support_chat_messages", "delivered_at")

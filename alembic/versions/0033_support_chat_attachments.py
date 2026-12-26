"""Add multiple image attachments to support chat messages."""

from alembic import op
import sqlalchemy as sa


revision = "0033_support_chat_attachments"
down_revision = "0032_chat_msg_receipts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "support_chat_attachments",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "message_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "support_chat_messages.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("attachment_path", sa.String(500), nullable=False),
        sa.Column("attachment_mime", sa.String(120), nullable=False),
        sa.Column("attachment_size", sa.BigInteger(), nullable=False),
        sa.Column(
            "sort_order",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.UniqueConstraint(
            "message_id",
            "sort_order",
            name="uq_support_chat_attachments_message_order",
        ),
    )
    op.create_index(
        "ix_support_chat_attachments_message_id",
        "support_chat_attachments",
        ["message_id"],
    )


def downgrade():
    op.drop_index(
        "ix_support_chat_attachments_message_id",
        table_name="support_chat_attachments",
    )
    op.drop_table("support_chat_attachments")

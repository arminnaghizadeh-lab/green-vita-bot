"""Add secure visitor token fields to support chat conversations."""

from alembic import op
import sqlalchemy as sa

revision = "0031_support_chat_guest_token"
down_revision = "0030_support_chat"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "support_chat_conversations",
        sa.Column("visitor_token_hash", sa.String(64), nullable=True),
    )
    op.add_column(
        "support_chat_conversations",
        sa.Column(
            "visitor_token_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.create_index(
        "uq_support_chat_conversations_visitor_token_hash",
        "support_chat_conversations",
        ["visitor_token_hash"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_support_chat_conversations_visitor_token_hash",
        table_name="support_chat_conversations",
    )
    op.drop_column(
        "support_chat_conversations",
        "visitor_token_expires_at",
    )
    op.drop_column(
        "support_chat_conversations",
        "visitor_token_hash",
    )

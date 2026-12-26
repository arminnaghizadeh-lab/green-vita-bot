"""Create independent website support chat tables."""

from alembic import op
import sqlalchemy as sa


revision = "0030_support_chat"
down_revision = "0029_booking_legacy_code"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "support_chat_customers",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("first_name", sa.String(80), nullable=False),
        sa.Column("last_name", sa.String(100), nullable=False),
        sa.Column("phone", sa.String(32), nullable=False),
        sa.Column("phone_normalized", sa.String(20), nullable=False),
        sa.Column(
            "is_blocked",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )

    op.create_index(
        "ix_support_chat_customers_phone",
        "support_chat_customers",
        ["phone"],
    )
    op.create_index(
        "ix_support_chat_customers_phone_normalized",
        "support_chat_customers",
        ["phone_normalized"],
    )

    op.create_table(
        "support_chat_conversations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "customer_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "support_chat_customers.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(20),
            server_default=sa.text("'open'"),
            nullable=False,
        ),
        sa.Column(
            "admin_unread_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "customer_unread_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "last_message_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('open', 'closed')",
            name="ck_support_chat_conversations_status",
        ),
        sa.CheckConstraint(
            "admin_unread_count >= 0 AND customer_unread_count >= 0",
            name="ck_support_chat_conversations_unread_counts",
        ),
    )

    op.create_index(
        "ix_support_chat_conversations_customer_id",
        "support_chat_conversations",
        ["customer_id"],
    )
    op.create_index(
        "ix_support_chat_conversations_customer_status",
        "support_chat_conversations",
        ["customer_id", "status"],
    )
    op.create_index(
        "ix_support_chat_conversations_last_message",
        "support_chat_conversations",
        ["last_message_at"],
    )

    op.create_table(
        "support_chat_messages",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "conversation_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "support_chat_conversations.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("sender_type", sa.String(16), nullable=False),
        sa.Column(
            "message_type",
            sa.String(16),
            server_default=sa.text("'text'"),
            nullable=False,
        ),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("attachment_path", sa.String(500), nullable=True),
        sa.Column("attachment_mime", sa.String(120), nullable=True),
        sa.Column("attachment_size", sa.BigInteger(), nullable=True),
        sa.Column(
            "read_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sender_type IN ('customer', 'admin')",
            name="ck_support_chat_messages_sender",
        ),
        sa.CheckConstraint(
            "message_type IN ('text', 'image')",
            name="ck_support_chat_messages_type",
        ),
    )

    op.create_index(
        "ix_support_chat_messages_conversation_id",
        "support_chat_messages",
        ["conversation_id"],
    )
    op.create_index(
        "ix_support_chat_messages_conversation_created",
        "support_chat_messages",
        ["conversation_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("support_chat_messages")
    op.drop_table("support_chat_conversations")
    op.drop_table("support_chat_customers")

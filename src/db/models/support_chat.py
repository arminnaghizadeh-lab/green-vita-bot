from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.db.base import Base, TimestampMixin


class SupportChatCustomer(Base, TimestampMixin):
    """Website visitor registered for Green Vita support chat."""

    __tablename__ = "support_chat_customers"

    __table_args__ = (
        Index(
            "ix_support_chat_customers_phone",
            "phone",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    first_name: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )
    last_name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    phone: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )
    phone_normalized: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        index=True,
    )
    is_blocked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class SupportChatConversation(Base, TimestampMixin):
    """A support conversation belonging to a website visitor."""

    __tablename__ = "support_chat_conversations"

    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'closed')",
            name="ck_support_chat_conversations_status",
        ),
        CheckConstraint(
            "admin_unread_count >= 0 AND customer_unread_count >= 0",
            name="ck_support_chat_conversations_unread_counts",
        ),
        Index(
            "ix_support_chat_conversations_customer_status",
            "customer_id",
            "status",
        ),
        Index(
            "ix_support_chat_conversations_last_message",
            "last_message_at",
        ),
        Index(
            "uq_support_chat_conversations_visitor_token_hash",
            "visitor_token_hash",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    customer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "support_chat_customers.id",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default=text("'open'"),
    )
    admin_unread_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    customer_unread_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    visitor_token_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    visitor_token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class SupportChatMessage(Base, TimestampMixin):
    """A text or image message exchanged in a support conversation."""

    __tablename__ = "support_chat_messages"

    __table_args__ = (
        CheckConstraint(
            "sender_type IN ('customer', 'admin')",
            name="ck_support_chat_messages_sender",
        ),
        CheckConstraint(
            "message_type IN ('text', 'image')",
            name="ck_support_chat_messages_type",
        ),
        Index(
            "ix_support_chat_messages_conversation_created",
            "conversation_id",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    conversation_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "support_chat_conversations.id",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )
    sender_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )
    message_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text("'text'"),
    )
    body: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    attachment_path: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )
    attachment_mime: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )
    attachment_size: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    edited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    attachments: Mapped[list["SupportChatAttachment"]] = relationship(
        "SupportChatAttachment",
        back_populates="message",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="SupportChatAttachment.sort_order",
    )


class SupportChatAttachment(Base):
    """Image attachment belonging to a support chat message."""

    __tablename__ = "support_chat_attachments"

    __table_args__ = (
        UniqueConstraint(
            "message_id",
            "sort_order",
            name="uq_support_chat_attachments_message_order",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    message_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("support_chat_messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    attachment_path: Mapped[str] = mapped_column(
        String(500), nullable=False
    )
    attachment_mime: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    attachment_size: Mapped[int] = mapped_column(
        BigInteger, nullable=False
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    message: Mapped["SupportChatMessage"] = relationship(
        "SupportChatMessage",
        back_populates="attachments",
    )

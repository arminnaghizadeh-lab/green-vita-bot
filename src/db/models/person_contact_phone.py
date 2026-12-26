from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base


class PersonContactPhone(Base):
    __tablename__ = "person_contact_phones"

    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(customer_id, supplier_id, other_party_id) = 1",
            name="ck_person_contact_phone_one_owner",
        ),
        CheckConstraint(
            "length(btrim(label)) > 0",
            name="ck_person_contact_phone_label",
        ),
        CheckConstraint(
            "length(btrim(phone)) > 0",
            name="ck_person_contact_phone_value",
        ),
        Index("ix_person_contact_phones_customer", "customer_id"),
        Index("ix_person_contact_phones_supplier", "supplier_id"),
        Index("ix_person_contact_phones_other_party", "other_party_id"),
        Index(
            "uq_person_contact_customer_primary",
            "customer_id",
            unique=True,
            postgresql_where=text("customer_id IS NOT NULL AND is_primary"),
        ),
        Index(
            "uq_person_contact_supplier_primary",
            "supplier_id",
            unique=True,
            postgresql_where=text("supplier_id IS NOT NULL AND is_primary"),
        ),
        Index(
            "uq_person_contact_other_primary",
            "other_party_id",
            unique=True,
            postgresql_where=text("other_party_id IS NOT NULL AND is_primary"),
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )

    customer_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("inv_customers.id", ondelete="CASCADE"),
        nullable=True,
    )

    supplier_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("inventory_suppliers.id", ondelete="CASCADE"),
        nullable=True,
    )

    other_party_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("other_parties.id", ondelete="CASCADE"),
        nullable=True,
    )

    label: Mapped[str] = mapped_column(String(80), nullable=False)
    phone: Mapped[str] = mapped_column(String(40), nullable=False)
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

"""Central daily request-code reservations shared by all intake channels."""

from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base


class DailyRequestCode(Base):
    __tablename__ = "daily_request_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_date: Mapped[date] = mapped_column(Date, nullable=False)
    suffix: Mapped[str] = mapped_column(String(4), nullable=False)
    source: Mapped[str] = mapped_column(String(1), nullable=False)
    code: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "request_date",
            "suffix",
            name="uq_daily_request_codes_date_suffix",
        ),
        CheckConstraint(
            "source IN ('S', 'B', 'T', 'A')",
            name="ck_daily_request_codes_source",
        ),
        Index("ix_daily_request_codes_request_date", "request_date"),
    )

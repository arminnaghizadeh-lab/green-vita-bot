"""Shared daily request-code generator for Site, Bale and Telegram."""

import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.request_code import DailyRequestCode

TEHRAN = ZoneInfo("Asia/Tehran")
VALID_SOURCES = {"S", "B", "T", "A"}


async def generate_request_code(session: AsyncSession, source: str) -> str:
    """Reserve a random four-digit suffix, unique across all channels per day."""
    source = str(source).strip().upper()
    if source not in VALID_SOURCES:
        raise ValueError("Invalid request-code source. Use S, B, T or A.")

    request_date = datetime.now(TEHRAN).date()

    # Database uniqueness is the final concurrency guard.
    # A collision rolls back only this savepoint, not the outer transaction.
    for _ in range(512):
        suffix = f"{secrets.randbelow(10000):04d}"
        code = f"GV-{source}{request_date:%y%m%d}{suffix}"

        try:
            async with session.begin_nested():
                session.add(
                    DailyRequestCode(
                        request_date=request_date,
                        suffix=suffix,
                        source=source,
                        code=code,
                    )
                )
                await session.flush()
            return code
        except IntegrityError:
            continue

    raise RuntimeError(
        "Could not reserve a unique daily request code after 512 attempts."
    )

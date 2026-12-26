"""
Middlewares for the Telegram bot.

- LoggingMiddleware: هر آپدیت ورودی را لاگ می‌کند و خطاهای مدیریت‌نشده را می‌گیرد.
- DBSessionMiddleware: یک AsyncSession تازه به ازای هر آپدیت به هندلر تزریق می‌کند
  (این همان Dependency Injection ساده‌ای است که در aiogram معمول است).
"""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Update

from src.core.exceptions import GreenVitaError
from src.core.logging import get_logger
from src.db.session import AsyncSessionLocal
from src.repositories.user_repository import UserRepository

logger = get_logger("bot.middleware")


class LoggingMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        update_id = getattr(event, "update_id", None) if isinstance(event, Update) else None
        logger.info("update_received", update_id=update_id, event_type=type(event).__name__)

        # TEMPORARY DIAGNOSTIC:
        # Log the Telegram message shape so we can distinguish
        # text/contact/button updates without changing routing logic.
        try:
            if isinstance(event, Update) and event.message:
                msg = event.message
                logger.info(
                    "raw_message_trace",
                    update_id=update_id,
                    message_id=msg.message_id,
                    chat_id=msg.chat.id,
                    from_user_id=msg.from_user.id if msg.from_user else None,
                    text=msg.text,
                    contact_present=msg.contact is not None,
                    contact_user_id=msg.contact.user_id if msg.contact else None,
                    contact_phone=msg.contact.phone_number if msg.contact else None,
                    content_type=msg.content_type,
                )
        except Exception:
            logger.exception("raw_message_trace_failed")

        try:
            return await handler(event, data)
        except GreenVitaError as exc:
            logger.warning("handled_app_error", code=exc.code, message=exc.message)
            raise
        except Exception:
            logger.exception("unhandled_bot_error", update_id=update_id)
            raise


class DBSessionMiddleware(BaseMiddleware):
    """هر آپدیت یک AsyncSession جداگانه می‌گیرد تا هندلرها مستقیم به آن دسترسی داشته باشند."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with AsyncSessionLocal() as session:
            # Track actual Telegram messages and user interactions.
            if isinstance(event, Update):
                actor = None

                for field_name in (
                    "message",
                    "edited_message",
                    "callback_query",
                    "inline_query",
                    "chosen_inline_result",
                ):
                    update_part = getattr(event, field_name, None)
                    if update_part is not None:
                        actor = getattr(update_part, "from_user", None)
                        if actor is not None:
                            break

                if actor is not None:
                    user_repo = UserRepository(session)
                    user, _ = await user_repo.get_or_create(
                        telegram_id=actor.id,
                        username=actor.username,
                        first_name=actor.first_name,
                        last_name=actor.last_name,
                        language_code=actor.language_code,
                    )
                    user.last_activity_at = datetime.now(timezone.utc)

            data["session"] = session
            try:
                result = await handler(event, data)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise

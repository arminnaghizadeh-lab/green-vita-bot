import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import mimetypes
mimetypes.add_type("image/webp", ".webp")

from fastapi import FastAPI, Request
from sqlalchemy import func, select
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from src.admin.auth import SESSION_KEY
from src.admin.routers import account, accounting, auth, booking, dashboard, diagnosis_online, finance, inventory, purchase_management, public, push, smart_bio, support_chat, visits
from src.admin.routers import purchase_invoices
from src.invoices.router import api as invoices_api, page_router as invoices_page
from src.core.config import get_settings
from src.db.session import AsyncSessionLocal
from src.db.models.booking import BookingTimeSlot
from src.db.models.web_account import WebAccount
from src.services.booking_slots import generate_slots_for_range

app = FastAPI(
    title="Green Vita Admin",
    docs_url=None,
    redoc_url=None,
)

settings = get_settings()

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.admin_session_secret or settings.secret_key,
)


_activity_logger = logging.getLogger("green-vita-admin.activity")

_ACTIVITY_IGNORED_PATHS = {
    "/health",
    "/sw.js",
    "/favicon.ico",
    "/account/api/me",
}


@app.middleware("http")
async def track_web_account_activity(request: Request, call_next):
    # SessionMiddleware is inside this middleware. The session is available
    # after call_next has processed the request.
    response = await call_next(request)

    path = request.url.path
    if path in _ACTIVITY_IGNORED_PATHS or path.startswith("/static/"):
        return response

    session_data = request.scope.get("session")
    if not isinstance(session_data, dict):
        return response

    try:
        account_id = int(session_data.get("web_account_id") or 0)
    except (TypeError, ValueError):
        account_id = 0

    if account_id <= 0:
        return response

    try:
        async with AsyncSessionLocal() as db:
            account = await db.get(WebAccount, account_id)
            if account is not None and account.is_active:
                account.last_activity_at = datetime.now(timezone.utc)
                await db.commit()
    except Exception:
        # Activity tracking must never make a normal website request fail.
        _activity_logger.exception(
            "Could not update website user activity; account_id=%s",
            account_id,
        )

    return response


app.mount(
    "/static",
    StaticFiles(directory="src/admin/static"),
    name="static",
)

@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    from fastapi.responses import FileResponse
    return FileResponse(
        "src/admin/static/sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"},
    )






# ============================================================
# GV_BOOKING_SLOT_DAILY_JOB
# Keep booking slots available for the next 30 days.
# Runs once at startup, then every 24 hours.
# Existing slots are never deleted or duplicated.
# ============================================================

TEHRAN = ZoneInfo("Asia/Tehran")
BOOKING_HORIZON_DAYS = 30
BOOKING_SLOT_CHECK_INTERVAL = 24 * 60 * 60

_booking_slot_task = None


async def ensure_booking_slot_horizon():
    try:
        now = datetime.now(TEHRAN)
        horizon_date = now.date() + timedelta(days=BOOKING_HORIZON_DAYS)

        async with AsyncSessionLocal() as session:
            max_start = await session.scalar(
                select(func.max(BookingTimeSlot.starts_at))
            )

            if max_start is None:
                start_date = now.replace(
                    hour=0,
                    minute=0,
                    second=0,
                    microsecond=0,
                )
            else:
                max_local = max_start.astimezone(TEHRAN)
                start_date = datetime.combine(
                    max_local.date() + timedelta(days=1),
                    datetime.min.time(),
                    tzinfo=TEHRAN,
                )

            if start_date.date() <= horizon_date:
                days = (horizon_date - start_date.date()).days + 1

                created = await generate_slots_for_range(
                    session,
                    start_date,
                    days,
                )

                print(
                    f"[booking] daily horizon update: "
                    f"created={created}, "
                    f"through={horizon_date.isoformat()}",
                    flush=True,
                )
            else:
                print(
                    f"[booking] daily horizon already sufficient: "
                    f"through={max_start.astimezone(TEHRAN).date().isoformat()}",
                    flush=True,
                )

    except Exception as exc:
        print(
            f"[booking] daily horizon update failed: {exc!r}",
            flush=True,
        )


async def booking_slot_daily_loop():
    await ensure_booking_slot_horizon()

    while True:
        await asyncio.sleep(BOOKING_SLOT_CHECK_INTERVAL)
        await ensure_booking_slot_horizon()


@app.on_event("startup")
async def start_booking_slot_daily_job():
    global _booking_slot_task

    if _booking_slot_task is None or _booking_slot_task.done():
        _booking_slot_task = asyncio.create_task(
            booking_slot_daily_loop()
        )

        print(
            "[booking] daily slot job started; interval=24h",
            flush=True,
        )


@app.on_event("shutdown")
async def stop_booking_slot_daily_job():
    global _booking_slot_task

    if _booking_slot_task is not None:
        _booking_slot_task.cancel()

        try:
            await _booking_slot_task
        except asyncio.CancelledError:
            pass

        _booking_slot_task = None

app.include_router(account.router)
app.include_router(auth.router)
app.include_router(dashboard.router, prefix="/dashboard")
app.include_router(finance.router, prefix="/finance")
app.include_router(inventory.router, prefix="/finance")
app.include_router(purchase_management.router, prefix="/finance")
app.include_router(purchase_invoices.router, prefix="/finance")
app.include_router(accounting.router, prefix="/finance")
app.include_router(visits.router)
app.include_router(smart_bio.router)
app.include_router(push.router)
app.include_router(booking.router)
app.include_router(public.router)
app.include_router(support_chat.router)
app.include_router(diagnosis_online.router)
app.include_router(invoices_api)
app.include_router(invoices_page)


@app.get("/health")
async def health():
    return {"status": "ok"}



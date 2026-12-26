from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.admin.auth import require_authentication
from src.admin.services.badge import (
    get_admin_badge_count,
    get_unscheduled_visit_count,
)
from src.admin.dependencies import get_session
from src.core.config import Settings, get_settings
from src.db.models.admin_dashboard_preference import AdminDashboardPreference
from src.db.models import (
    Diagnosis,
    Plant,
    PlantIdentification,
    User,
    SmartBioClick,
)
from src.db.models.booking import (
    Booking,
    BookingSlotAssignment,
    BookingStatus,
    BookingTimeSlot,
    Service,
)
from src.db.models.visit_appointment import (
    AppointmentStatus,
    VisitAppointment,
)

router = APIRouter()
templates = Jinja2Templates(directory="src/admin/templates")


@router.get("/api/badge-count", include_in_schema=False)
async def admin_badge_count(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    redirect = require_authentication(request)
    if redirect:
        return redirect

    count = await get_admin_badge_count(session)

    return {
        "count": count,
    }



@router.get("/api/unscheduled-visits-count", include_in_schema=False)
async def admin_unscheduled_visits_count(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    redirect = require_authentication(request)
    if redirect:
        return redirect

    count = await get_unscheduled_visit_count(session)

    return {
        "count": count,
    }


@router.get("/api/reservations/overview", include_in_schema=False)
async def reservations_overview(
    request: Request,
    start_date: str | None = None,
    booking_id: int | None = None,
    days: int = 7,
    session: AsyncSession = Depends(get_session),
):
    redirect = require_authentication(request)
    if redirect:
        return redirect

    if days < 1 or days > 31:
        days = 7

    tehran = ZoneInfo("Asia/Tehran")
    today = datetime.now(tehran).date()

    # When the page was opened from a specific website booking,
    # resolve the exact booked date from the database.
    if booking_id is not None:
        booking_row = (
            await session.execute(
                select(BookingTimeSlot.starts_at)
                .join(
                    Booking,
                    Booking.time_slot_id == BookingTimeSlot.id,
                )
                .where(Booking.id == booking_id)
            )
        ).scalar_one_or_none()

        if booking_row is not None:
            if booking_row.tzinfo is None:
                booking_local = booking_row.replace(tzinfo=tehran)
            else:
                booking_local = booking_row.astimezone(tehran)

            start_day = booking_local.date()
        else:
            start_day = today

    elif start_date:
        try:
            start_day = datetime.strptime(start_date, "%Y-%m-%d").date()
        except ValueError:
            start_day = today
    else:
        start_day = today

    end_day = start_day + timedelta(days=days)

    start_dt = datetime.combine(
        start_day,
        datetime.min.time(),
        tzinfo=tehran,
    )
    end_dt = datetime.combine(
        end_day,
        datetime.min.time(),
        tzinfo=tehran,
    )

    active_booking_statuses = (
        BookingStatus.PENDING,
        BookingStatus.REVIEWING,
        BookingStatus.SCHEDULED,
        BookingStatus.CONFIRMED,
        BookingStatus.IN_PROGRESS,
    )

    active_appointment_statuses = (
        AppointmentStatus.SCHEDULED,
        AppointmentStatus.CONFIRMED,
        AppointmentStatus.IN_PROGRESS,
    )

    booking_rows = (
        await session.execute(
            select(Booking, BookingTimeSlot, Service)
            .join(
                BookingTimeSlot,
                Booking.time_slot_id == BookingTimeSlot.id,
            )
            .join(
                Service,
                Booking.service_id == Service.id,
            )
            .where(
                Booking.status.in_(active_booking_statuses),
                BookingTimeSlot.starts_at < end_dt,
                BookingTimeSlot.ends_at > start_dt,
            )
            .order_by(BookingTimeSlot.starts_at)
        )
    ).all()


    # Slotهایی که واقعاً توسط مشتری رزرو شده‌اند.
    # BUFFERها عمداً رزرو شده محسوب نمی‌شوند.
    reserved_slot_rows = (
        await session.execute(
            select(BookingSlotAssignment.time_slot_id)
            .join(
                Booking,
                BookingSlotAssignment.booking_id == Booking.id,
            )
            .join(
                BookingTimeSlot,
                BookingSlotAssignment.time_slot_id == BookingTimeSlot.id,
            )
            .where(
                Booking.status.in_(active_booking_statuses),
                BookingSlotAssignment.kind == "RESERVED",
                BookingTimeSlot.starts_at < end_dt,
                BookingTimeSlot.ends_at > start_dt,
            )
        )
    ).all()

    reserved_slot_ids = {
        row[0]
        for row in reserved_slot_rows
    }

    appointment_rows = (
        await session.execute(
            select(
                VisitAppointment,
                Diagnosis,
                PlantIdentification,
                User,
                Plant,
            )
            .outerjoin(
                Diagnosis,
                VisitAppointment.diagnosis_id == Diagnosis.id,
            )
            .outerjoin(
                PlantIdentification,
                VisitAppointment.identification_id == PlantIdentification.id,
            )
            .outerjoin(
                User,
                User.id == func.coalesce(
                    Diagnosis.user_id,
                    PlantIdentification.user_id,
                ),
            )
            .outerjoin(
                Plant,
                Diagnosis.plant_id == Plant.id,
            )
            .where(
                VisitAppointment.status.in_(active_appointment_statuses),
                VisitAppointment.start_at < end_dt,
                VisitAppointment.blocked_until > start_dt,
            )
            .order_by(VisitAppointment.start_at)
        )
    ).all()

    slot_rows = (
        await session.execute(
            select(BookingTimeSlot)
            .where(
                BookingTimeSlot.starts_at >= start_dt,
                BookingTimeSlot.starts_at < end_dt,
            )
            .order_by(BookingTimeSlot.starts_at)
        )
    ).scalars().all()

    events_by_day = {
        (start_day + timedelta(days=i)).isoformat(): []
        for i in range(days)
    }

    slots_by_day = {
        (start_day + timedelta(days=i)).isoformat(): []
        for i in range(days)
    }

    source_labels = {
        "online": {
            "key": "website",
            "label": "🌐 سایت",
        },
        "admin": {
            "key": "phone",
            "label": "☎️ تلفنی",
        },
        "bot": {
            "key": "telegram",
            "label": "🤖 بات تلگرام",
        },
        "telegram": {
            "key": "telegram",
            "label": "✈️ تلگرام",
        },
        "bale": {
            "key": "bale",
            "label": "➤ بله",
        },
        "legacy": {
            "key": "legacy",
            "label": "◌ قدیمی",
        },
        "manual": {
            "key": "phone",
            "label": "☎️ تلفنی",
        },
    }

    for booking, slot, service in booking_rows:
        local_start = slot.starts_at.astimezone(tehran)
        key = local_start.date().isoformat()

        if key not in events_by_day:
            continue

        raw_source = (
            booking.source.value
            if hasattr(booking.source, "value")
            else str(booking.source)
        )

        source = source_labels.get(
            raw_source,
            {
                "key": raw_source,
                "label": raw_source,
            },
        )

        status = (
            booking.status.value
            if hasattr(booking.status, "value")
            else str(booking.status)
        )

        events_by_day[key].append(
            {
                "type": "booking",
                "id": booking.id,
                "slot_id": slot.id,
                "start_at": slot.starts_at.isoformat(),
                "end_at": slot.ends_at.isoformat(),
                "name": booking.customer_name or "بدون نام",
                "request_type": service.title,
                "request_code": booking.tracking_code,
                "request_time": (
                    booking.created_at.isoformat()
                    if booking.created_at else None
                ),
                "scheduled_at": slot.starts_at.isoformat(),
                "phone": booking.customer_phone,
                "customer_email": booking.customer_email or "",
                "customer_address": booking.customer_address or "",
                "plant_name": booking.plant_name or "",
                "plant_description": booking.plant_description or "",
                "notes": booking.notes or "",
                "service_title": service.title,
                "amount": int(booking.final_amount or 0),
                "source": source["key"],
                "source_label": source["label"],
                "status": status,
                "tracking_code": getattr(
                    booking,
                    "tracking_code",
                    None,
                ),
                "service_id": getattr(
                    booking,
                    "service_id",
                    None,
                ),
            }
        )

    for appointment, diagnosis, identification, user, plant in appointment_rows:
        local_start = appointment.start_at.astimezone(tehran)
        key = local_start.date().isoformat()

        if key not in events_by_day:
            continue

        raw_source = (
            diagnosis.expert_visit_source
            if diagnosis is not None
            else identification.expert_visit_source
            if identification is not None
            else appointment.source
        ) or appointment.source or "bot"

        source = source_labels.get(
            raw_source,
            {
                "key": raw_source,
                "label": raw_source,
            },
        )

        status = (
            appointment.status.value
            if hasattr(appointment.status, "value")
            else str(appointment.status)
        )

        if diagnosis is not None:
            request_type = "درخواست ویزیت گیاه"
            request_code = diagnosis.request_code or f"D-{diagnosis.id}"
            request_created_at = diagnosis.created_at
            plant_name = (
                plant.name
                if plant is not None
                else diagnosis.plant_name_input or "گیاه نامشخص"
            )
            plant_description = (
                appointment.customer_description
                or diagnosis.disease_name
            )
            notes = diagnosis.user_notes
            problem = diagnosis.disease_name
            symptoms = diagnosis.symptoms
            cause = diagnosis.cause
            treatment = diagnosis.treatment
            prevention = diagnosis.prevention
            admin_notes = diagnosis.admin_notes
            scientific_name = None

        elif identification is not None:
            request_type = "درخواست ویزیت پس از شناسایی"
            request_code = identification.request_code or f"I-{identification.id}"
            request_created_at = identification.created_at
            plant_name = (
                identification.persian_name
                or appointment.customer_plant
                or "گیاه نامشخص"
            )
            plant_description = appointment.customer_description
            notes = None
            problem = None
            symptoms = None
            cause = None
            treatment = None
            prevention = None
            admin_notes = identification.admin_notes
            scientific_name = identification.scientific_name

        else:
            request_type = "ویزیت دستی"
            request_code = appointment.request_code or f"V-{appointment.id}"
            request_created_at = appointment.created_at
            plant_name = appointment.customer_plant
            plant_description = appointment.customer_description
            notes = None
            problem = None
            symptoms = None
            cause = None
            treatment = None
            prevention = None
            admin_notes = None
            scientific_name = None

        user_name = (
            f"{user.first_name or ''} {user.last_name or ''}".strip()
            if user is not None else ""
        ) or appointment.customer_name or "ویزیت درخواستی"

        phone = (
            appointment.customer_phone
            or (user.phone_number if user is not None else None)
        )

        customer_email = (
            getattr(user, "email", None)
            if user is not None else None
        )

        events_by_day[key].append(
            {
                "type": "visit",
                "id": appointment.id,
                "slot_id": None,
                "start_at": appointment.start_at.isoformat(),
                "end_at": appointment.end_at.isoformat(),
                "scheduled_at": appointment.start_at.isoformat(),
                "request_type": request_type,
                "request_code": request_code,
                "request_time": (
                    request_created_at.isoformat()
                    if request_created_at else None
                ),
                "name": user_name,
                "phone": phone,
                "customer_email": customer_email or "",
                "customer_address": appointment.customer_address or "",
                "plant_name": plant_name or "",
                "plant": plant_name or "",
                "plant_description": plant_description or "",
                "notes": notes or "",
                "problem": problem or "",
                "symptoms": symptoms or "",
                "cause": cause or "",
                "treatment": treatment or "",
                "prevention": prevention or "",
                "scientific_name": scientific_name or "",
                "username": user.username if user is not None else None,
                "admin_notes": admin_notes or "",
                "admin_note": appointment.admin_note or "",
                "duration_minutes": appointment.duration_minutes,
                "amount": None,
                "source": source["key"],
                "source_label": source["label"],
                "status": status,
                "status_label": None,
                "tracking_code": request_code,
                "service_id": None,
                "service_title": None,
                "diagnosis_id": (
                    diagnosis.id if diagnosis is not None else None
                ),
                "identification_id": (
                    identification.id
                    if identification is not None else None
                ),
            }
        )

    for slot in slot_rows:
        local_start = slot.starts_at.astimezone(tehran)
        key = local_start.date().isoformat()

        if key not in slots_by_day:
            continue

        slots_by_day[key].append(
            {
                "id": slot.id,
                "start_at": slot.starts_at.isoformat(),
                "end_at": slot.ends_at.isoformat(),
                "enabled": bool(slot.is_enabled),
                "available": bool(slot.is_available),
                "reserved": slot.id in reserved_slot_ids,
            }
        )

    for items in events_by_day.values():
        items.sort(key=lambda item: item["start_at"])

    days_output = []

    fa_weekdays = [
        "دوشنبه",
        "سه‌شنبه",
        "چهارشنبه",
        "پنجشنبه",
        "جمعه",
        "شنبه",
        "یکشنبه",
    ]

    for i in range(days):
        current = start_day + timedelta(days=i)
        key = current.isoformat()
        days_output.append(
            {
                "date": key,
                "weekday": fa_weekdays[current.weekday()],
                "events": events_by_day[key],
                "slots": slots_by_day[key],
                "count": len(events_by_day[key]),
                "is_today": current == today,
            }
        )

    pending_requests = await session.scalar(
        select(func.count())
        .select_from(Diagnosis)
        .where(
            Diagnosis.expert_visit_requested.is_(True),
            Diagnosis.visit_scheduled_at.is_(None),
        )
    )

    return {
        "start_date": start_day.isoformat(),
        "end_date": (end_day - timedelta(days=1)).isoformat(),
        "today": today.isoformat(),
        "pending_requests": pending_requests or 0,
        "days": days_output,
    }



@router.get("/api/overview", include_in_schema=False)
async def admin_overview(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    redirect = require_authentication(request)
    if redirect:
        return redirect

    tehran = ZoneInfo("Asia/Tehran")
    now = datetime.now(tehran)

    day_start = datetime.combine(
        now.date(),
        datetime.min.time(),
        tzinfo=tehran,
    )
    day_end = day_start + timedelta(days=1)

    week_start = day_start - timedelta(days=6)

    total_users = await session.scalar(
        select(func.count()).select_from(User)
    ) or 0

    total_plants = await session.scalar(
        select(func.count()).select_from(Plant)
    ) or 0

    total_diagnoses = await session.scalar(
        select(func.count()).select_from(Diagnosis)
    ) or 0

    total_identifications = await session.scalar(
        select(func.count()).select_from(PlantIdentification)
    ) or 0

    total_visits = await session.scalar(
        select(func.count())
        .select_from(Diagnosis)
        .where(Diagnosis.expert_visit_requested.is_(True))
    ) or 0

    pending_visits = await session.scalar(
        select(func.count())
        .select_from(Diagnosis)
        .where(
            Diagnosis.expert_visit_requested.is_(True),
            Diagnosis.visit_status.in_(
                [
                    "pending",
                    "reviewing",
                ]
            ),
        )
    ) or 0

    scheduled_visits = await session.scalar(
        select(func.count())
        .select_from(Diagnosis)
        .where(
            Diagnosis.expert_visit_requested.is_(True),
            Diagnosis.visit_status.in_(
                [
                    "scheduled",
                    "confirmed",
                    "in_progress",
                ]
            ),
        )
    ) or 0

    today_bookings = await session.scalar(
        select(func.count())
        .select_from(Booking)
        .join(
            BookingTimeSlot,
            Booking.time_slot_id == BookingTimeSlot.id,
        )
        .where(
            BookingTimeSlot.starts_at >= day_start,
            BookingTimeSlot.starts_at < day_end,
            Booking.status.in_(
                [
                    BookingStatus.PENDING,
                    BookingStatus.REVIEWING,
                    BookingStatus.SCHEDULED,
                    BookingStatus.CONFIRMED,
                    BookingStatus.IN_PROGRESS,
                ]
            ),
        )
    ) or 0

    today_appointments = await session.scalar(
        select(func.count())
        .select_from(VisitAppointment)
        .where(
            VisitAppointment.start_at >= day_start,
            VisitAppointment.start_at < day_end,
            VisitAppointment.status.in_(
                [
                    AppointmentStatus.SCHEDULED,
                    AppointmentStatus.CONFIRMED,
                    AppointmentStatus.IN_PROGRESS,
                ]
            ),
        )
    ) or 0

    smart_bio_7d = await session.scalar(
        select(func.count())
        .select_from(SmartBioClick)
        .where(SmartBioClick.created_at >= week_start)
    ) or 0

    return {
        "generated_at": now.isoformat(),
        "totals": {
            "users": total_users,
            "plants": total_plants,
            "diagnoses": total_diagnoses,
            "identifications": total_identifications,
            "visits": total_visits,
        },
        "visits": {
            "pending": pending_visits,
            "scheduled": scheduled_visits,
        },
        "today": {
            "bookings": today_bookings,
            "appointments": today_appointments,
            "total": today_bookings + today_appointments,
        },
        "smart_bio": {
            "last_7d": smart_bio_7d,
        },
    }



HOME_WIDGETS = {
    "dashboard", "reservations", "visits",
    "master_data", "inventory", "finance",
    "users", "invoices", "contact", "website", "theme"
}
DEFAULT_HOME_WIDGETS = ["reservations", "visits", "finance", "invoices"]


@router.get("/api/home-widgets", include_in_schema=False)
async def get_home_widgets(request: Request, session: AsyncSession = Depends(get_session)):
    redirect = require_authentication(request)
    if redirect:
        return redirect
    pref = await session.get(AdminDashboardPreference, 1)
    widgets = pref.widgets if pref else DEFAULT_HOME_WIDGETS
    return {"widgets": [w for w in widgets if w in HOME_WIDGETS]}


@router.post("/api/home-widgets", include_in_schema=False)
async def save_home_widgets(request: Request, session: AsyncSession = Depends(get_session)):
    redirect = require_authentication(request)
    if redirect:
        return redirect
    try:
        data = await request.json()
        widgets = data.get("widgets")
    except Exception:
        raise HTTPException(400, "درخواست نامعتبر است.")

    if (not isinstance(widgets, list)
        or any(not isinstance(w, str) or w not in HOME_WIDGETS for w in widgets)
        or len(widgets) != len(set(widgets))):
        raise HTTPException(422, "فهرست ابزارها معتبر نیست.")

    pref = await session.get(AdminDashboardPreference, 1)
    if pref is None:
        session.add(AdminDashboardPreference(id=1, widgets=widgets))
    else:
        pref.widgets = widgets

    await session.commit()
    return {"ok": True, "widgets": widgets}


@router.get("/")
async def dashboard(
    request: Request,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    redirect = require_authentication(request)
    if redirect:
        return redirect

    users_count = await session.scalar(select(func.count()).select_from(User))
    plants_count = await session.scalar(select(func.count()).select_from(Plant))
    diagnoses_count = await session.scalar(select(func.count()).select_from(Diagnosis))
    identifications_count = await session.scalar(
        select(func.count()).select_from(PlantIdentification)
    )
    visits_count = await session.scalar(
        select(func.count())
        .select_from(Diagnosis)
        .where(Diagnosis.expert_visit_requested.is_(True))
    )

    smart_bio_total = await session.scalar(
        select(func.count()).select_from(SmartBioClick)
    )

    smart_bio_channel_rows = (
        await session.execute(
            select(
                SmartBioClick.channel,
                func.count().label("count"),
            )
            .group_by(SmartBioClick.channel)
            .order_by(func.count().desc())
        )
    ).all()

    smart_bio_channels = {
        row.channel: row.count
        for row in smart_bio_channel_rows
    }

    smart_bio_channel_total = sum(smart_bio_channels.values())

    smart_bio_channel_stats = []
    for channel, count in smart_bio_channels.items():
        percentage = (
            round((count / smart_bio_channel_total) * 100, 1)
            if smart_bio_channel_total
            else 0
        )

        smart_bio_channel_stats.append(
            {
                "channel": channel,
                "count": count,
                "percentage": percentage,
            }
        )

    smart_bio_channel_stats.sort(
        key=lambda item: item["count"],
        reverse=True,
    )

    smart_bio_top_channel = (
        smart_bio_channel_stats[0]
        if smart_bio_channel_stats
        else None
    )

    smart_bio_recent_rows = (
        await session.execute(
            select(
                SmartBioClick.channel,
                SmartBioClick.source_path,
                SmartBioClick.created_at,
            )
            .order_by(SmartBioClick.created_at.desc())
            .limit(10)
        )
    ).all()


    now_utc = datetime.now(timezone.utc)
    day_ago = now_utc - timedelta(days=1)
    week_ago = now_utc - timedelta(days=7)

    smart_bio_24h = await session.scalar(
        select(func.count())
        .select_from(SmartBioClick)
        .where(SmartBioClick.created_at >= day_ago)
    )

    smart_bio_7d = await session.scalar(
        select(func.count())
        .select_from(SmartBioClick)
        .where(SmartBioClick.created_at >= week_ago)
    )

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "app_name": settings.app_name,
            "environment": settings.app_env,
            "stats": {
                "users": users_count or 0,
                "plants": plants_count or 0,
                "diagnoses": diagnoses_count or 0,
                "identifications": identifications_count or 0,
                "visits": visits_count or 0,
            },
            "smart_bio": {
                "total": smart_bio_total or 0,
                "channels": smart_bio_channels,
                "channel_stats": smart_bio_channel_stats,
                "top_channel": smart_bio_top_channel,
                "recent": smart_bio_recent_rows,
                "last_24h": smart_bio_24h or 0,
                "last_7d": smart_bio_7d or 0,
            },
        },
    )

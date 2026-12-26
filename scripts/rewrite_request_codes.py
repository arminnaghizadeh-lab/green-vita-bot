import asyncio
import csv
import re
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from src.db.session import AsyncSessionLocal
from src.db.models.user import User
from src.db.models.booking import Booking
from src.db.models.visit_appointment import VisitAppointment
from src.db.models import Diagnosis
from src.db.models.plant_identification import PlantIdentification
from src.db.models.web_account import WebDiagnosisUsage
from src.db.models.request_code import DailyRequestCode

TEHRAN = ZoneInfo("Asia/Tehran")
DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)
PATTERN = re.compile(r"^GV-([SBTA])(\d{6})(\d{4})$")


def normalize(value):
    return str(value or "").translate(DIGITS).strip().upper()


def local_date(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if value is None:
        raise RuntimeError("Record has no creation date; refusing to guess.")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(TEHRAN).date()


def identity_source(user):
    if user is None:
        raise RuntimeError("Cannot infer request source without user identity.")
    telegram = user.telegram_id is not None
    bale = user.bale_id is not None
    if telegram and not bale:
        return "T"
    if bale and not telegram:
        return "B"
    if telegram and bale:
        raise RuntimeError(
            f"Ambiguous user identity for user record {user.id}; refusing to guess."
        )
    raise RuntimeError(f"No messaging source found for user record {user.id}.")


def source_code(raw, user=None):
    raw = getattr(raw, "value", raw)
    value = str(raw or "").strip().lower()

    mapping = {
        "online": "S",
        "website": "S",
        "site": "S",
        "s": "S",
        "bale": "B",
        "b": "B",
        "telegram": "T",
        "t": "T",
        "manual": "A",
        "admin": "A",
        "phone": "A",
        "a": "A",
    }
    if value in mapping:
        return mapping[value]
    if value in {"bot", "legacy", ""}:
        return identity_source(user)
    raise RuntimeError(f"Unknown request source: {value!r}")


async def main():
    report = []
    root_codes = []
    counts = Counter()

    async with AsyncSessionLocal() as session:
        async with session.begin():
            # Prevent concurrent code creation or modification during backfill.
            await session.execute(text("""
                LOCK TABLE
                    bookings,
                    diagnoses,
                    plant_identifications,
                    visit_appointments,
                    web_diagnosis_usages,
                    daily_request_codes
                IN EXCLUSIVE MODE
            """))

            registry_rows = (
                await session.execute(select(DailyRequestCode))
            ).scalars().all()

            registry_by_code = {
                normalize(row.code): row for row in registry_rows
            }
            used_suffixes = {}
            for row in registry_rows:
                used_suffixes.setdefault(row.request_date, set()).add(row.suffix)

            used_codes = set()
            root_map = {}

            def add_registry(code, request_date, source, suffix):
                row = DailyRequestCode(
                    request_date=request_date,
                    suffix=suffix,
                    source=source,
                    code=code,
                )
                session.add(row)
                registry_by_code[code] = row
                used_suffixes.setdefault(request_date, set()).add(suffix)

            def reserve_code(old_code, source, date_value, entity, record_id):
                request_date = local_date(date_value)
                date_token = request_date.strftime("%y%m%d")
                old = normalize(old_code)
                match = PATTERN.fullmatch(old)

                # Keep an already-correct code if its registry entry agrees.
                if match and match.group(1) == source and match.group(2) == date_token:
                    suffix = match.group(3)
                    registered = registry_by_code.get(old)
                    if registered is not None:
                        exact = (
                            registered.request_date == request_date
                            and registered.suffix == suffix
                            and registered.source == source
                        )
                    else:
                        exact = suffix not in used_suffixes.get(request_date, set())
                        if exact:
                            add_registry(old, request_date, source, suffix)

                    if exact and old not in used_codes:
                        used_codes.add(old)
                        root_codes.append(old)
                        return old

                # Allocate the first available four-digit suffix for that date.
                for number in range(10000):
                    suffix = f"{number:04d}"
                    code = f"GV-{source}{date_token}{suffix}"
                    if suffix in used_suffixes.get(request_date, set()):
                        continue
                    if code in registry_by_code or code in used_codes:
                        continue
                    add_registry(code, request_date, source, suffix)
                    used_codes.add(code)
                    root_codes.append(code)
                    return code

                raise RuntimeError(
                    f"No free code suffix for {entity} #{record_id} on {request_date}"
                )

            # Website bookings.
            booking_rows = (
                await session.execute(
                    select(Booking, User)
                    .outerjoin(User, Booking.user_id == User.id)
                    .order_by(Booking.created_at, Booking.id)
                )
            ).all()

            legacy_values = set()
            for booking, user in booking_rows:
                old = normalize(booking.tracking_code)
                source = source_code(booking.source, user)
                new = reserve_code(
                    old, source, booking.created_at, "BOOKING", booking.id
                )

                if old and old != new:
                    alias = normalize(booking.legacy_tracking_code)
                    if alias and alias != old:
                        raise RuntimeError(
                            f"Booking {booking.id} already has a different legacy code."
                        )
                    if old in legacy_values:
                        raise RuntimeError(f"Duplicate legacy booking code: {old}")
                    booking.legacy_tracking_code = old
                    legacy_values.add(old)

                booking.tracking_code = new
                root_map[("booking", booking.id)] = new
                report.append(("BOOKING", booking.id, source,
                               booking.legacy_tracking_code or old, new,
                               local_date(booking.created_at).isoformat()))
                counts["BOOKING"] += 1

            # Diagnosis requests.
            diagnosis_rows = (
                await session.execute(
                    select(Diagnosis, User)
                    .join(User, Diagnosis.user_id == User.id)
                    .order_by(Diagnosis.created_at, Diagnosis.id)
                )
            ).all()

            for obj, user in diagnosis_rows:
                source = source_code(obj.expert_visit_source, user)
                if not obj.expert_visit_source or obj.expert_visit_source == "legacy":
                    obj.expert_visit_source = "telegram" if source == "T" else "bale"
                old = normalize(obj.request_code)
                new = reserve_code(old, source, obj.created_at,
                                   "DIAGNOSIS", obj.id)
                obj.request_code = new
                root_map[("diagnosis", obj.id)] = new
                report.append(("DIAGNOSIS", obj.id, source, old, new,
                               local_date(obj.created_at).isoformat()))
                counts["DIAGNOSIS"] += 1

            # Plant identification requests.
            identification_rows = (
                await session.execute(
                    select(PlantIdentification, User)
                    .join(User, PlantIdentification.user_id == User.id)
                    .order_by(PlantIdentification.created_at, PlantIdentification.id)
                )
            ).all()

            for obj, user in identification_rows:
                source = source_code(obj.expert_visit_source, user)
                if not obj.expert_visit_source or obj.expert_visit_source == "legacy":
                    obj.expert_visit_source = "telegram" if source == "T" else "bale"
                old = normalize(obj.request_code)
                new = reserve_code(old, source, obj.created_at,
                                   "IDENTIFICATION", obj.id)
                obj.request_code = new
                root_map[("identification", obj.id)] = new
                report.append(("IDENTIFICATION", obj.id, source, old, new,
                               local_date(obj.created_at).isoformat()))
                counts["IDENTIFICATION"] += 1

            # Authenticated website diagnosis usage.
            usages = (
                await session.execute(
                    select(WebDiagnosisUsage).order_by(
                        WebDiagnosisUsage.usage_date, WebDiagnosisUsage.id
                    )
                )
            ).scalars().all()

            for obj in usages:
                old = normalize(obj.request_code)
                new = reserve_code(old, "S", obj.usage_date,
                                   "WEB_USAGE", obj.id)
                obj.request_code = new
                root_map[("web_usage", obj.id)] = new
                report.append(("WEB_USAGE", obj.id, "S", old, new,
                               obj.usage_date.isoformat()))
                counts["WEB_USAGE"] += 1

            # Appointments linked to a diagnosis/identification inherit its code.
            appointments = (
                await session.execute(
                    select(VisitAppointment).order_by(
                        VisitAppointment.created_at, VisitAppointment.id
                    )
                )
            ).scalars().all()

            for appointment in appointments:
                old = normalize(appointment.request_code)

                linked = []
                if appointment.diagnosis_id is not None:
                    code = root_map.get(("diagnosis", appointment.diagnosis_id))
                    if code is None:
                        raise RuntimeError(
                            f"Appointment {appointment.id} has an unknown diagnosis parent."
                        )
                    linked.append(code)

                if appointment.identification_id is not None:
                    code = root_map.get(
                        ("identification", appointment.identification_id)
                    )
                    if code is None:
                        raise RuntimeError(
                            f"Appointment {appointment.id} has an unknown identification parent."
                        )
                    linked.append(code)

                if linked:
                    if len(set(linked)) != 1:
                        raise RuntimeError(
                            f"Appointment {appointment.id} has conflicting parent codes."
                        )
                    new = linked[0]
                    source = new[3]
                    appointment.request_code = new
                    category = "LINKED_APPOINTMENT"
                else:
                    source = source_code(appointment.source)
                    new = reserve_code(
                        old, source, appointment.created_at,
                        "MANUAL_APPOINTMENT", appointment.id
                    )
                    appointment.request_code = new
                    root_map[("appointment", appointment.id)] = new
                    counts["MANUAL_APPOINTMENT"] += 1
                    category = "MANUAL_APPOINTMENT"

                report.append((
                    category, appointment.id, source, old, new,
                    local_date(appointment.created_at).isoformat()
                ))

            await session.flush()

            if len(root_codes) != len(set(root_codes)):
                raise RuntimeError("Duplicate canonical request codes detected.")

            final_registry = (
                await session.execute(select(DailyRequestCode.code))
            ).scalars().all()
            missing = set(root_codes) - {normalize(code) for code in final_registry}
            if missing:
                raise RuntimeError(
                    f"Canonical codes missing from registry: {sorted(missing)}"
                )

            if len(legacy_values) != len(set(legacy_values)):
                raise RuntimeError("Duplicate legacy tracking aliases detected.")

    # Export mapping only after the database transaction has committed.
    output = Path("/tmp/request-code-rewrite.csv")
    with output.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow([
            "entity", "record_id", "source", "old_code",
            "new_code", "request_date"
        ])
        writer.writerows(report)

    print("\nREQUEST CODE REWRITE COMMITTED")
    print("ROOT CODES:", len(root_codes))
    print("REGISTRY ROWS:", len(final_registry))
    print("REPORT:", output)
    for name, count in sorted(counts.items()):
        print(f"{name}: {count}")


if __name__ == "__main__":
    asyncio.run(main())

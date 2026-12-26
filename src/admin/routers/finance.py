import re
from decimal import Decimal, InvalidOperation

from src.core.numeric import plain_decimal_string, round_rial

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.admin.auth import SESSION_KEY, require_authentication
from src.admin.dependencies import get_session
from src.invoices.models import (
    Invoice,
    InvCustomer,
    InvProduct,
    ProductCategory,
)
from src.invoices.product_codes import (
    get_product_category,
    list_product_categories,
    next_product_code,
    normalize_product_category,
)
from src.invoices.name_sync import (
    sync_customer_invoice_names,
    sync_product_invoice_names,
)
from src.db.models.inventory import (
    InventoryDocumentLine,
    InventoryMovement,
    InventoryProductUnit,
    InventoryUnit,
)

router = APIRouter()
templates = Jinja2Templates(directory="src/admin/templates")


def fa_money(value):
    formatted = f"{int(value or 0):,}".replace(",", "٬")
    return formatted.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def fa_number(value):
    return str(value if value is not None else 0).translate(
        str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    )


@router.get("/")
async def finance_home(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    redirect = require_authentication(request)
    if redirect:
        return redirect

    total_invoices = await session.scalar(
        select(func.count()).select_from(Invoice)
    ) or 0

    final_invoices = await session.scalar(
        select(func.count()).select_from(Invoice).where(
            Invoice.status == "final"
        )
    ) or 0

    draft_invoices = await session.scalar(
        select(func.count()).select_from(Invoice).where(
            Invoice.status == "draft"
        )
    ) or 0

    void_invoices = await session.scalar(
        select(func.count()).select_from(Invoice).where(
            Invoice.status == "void"
        )
    ) or 0

    sales_total = await session.scalar(
        select(func.coalesce(func.sum(Invoice.payable), 0)).where(
            Invoice.status == "final"
        )
    ) or 0

    customers_count = await session.scalar(
        select(func.count()).select_from(InvCustomer)
    ) or 0

    products_count = await session.scalar(
        select(func.count()).select_from(InvProduct)
    ) or 0

    recent_result = await session.scalars(
        select(Invoice).order_by(Invoice.created_at.desc()).limit(10)
    )
    recent_invoices = list(recent_result)

    stats = {
        "total_invoices": fa_number(total_invoices),
        "final_invoices": fa_number(final_invoices),
        "draft_invoices": fa_number(draft_invoices),
        "void_invoices": fa_number(void_invoices),
        "sales_total": fa_money(sales_total),
        "customers_count": fa_number(customers_count),
        "products_count": fa_number(products_count),
    }

    return templates.TemplateResponse(
        "finance/index.html",
        {
            "request": request,
            "app_name": "Green Vita",
            "stats": stats,
            "recent_invoices": recent_invoices,
        },
    )


@router.get("/master-data/")
async def master_data_page(request: Request):
    redirect = require_authentication(request)
    if redirect:
        return redirect

    return templates.TemplateResponse(
        "finance/master_data.html",
        {"request": request, "app_name": "Green Vita"},
    )


# GV MASTER DATA API V1

def _master_key(value):
    digits = str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
        "01234567890123456789",
    )
    return " ".join(str(value or "").translate(digits).casefold().split())


def _master_auth(request):
    if not request.session.get(SESSION_KEY):
        raise HTTPException(401, "نشست مدیر معتبر نیست.")


def _unit_payload(record):
    return {
        "code": record.code,
        "name": record.name,
        "dimension": record.dimension,
        "reference_factor": (
            plain_decimal_string(record.reference_factor)
            if record.reference_factor is not None else None
        ),
        "is_active": bool(record.is_active),
        "is_system": bool(record.is_system),
    }


def _unit_positive_decimal(value, label="ضریب تبدیل"):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(400, f"{label} معتبر نیست.")

    if not result.is_finite() or result <= 0:
        raise HTTPException(400, f"{label} باید عددی مثبت باشد.")

    if result.as_tuple().exponent < -12:
        raise HTTPException(400, f"{label} حداکثر ۱۲ رقم اعشار می‌تواند داشته باشد.")

    return result.quantize(Decimal("0.000000000001"))


async def _resolve_inventory_unit(session, unit_code=None, unit_name=None):
    if unit_code not in (None, ""):
        record = await session.get(InventoryUnit, str(unit_code).strip())
    else:
        name = str(unit_name or "").strip()
        if not name:
            raise HTTPException(400, "واحد کالا را از فهرست واحدها انتخاب کنید.")

        matches = (
            await session.scalars(
                select(InventoryUnit).where(
                    InventoryUnit.name == name,
                    InventoryUnit.is_active.is_(True),
                )
            )
        ).all()

        if len(matches) != 1:
            raise HTTPException(
                400,
                f"واحد «{name}» در فهرست واحدهای فعال مشخص یا موجود نیست.",
            )
        record = matches[0]

    if record is None or not record.is_active:
        raise HTTPException(400, "واحد انتخاب‌شده وجود ندارد یا غیرفعال است.")

    return record


async def _product_has_unit_history(session, product_id):
    movement_id = await session.scalar(
        select(InventoryMovement.id)
        .where(InventoryMovement.product_id == product_id)
        .limit(1)
    )
    if movement_id is not None:
        return True

    line_id = await session.scalar(
        select(InventoryDocumentLine.id)
        .where(InventoryDocumentLine.product_id == product_id)
        .limit(1)
    )
    return line_id is not None


async def _set_product_base_unit(session, product, unit_record):
    mappings = (
        await session.scalars(
            select(InventoryProductUnit)
            .where(InventoryProductUnit.product_id == product.id)
            .with_for_update()
        )
    ).all()

    if not mappings:
        if await _product_has_unit_history(session, product.id):
            raise HTTPException(
                409,
                "برای این کالا سابقه انبار وجود دارد اما نگاشت واحد تعریف نشده است.",
            )
        session.add(
            InventoryProductUnit(
                product_id=product.id,
                unit_code=unit_record.code,
                factor_to_base=Decimal("1"),
                is_base=True,
                is_active=True,
            )
        )
        return

    base_rows = [item for item in mappings if item.is_base]
    if len(base_rows) != 1 or not base_rows[0].is_active:
        raise HTTPException(
            409,
            "واحد پایه فعال و معتبر برای این کالا تعریف نشده است.",
        )

    current_base = base_rows[0]
    selected_mapping = next(
        (
            item for item in mappings
            if item.unit_code == unit_record.code and item.is_active
        ),
        None,
    )
    if selected_mapping is None:
        raise HTTPException(
            400,
            "واحد انتخاب‌شده جزو واحدهای مجاز فعال این کالا نیست.",
        )

    if selected_mapping.unit_code == current_base.unit_code:
        return

    if await _product_has_unit_history(session, product.id):
        raise HTTPException(
            409,
            "این کالا سابقه سند یا گردش انبار دارد؛ تغییر واحد پایه نیازمند سند تبدیل موجودی است.",
        )

    new_base_factor = Decimal(str(selected_mapping.factor_to_base))
    if not new_base_factor.is_finite() or new_base_factor <= 0:
        raise HTTPException(409, "ضریب تبدیل واحد انتخاب‌شده معتبر نیست.")

    scale = Decimal("0.000000000001")
    for mapping in mappings:
        old_factor = Decimal(str(mapping.factor_to_base))
        if not old_factor.is_finite() or old_factor <= 0:
            raise HTTPException(409, "یکی از ضرایب تبدیل این کالا معتبر نیست.")

        converted_factor = (old_factor / new_base_factor).quantize(scale)
        if converted_factor <= 0:
            raise HTTPException(409, "ضریب تبدیل جدید قابل محاسبه نیست.")

        mapping.factor_to_base = converted_factor
        mapping.is_base = mapping.unit_code == unit_record.code


@router.get("/api/units")
async def inventory_units_list(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    rows = (
        await session.scalars(
            select(InventoryUnit).order_by(
                InventoryUnit.dimension,
                InventoryUnit.name,
            )
        )
    ).all()

    return {"units": [_unit_payload(item) for item in rows]}


@router.post("/api/units")
async def inventory_unit_create(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    code = str(body.get("code") or "").strip().lower()
    name = str(body.get("name") or "").strip()
    dimension = str(body.get("dimension") or "").strip().lower()

    if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", code):
        raise HTTPException(
            400,
            "کد واحد باید با حرف لاتین شروع شود و فقط حروف کوچک، عدد یا زیرخط داشته باشد.",
        )

    if not name or len(name) > 100:
        raise HTTPException(400, "نام واحد باید بین ۱ تا ۱۰۰ نویسه باشد.")

    duplicate_name = await session.scalar(
        select(InventoryUnit.code)
        .where(func.lower(func.trim(InventoryUnit.name)) == name.lower())
        .limit(1)
    )
    if duplicate_name is not None:
        raise HTTPException(409, "این نام واحد قبلاً ثبت شده است.")

    dimensions = {
        "mass", "volume", "count", "length",
        "area", "time", "session", "custom",
    }
    if dimension not in dimensions:
        raise HTTPException(400, "گروه واحد معتبر نیست.")

    reference_factor = body.get("reference_factor")
    parsed_factor = (
        _unit_positive_decimal(reference_factor, "ضریب مرجع")
        if reference_factor not in (None, "")
        else None
    )

    record = InventoryUnit(
        code=code,
        name=name,
        dimension=dimension,
        reference_factor=parsed_factor,
        is_active=True,
        is_system=False,
    )
    session.add(record)

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "کد واحد تکراری است.")

    return {"ok": True, "unit": _unit_payload(record)}


@router.patch("/api/units/{code}")
async def inventory_unit_update(
    code: str,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    allowed = {"name", "reference_factor", "is_active"}
    if set(body) - allowed:
        raise HTTPException(400, "فیلد ارسالی برای ویرایش واحد مجاز نیست.")

    record = await session.get(InventoryUnit, code, with_for_update=True)
    if record is None:
        raise HTTPException(404, "واحد موردنظر پیدا نشد.")

    if "name" in body:
        name = str(body.get("name") or "").strip()
        if not name or len(name) > 100:
            raise HTTPException(400, "نام واحد باید بین ۱ تا ۱۰۰ نویسه باشد.")

        duplicate_name = await session.scalar(
            select(InventoryUnit.code)
            .where(
                func.lower(func.trim(InventoryUnit.name)) == name.lower(),
                InventoryUnit.code != code,
            )
            .limit(1)
        )
        if duplicate_name is not None:
            raise HTTPException(409, "این نام واحد قبلاً ثبت شده است.")

        record.name = name

    if "reference_factor" in body:
        if record.is_system:
            raise HTTPException(
                409,
                "ضریب مرجع واحد سیستمی قابل تغییر نیست.",
            )
        value = body.get("reference_factor")
        record.reference_factor = (
            _unit_positive_decimal(value, "ضریب مرجع")
            if value not in (None, "")
            else None
        )

    if "is_active" in body:
        active = body["is_active"]
        if not isinstance(active, bool):
            raise HTTPException(400, "وضعیت فعال‌بودن معتبر نیست.")

        if not active:
            used = await session.scalar(
                select(InventoryProductUnit.id)
                .where(
                    InventoryProductUnit.unit_code == code,
                    InventoryProductUnit.is_active.is_(True),
                )
                .limit(1)
            )
            if used is not None:
                raise HTTPException(
                    409,
                    "این واحد هنوز در یک یا چند کالا فعال است. ابتدا آن را از واحدهای جایگزین کالاها حذف کنید. واحد پایه کالای دارای سابقه قابل حذف نیست.",
                )

        record.is_active = active

    record.updated_at = func.now()
    await session.commit()

    return {"ok": True, "unit": _unit_payload(record)}


@router.delete("/api/units/{code}")
async def inventory_unit_delete(
    code: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    record = await session.get(
        InventoryUnit, code, with_for_update=True
    )
    if record is None:
        raise HTTPException(404, "واحد موردنظر پیدا نشد.")

    active_mapping = await session.scalar(
        select(InventoryProductUnit.id)
        .where(
            InventoryProductUnit.unit_code == code,
            InventoryProductUnit.is_active.is_(True),
        )
        .limit(1)
    )

    if active_mapping is not None:
        raise HTTPException(
            409,
            "این واحد هنوز برای یک یا چند کالا فعال است. ابتدا آن را از واحدهای جایگزین کالاها حذف کنید. اگر واحد پایه است، ابتدا باید واحد پایه جایگزین تعیین شود.",
        )

    any_mapping = await session.scalar(
        select(InventoryProductUnit.id)
        .where(InventoryProductUnit.unit_code == code)
        .limit(1)
    )

    # Keep system units and historical references; deactivate instead.
    if record.is_system or any_mapping is not None:
        record.is_active = False
        record.updated_at = func.now()
        await session.commit()
        return {
            "ok": True,
            "deleted": False,
            "deactivated": True,
            "message": "واحد به دلیل سیستمی یا دارای سابقه بودن، غیرفعال شد.",
        }

    await session.delete(record)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            409,
            "این واحد دارای وابستگی ثبت‌شده است؛ حذف فیزیکی انجام نشد.",
        )

    return {
        "ok": True,
        "deleted": True,
        "deactivated": False,
    }


@router.get("/api/master-data/p/{product_id}/units")
async def product_units_get(
    product_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    product = await session.get(InvProduct, product_id)
    if product is None:
        raise HTTPException(404, "کالا پیدا نشد.")

    rows = (
        await session.execute(
            select(InventoryProductUnit, InventoryUnit)
            .join(
                InventoryUnit,
                InventoryUnit.code == InventoryProductUnit.unit_code,
            )
            .where(InventoryProductUnit.product_id == product_id)
            .order_by(
                InventoryProductUnit.is_base.desc(),
                InventoryUnit.name,
            )
        )
    ).all()

    result = []
    for mapping, unit in rows:
        item = _unit_payload(unit)
        item.update({
            "factor_to_base": plain_decimal_string(mapping.factor_to_base),
            "is_base": bool(mapping.is_base),
            "mapping_active": bool(mapping.is_active),
        })
        result.append(item)

    return {"product_id": product_id, "units": result}


@router.put("/api/master-data/p/{product_id}/units")
async def product_units_update(
    product_id: int,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    if set(body) - {"base_unit_code", "alternatives"}:
        raise HTTPException(400, "ساختار اطلاعات واحدهای کالا معتبر نیست.")

    product = await session.get(
        InvProduct,
        product_id,
        with_for_update=True,
    )
    if product is None:
        raise HTTPException(404, "کالا پیدا نشد.")

    base_unit = await _resolve_inventory_unit(
        session,
        unit_code=body.get("base_unit_code"),
    )

    raw_alternatives = body.get("alternatives", [])
    if not isinstance(raw_alternatives, list):
        raise HTTPException(400, "فهرست واحدهای جایگزین معتبر نیست.")

    if len(raw_alternatives) > 100:
        raise HTTPException(400, "تعداد واحدهای جایگزین بیش از حد مجاز است.")

    alternative_codes = []
    prepared = [(base_unit, Decimal("1"), True)]

    for index, raw in enumerate(raw_alternatives, start=1):
        if not isinstance(raw, dict):
            raise HTTPException(400, f"ساختار واحد جایگزین ردیف {index} معتبر نیست.")

        code = str(raw.get("unit_code") or "").strip()
        if not code or code == base_unit.code or code in alternative_codes:
            raise HTTPException(
                400,
                f"واحد جایگزین ردیف {index} تکراری یا نامعتبر است.",
            )

        unit = await _resolve_inventory_unit(session, unit_code=code)

        automatic_factor = None
        if (
            unit.dimension == base_unit.dimension
            and unit.reference_factor is not None
            and base_unit.reference_factor is not None
        ):
            automatic_factor = (
                Decimal(unit.reference_factor)
                / Decimal(base_unit.reference_factor)
            ).quantize(Decimal("0.000000000001"))

        supplied_factor = raw.get("factor_to_base")

        if automatic_factor is not None:
            factor = automatic_factor
        elif supplied_factor not in (None, ""):
            factor = _unit_positive_decimal(supplied_factor)
        else:
            raise HTTPException(
                400,
                (
                    f"برای واحد «{unit.name}» نسبت تبدیل خودکار وجود ندارد؛ "
                    "ضریب اختصاصی همین کالا را وارد کنید."
                ),
            )

        alternative_codes.append(code)
        prepared.append((unit, factor, False))

    existing = (
        await session.scalars(
            select(InventoryProductUnit)
            .where(InventoryProductUnit.product_id == product_id)
            .with_for_update()
        )
    ).all()

    current_base = next((item for item in existing if item.is_base), None)
    if (
        current_base is not None
        and current_base.unit_code != base_unit.code
        and await _product_has_unit_history(session, product_id)
    ):
        raise HTTPException(
            409,
            "این کالا سابقه سند یا گردش انبار دارد؛ تغییر واحد پایه نیازمند سند تبدیل موجودی است.",
        )

    desired_codes = {unit.code for unit, _, _ in prepared}
    existing_by_code = {item.unit_code: item for item in existing}

    # Release the partial unique index before assigning the new base.
    for old in existing:
        if old.is_base:
            old.is_base = False
    await session.flush()

    for old in existing:
        if old.unit_code not in desired_codes:
            # Keep historical unit references valid for old document lines.
            # Removed mappings are retained as inactive and can be re-enabled.
            old.is_active = False
            old.is_base = False

    for unit, factor, is_base in prepared:
        mapping = existing_by_code.get(unit.code)
        if mapping is None:
            mapping = InventoryProductUnit(
                product_id=product_id,
                unit_code=unit.code,
                factor_to_base=factor,
                is_base=is_base,
                is_active=True,
            )
            session.add(mapping)
        else:
            mapping.factor_to_base = factor
            mapping.is_base = is_base
            mapping.is_active = True

    data = dict(product.data) if isinstance(product.data, dict) else {}
    data["unit"] = base_unit.name
    product.data = data
    product.updated_at = func.now()

    await session.commit()

    return {
        "ok": True,
        "product_id": product_id,
        "base_unit": _unit_payload(base_unit),
        "alternatives": [
            {
                **_unit_payload(unit),
                "factor_to_base": plain_decimal_string(factor),
                "is_base": is_base,
            }
            for unit, factor, is_base in prepared
            if not is_base
        ],
    }


@router.get("/api/product-categories")
async def product_categories_list(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    categories = await list_product_categories(
        session,
        active_only=False,
    )
    return {
        "categories": [_category_payload(item) for item in categories]
    }


@router.post("/api/product-categories")
async def product_category_create(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    name = str(body.get("name") or "").strip()
    if not name or len(name) > 80:
        raise HTTPException(400, "نام دسته‌بندی باید بین ۱ تا ۸۰ نویسه باشد.")

    try:
        prefix = normalize_product_category(body.get("code_prefix"))
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    is_tracked = body.get("is_tracked")
    if not isinstance(is_tracked, bool):
        raise HTTPException(400, "نوع دسته‌بندی باید مشخص شود.")

    if await session.get(ProductCategory, prefix):
        raise HTTPException(409, "این پیشوند قبلاً استفاده شده است.")

    category = ProductCategory(
        code_prefix=prefix,
        name=name,
        is_tracked=is_tracked,
        is_active=True,
    )
    session.add(category)

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            409,
            "نام یا پیشوند این دسته‌بندی قبلاً ثبت شده است.",
        )

    return {"ok": True, "category": _category_payload(category)}


@router.patch("/api/product-categories/{prefix}")
async def product_category_update(
    prefix: str,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    try:
        prefix = normalize_product_category(prefix)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    allowed = {"name", "is_active"}
    if not body or set(body) - allowed:
        raise HTTPException(
            400,
            "فقط تغییر نام یا وضعیت دسته‌بندی مجاز است.",
        )

    category = await session.get(
        ProductCategory,
        prefix,
        with_for_update=True,
    )
    if category is None:
        raise HTTPException(404, "دسته‌بندی پیدا نشد.")

    if "name" in body:
        name = str(body.get("name") or "").strip()
        if not name or len(name) > 80:
            raise HTTPException(
                400,
                "نام دسته‌بندی باید بین ۱ تا ۸۰ نویسه باشد.",
            )
        category.name = name

    if "is_active" in body:
        if not isinstance(body["is_active"], bool):
            raise HTTPException(400, "وضعیت فعال‌بودن معتبر نیست.")
        category.is_active = body["is_active"]

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "این نام دسته‌بندی قبلاً ثبت شده است.")

    return {"ok": True, "category": _category_payload(category)}


def _category_payload(record):
    return {
        "code_prefix": record.code_prefix,
        "name": record.name,
        "is_tracked": bool(record.is_tracked),
        "is_active": bool(record.is_active),
    }


def _master_payload(record, kind, category_labels=None):
    data = record.data if isinstance(record.data, dict) else {}
    result = {
        "id": record.id,
        "name": data.get("name") or record.name,
        "is_active": data.get("is_active", True) is not False,
        "legacy_names": data.get("legacy_names") or [],
    }
    if kind == "c":
        result.update({
            "phone": data.get("phone") or "",
            "addr": data.get("addr") or "",
            "web_account_linked": record.web_account_id is not None,
        })
    else:
        result.update({
            "unit": data.get("unit") or "",
            "price": plain_decimal_string(data.get("sale_price") or data.get("price") or "0"),
            "sale_price": plain_decimal_string(data.get("sale_price") or data.get("price") or "0"),
            "purchase_price": plain_decimal_string(data.get("purchase_price") or "0"),
            "track_inventory": data.get("track_inventory", False),
            "min_stock": data.get("min_stock") or "0",
            "code": record.code,
            "category": record.category,
            "category_label": (category_labels or {}).get(
                record.category, record.category
            ),
        })
    return result


async def _master_is_referenced(session, kind, record):
    data = record.data if isinstance(record.data, dict) else {}
    names = {
        _master_key(record.name),
        _master_key(data.get("name")),
    }
    names.update(
        _master_key(x)
        for x in data.get("legacy_names", [])
        if isinstance(x, str)
    )
    names.discard("")

    if kind == "p":
        movement = await session.scalar(
            select(InventoryMovement.id)
            .where(InventoryMovement.product_id == record.id)
            .limit(1)
        )
        document_line = await session.scalar(
            select(InventoryDocumentLine.id)
            .where(InventoryDocumentLine.product_id == record.id)
            .limit(1)
        )
        if movement or document_line:
            return True
    else:
        linked_invoice = await session.scalar(
            select(Invoice.id)
            .where(Invoice.customer_id == record.id)
            .limit(1)
        )
        if linked_invoice or record.web_account_id is not None:
            return True

    invoice_data = (
        await session.scalars(select(Invoice.data))
    ).all()

    for invoice in invoice_data:
        if not isinstance(invoice, dict):
            continue

        if kind == "c":
            customer = invoice.get("cust")
            if isinstance(customer, dict):
                if _master_key(customer.get("name")) in names:
                    return True
        else:
            rows = invoice.get("rows")
            if isinstance(rows, list):
                if any(
                    isinstance(row, dict)
                    and _master_key(row.get("n")) in names
                    for row in rows
                ):
                    return True

    return False


@router.get("/api/master-data")
async def master_data_list(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    customers = (
        await session.scalars(select(InvCustomer).order_by(InvCustomer.name))
    ).all()
    products = (
        await session.scalars(select(InvProduct).order_by(InvProduct.name))
    ).all()

    categories = await list_product_categories(
        session,
        active_only=False,
    )
    category_labels = {
        item.code_prefix: item.name for item in categories
    }

    units = (
        await session.scalars(
            select(InventoryUnit).order_by(
                InventoryUnit.dimension, InventoryUnit.name
            )
        )
    ).all()

    base_mappings = (
        await session.scalars(
            select(InventoryProductUnit).where(
                InventoryProductUnit.is_base.is_(True)
            )
        )
    ).all()
    base_by_product = {
        int(item.product_id): item.unit_code for item in base_mappings
    }

    product_payloads = []
    for product in products:
        item = _master_payload(product, "p", category_labels)
        item["unit_code"] = base_by_product.get(int(product.id), "")
        product_payloads.append(item)

    return {
        "customers": [_master_payload(x, "c") for x in customers],
        "products": product_payloads,
        "categories": [_category_payload(x) for x in categories],
        "units": [_unit_payload(x) for x in units],
    }


@router.post("/api/master-data/{kind}")
async def master_data_create(
    kind: str,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    models = {"c": InvCustomer, "p": InvProduct}
    if kind not in models:
        raise HTTPException(404, "نوع اطلاعات پایه معتبر نیست.")

    raw_id = body.get("id")
    if isinstance(raw_id, bool):
        raise HTTPException(400, "شناسه معتبر نیست.")
    try:
        oid = int(raw_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "شناسه معتبر نیست.")

    if oid <= 0 or await session.get(models[kind], oid):
        raise HTTPException(409, "شناسه نامعتبر یا تکراری است.")

    name = str(body.get("name") or "").strip()
    if not name or len(name) > 200:
        raise HTTPException(400, "نام باید بین ۱ تا ۲۰۰ نویسه باشد.")

    if kind == "c":
        data = {
            "name": name,
            "phone": str(body.get("phone") or "").strip()[:40],
            "addr": str(body.get("addr") or "").strip()[:1000],
            "is_active": True,
            "legacy_names": [],
        }
        record = InvCustomer(id=oid, name=name, data=data)
    else:
        try:
            category = normalize_product_category(body.get("category"))
            category_record = await get_product_category(
                session,
                category,
                allow_inactive=False,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc))

        # New products must use an active catalog unit.
        unit_record = await _resolve_inventory_unit(
            session,
            unit_code=body.get("unit_code"),
            unit_name=body.get("unit"),
        )

        # Inventory behavior comes from the database category definition.
        tracked = bool(category_record.is_tracked)

        code = await next_product_code(session, category)

        data = {
            "name": name,
            "unit": unit_record.name,
            "price": plain_decimal_string(round_rial(body.get("sale_price", body.get("price")) or "0")),
            "sale_price": plain_decimal_string(round_rial(body.get("sale_price", body.get("price")) or "0")),
            "purchase_price": plain_decimal_string(round_rial(body.get("purchase_price") or "0")),
            "purchase_price_manual": plain_decimal_string(round_rial(body.get("purchase_price") or "0")),
            "track_inventory": tracked,
            "min_stock": (
                str(body.get("min_stock") or "0").strip()
                if tracked else "0"
            ),
            "is_active": True,
            "legacy_names": [],
        }
        record = InvProduct(
            id=oid,
            name=name,
            data=data,
            code=code,
            category=category,
        )

    session.add(record)
    if kind == "p":
        await session.flush()
        session.add(
            InventoryProductUnit(
                product_id=record.id,
                unit_code=unit_record.code,
                factor_to_base=Decimal("1"),
                is_base=True,
                is_active=True,
            )
        )
        await session.flush()
        from src.admin.routers.product_pricing import sync_latest_purchase_prices
        await sync_latest_purchase_prices(session, {record.id})
    await session.commit()

    labels = {}
    if kind == "p":
        category_record = await session.get(
            ProductCategory, record.category
        )
        if category_record:
            labels[record.category] = category_record.name

    return {
        "ok": True,
        "record": _master_payload(record, kind, labels),
    }


@router.patch("/api/master-data/{kind}/{oid}")
async def master_data_update(
    kind: str,
    oid: int,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    models = {"c": InvCustomer, "p": InvProduct}
    if kind not in models:
        raise HTTPException(404, "نوع اطلاعات پایه معتبر نیست.")

    record = await session.get(models[kind], oid, with_for_update=True)
    if record is None:
        raise HTTPException(404, "رکورد موردنظر پیدا نشد.")

    data = dict(record.data) if isinstance(record.data, dict) else {}

    body = dict(body)
    if kind == "p" and "unit_code" in body:
        if "unit" in body:
            raise HTTPException(400, "فقط یکی از unit یا unit_code باید ارسال شود.")
        selected_unit = await _resolve_inventory_unit(
            session,
            unit_code=body.get("unit_code"),
        )
        body["unit"] = selected_unit.name
        body.pop("unit_code", None)

    original_names = [record.name, data.get("name")]
    previous_aliases = data.get("legacy_names")
    if isinstance(previous_aliases, list):
        original_names.extend(previous_aliases)
    name_changed = False
    allowed = (
        {"name", "phone", "addr", "is_active"}
        if kind == "c"
        else {
            "name", "unit", "price", "sale_price", "purchase_price",
            "track_inventory", "min_stock", "is_active", "category"
        }
    )

    if set(body) - allowed:
        raise HTTPException(400, "فیلد ارسالی مجاز نیست.")

    if "name" in body:
        name = str(body.get("name") or "").strip()
        if not name or len(name) > 200:
            raise HTTPException(400, "نام باید بین ۱ تا ۲۰۰ نویسه باشد.")

        old_name = str(data.get("name") or record.name).strip()
        name_changed = _master_key(old_name) != _master_key(name)
        if name_changed:
            aliases = list(data.get("legacy_names") or [])
            if old_name and all(_master_key(x) != _master_key(old_name) for x in aliases):
                aliases.append(old_name)
            data["legacy_names"] = aliases[-50:]

        data["name"] = name
        record.name = name

    for key in allowed - {"name", "is_active"}:
        if key not in body:
            continue
        value = body[key]
        if kind == "p" and key == "category":
            try:
                new_category = normalize_product_category(value)

                if new_category == record.category:
                    category_record = await get_product_category(
                        session,
                        new_category,
                        allow_inactive=True,
                    )
                else:
                    category_record = await get_product_category(
                        session,
                        new_category,
                        allow_inactive=False,
                    )
            except ValueError as exc:
                raise HTTPException(400, str(exc))

            if new_category != record.category:
                old_category_record = await session.get(
                    ProductCategory,
                    record.category,
                )
                was_tracked = (
                    bool(old_category_record.is_tracked)
                    if old_category_record is not None
                    else (
                        data.get("track_inventory") is True
                        or str(data.get("track_inventory") or "")
                        .strip().lower() in {"1", "true", "yes", "on"}
                    )
                )
                will_be_tracked = bool(category_record.is_tracked)

                if was_tracked and not will_be_tracked:
                    has_history = await session.scalar(
                        select(InventoryMovement.id)
                        .where(InventoryMovement.product_id == oid)
                        .limit(1)
                    )
                    if has_history:
                        raise HTTPException(
                            409,
                            "کالایی که سابقه گردش انبار دارد، نمی‌تواند به خدمت تبدیل شود.",
                        )

                record.category = new_category
                record.code = await next_product_code(
                    session,
                    new_category,
                )

            data["track_inventory"] = bool(category_record.is_tracked)
            if not category_record.is_tracked:
                data["min_stock"] = "0"
            continue

        if kind == "p" and key == "unit":
            unit_record = await _resolve_inventory_unit(
                session,
                unit_name=value,
            )
            await _set_product_base_unit(session, record, unit_record)
            value = unit_record.name

        if key == "track_inventory":
            # Kept for compatibility with older clients.
            # The category definition is authoritative.
            continue

        elif key in {"phone", "addr", "unit", "price", "sale_price", "purchase_price", "min_stock"}:
            if key in {"price", "sale_price", "purchase_price"}:
                value = plain_decimal_string(round_rial(value or "0"))
                if key == "purchase_price":
                    current_price = plain_decimal_string(data.get("purchase_price") or "0")
                    if value != current_price or data.get("purchase_price_manual") is None:
                        data["purchase_price_manual"] = value
                    data["purchase_price"] = value
                else:
                    data["sale_price"] = value
                    data["price"] = value
                continue
            value = str(value or "").strip()
            maximum = 1000 if key == "addr" else 100 if key == "min_stock" else 40
            value = value[:maximum]
        data[key] = value

    if "is_active" in body:
        active = body["is_active"]
        if not isinstance(active, bool):
            raise HTTPException(400, "وضعیت فعال‌بودن معتبر نیست.")

        if kind == "p" and not active:
            balances = (
                await session.execute(
                    select(
                        InventoryMovement.warehouse,
                        func.coalesce(func.sum(InventoryMovement.quantity_delta), 0),
                    )
                    .where(InventoryMovement.product_id == oid)
                    .group_by(InventoryMovement.warehouse)
                )
            ).all()
            if any(Decimal(balance or 0) != 0 for _, balance in balances):
                raise HTTPException(
                    409,
                    "تا زمانی که موجودی کالا صفر نشده، غیرفعال‌سازی ممکن نیست.",
                )

        data["is_active"] = active

    if kind == "p":
        category_record = await session.get(
            ProductCategory,
            record.category,
        )
        if category_record is None:
            raise HTTPException(
                409,
                "دسته‌بندی فعلی کالا در اطلاعات پایه وجود ندارد.",
            )

        data["track_inventory"] = bool(category_record.is_tracked)
        if not category_record.is_tracked:
            data["min_stock"] = "0"

    record.data = data
    record.updated_at = func.now()
    if kind == "p":
        await session.flush()
        from src.admin.routers.product_pricing import sync_latest_purchase_prices
        await sync_latest_purchase_prices(session, {oid})
    synced_invoices = 0
    if name_changed:
        if kind == "c":
            synced_invoices = await sync_customer_invoice_names(
                session, oid, original_names, record.name
            )
        else:
            synced_invoices = await sync_product_invoice_names(
                session, oid, original_names, record.name
            )
    await session.commit()

    labels = {}
    if kind == "p":
        category_record = await session.get(
            ProductCategory,
            record.category,
        )
        if category_record:
            labels[record.category] = category_record.name

    return {
        "ok": True,
        "record": _master_payload(record, kind, labels),
        "synced_invoices": synced_invoices,
    }


@router.delete("/api/master-data/{kind}/{oid}")
async def master_data_delete(
    kind: str,
    oid: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    _master_auth(request)

    models = {"c": InvCustomer, "p": InvProduct}
    if kind not in models:
        raise HTTPException(404, "نوع اطلاعات پایه معتبر نیست.")

    record = await session.get(models[kind], oid, with_for_update=True)
    if record is None:
        return {"ok": True, "deleted": True}

    referenced = await _master_is_referenced(session, kind, record)

    if kind == "p":
        balances = (
            await session.execute(
                select(
                    InventoryMovement.warehouse,
                    func.coalesce(func.sum(InventoryMovement.quantity_delta), 0),
                )
                .where(InventoryMovement.product_id == oid)
                .group_by(InventoryMovement.warehouse)
            )
        ).all()

        if any(Decimal(balance or 0) != 0 for _, balance in balances):
            raise HTTPException(
                409,
                "این کالا موجودی دارد؛ ابتدا موجودی آن را تعیین تکلیف کنید.",
            )

    if referenced:
        data = dict(record.data) if isinstance(record.data, dict) else {}
        data["is_active"] = False
        record.data = data
        record.updated_at = func.now()
        await session.commit()
        return {"ok": True, "deleted": False, "deactivated": True}

    await session.delete(record)
    await session.commit()
    return {"ok": True, "deleted": True, "deactivated": False}

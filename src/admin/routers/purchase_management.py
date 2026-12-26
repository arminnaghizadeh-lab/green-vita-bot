from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.numeric import plain_decimal_string, round_rial
from src.inventory.units import resolve_product_unit

from src.admin.auth import SESSION_KEY, require_authentication
from src.admin.dependencies import get_session
from src.db.models.inventory import (
    InventoryDocument,
    InventoryDocumentLine,
    InventoryMovement,
    InventoryWarehouse,
)
from src.invoices.models import InvProduct, ProductCategory

router = APIRouter()
templates = Jinja2Templates(directory="src/admin/templates")

DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)


def page_auth(request):
    return require_authentication(request)


def api_auth(request):
    if not request.session.get(SESSION_KEY):
        raise HTTPException(401, "نشست مدیر معتبر نیست.")


def product_data(product):
    return product.data if isinstance(product.data, dict) else {}


async def product_is_tracked(session, product):
    category = await session.get(ProductCategory, product.category)
    if category is not None:
        return bool(category.is_tracked)
    value = product_data(product).get("track_inventory")
    return value is True or str(value or "").lower() in ("1", "true", "yes", "on")


async def locked_products(session, ids):
    rows = await session.scalars(
        select(InvProduct)
        .where(InvProduct.id.in_(ids))
        .order_by(InvProduct.id)
        .with_for_update()
    )
    products = list(rows)
    result = {p.id: p for p in products}
    if len(result) != len(set(ids)):
        raise HTTPException(404, "یک یا چند کالا در فهرست محصولات پیدا نشد.")
    return result


def decimal_value(value, label="مقدار", allow_zero=False):
    raw = str(value if value is not None else "0").translate(DIGITS)
    raw = raw.replace(",", "").replace("٬", "").replace("،", "").replace(" ", "")
    try:
        number = Decimal(raw or "0")
    except InvalidOperation:
        raise HTTPException(400, f"{label} معتبر نیست.")
    if not number.is_finite():
        raise HTTPException(400, f"{label} معتبر نیست.")
    if number < 0 or (number == 0 and not allow_zero):
        raise HTTPException(400, f"{label} باید مثبت باشد.")
    if number.as_tuple().exponent < -3:
        raise HTTPException(400, f"{label} حداکثر سه رقم اعشار می‌تواند داشته باشد.")
    return number.quantize(Decimal("0.001"))


def money(value):
    return round_rial(value)


def valid_date(value):
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError):
        raise HTTPException(400, "تاریخ معتبر نیست.")


async def stock_balance(session, product_id, warehouse):
    value = await session.scalar(
        select(func.coalesce(func.sum(InventoryMovement.quantity_delta), 0))
        .where(
            InventoryMovement.product_id == product_id,
            InventoryMovement.warehouse == warehouse,
        )
    )
    return Decimal(value or 0)


def json_document(doc):
    return {
        "id": doc.id,
        "document_no": doc.document_no,
        "document_type": doc.document_type,
        "document_date": doc.document_date.isoformat(),
        "party_name": doc.party_name or "",
        "description": doc.description or "",
        "total_amount": str(doc.total_amount or 0),
        "status": doc.status,
    }


@router.get("/purchases/{document_id}/", include_in_schema=False)
async def purchase_detail_page(document_id: int, request: Request):
    redirect = page_auth(request)
    if redirect:
        return redirect
    return RedirectResponse(
        f"/admin/invoices?mode=purchase&invoice_id={document_id}",
        status_code=302,
    )


@router.get("/api/purchases/{document_id}")
async def purchase_detail_api(
    document_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    doc = await session.scalar(
        select(InventoryDocument).where(
            InventoryDocument.id == document_id,
            InventoryDocument.document_type == "purchase",
        )
    )
    if doc is None:
        raise HTTPException(404, "فاکتور خرید پیدا نشد.")

    lines = (
        await session.scalars(
            select(InventoryDocumentLine)
            .where(InventoryDocumentLine.document_id == doc.id)
            .order_by(InventoryDocumentLine.line_no)
        )
    ).all()

    movements = (
        await session.scalars(
            select(InventoryMovement)
            .where(
                InventoryMovement.source_type.in_(
                    ["purchase", "purchase_void", "purchase_edit"]
                ),
                InventoryMovement.source_id == doc.id,
            )
            .order_by(InventoryMovement.id)
        )
    ).all()

    warehouse_rows = (await session.scalars(select(InventoryWarehouse))).all()
    warehouse_names = {str(w.code): w.name for w in warehouse_rows}

    line_totals = {}
    for line in lines:
        key = (
            int(line.product_id),
            str(line.warehouse or "main"),
        )
        quantity = Decimal(
            line.base_quantity
            if line.base_quantity is not None
            else line.quantity
        )
        line_totals[key] = line_totals.get(key, Decimal("0")) + quantity

    movement_totals = {}
    for movement in movements:
        key = (
            int(movement.product_id),
            str(movement.warehouse),
        )
        quantity = Decimal(movement.quantity_delta)
        movement_totals[key] = (
            movement_totals.get(key, Decimal("0")) + quantity
        )

    line_totals = {k: v for k, v in line_totals.items() if v != 0}
    movement_totals = {
        k: v for k, v in movement_totals.items() if v != 0
    }

    integrity_ok = bool(lines) and line_totals == movement_totals
    result_lines = []

    for line in lines:
        warehouse = str(line.warehouse or "main")
        base_quantity = (
            line.base_quantity
            if line.base_quantity is not None
            else line.quantity
        )

        result_lines.append({
            "line_no": line.line_no,
            "product_id": line.product_id,
            "product_name": line.product_name,
            "unit": line.unit or "",
            "quantity": plain_decimal_string(line.quantity),
            "unit_price": plain_decimal_string(line.unit_price),
            "line_total": plain_decimal_string(line.line_total),
            "unit_code": line.unit_code or "",
            "base_unit_code": line.base_unit_code or "",
            "base_unit": line.base_unit or "",
            "unit_factor_to_base": plain_decimal_string(
                line.unit_factor_to_base or 1
            ),
            "base_quantity": plain_decimal_string(base_quantity),
            "warehouse": warehouse,
            "warehouse_name": warehouse_names.get(
                warehouse, warehouse
            ),
        })

    return {
        "document": json_document(doc),
        "lines": result_lines,
        "integrity_ok": integrity_ok,
        "can_edit": doc.status == "posted" and integrity_ok,
    }


@router.put("/api/purchases/{document_id}")
async def update_purchase(
    document_id: int,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    try:
        doc = await session.scalar(
            select(InventoryDocument)
            .where(
                InventoryDocument.id == document_id,
                InventoryDocument.document_type == "purchase",
            )
            .with_for_update()
        )
        if doc is None:
            raise HTTPException(404, "فاکتور خرید پیدا نشد.")
        if doc.status != "posted":
            raise HTTPException(409, "فاکتور باطل‌شده قابل ویرایش نیست.")

        supplier = str(body.get("supplier_name") or "").strip()
        if not supplier:
            raise HTTPException(400, "نام تأمین‌کننده را وارد کنید.")

        document_date = valid_date(body.get("document_date"))
        raw_lines = body.get("lines")
        if not isinstance(raw_lines, list) or not raw_lines:
            raise HTTPException(400, "فاکتور باید حداقل یک ردیف کالا داشته باشد.")

        ids = []
        for raw in raw_lines:
            if not isinstance(raw, dict):
                raise HTTPException(400, "ساختار یکی از ردیف‌های فاکتور معتبر نیست.")
            try:
                product_id = int(raw.get("product_id") or 0)
            except (TypeError, ValueError):
                product_id = 0
            if product_id <= 0:
                raise HTTPException(400, "کالای یکی از ردیف‌ها مشخص نیست.")
            ids.append(product_id)

        old_lines = (
            await session.scalars(
                select(InventoryDocumentLine)
                .where(InventoryDocumentLine.document_id == doc.id)
                .order_by(InventoryDocumentLine.line_no)
                .with_for_update()
            )
        ).all()

        old_movements = (
            await session.scalars(
                select(InventoryMovement)
                .where(
                    InventoryMovement.source_type.in_(
                        ["purchase", "purchase_void", "purchase_edit"]
                    ),
                    InventoryMovement.source_id == doc.id,
                )
                .order_by(InventoryMovement.id)
                .with_for_update()
            )
        ).all()

        # The effective effect of this purchase is the net sum of all
        # original and correction movements, not just the first purchase row.
        old_totals = {}
        for movement in old_movements:
            key = (
                int(movement.product_id),
                str(movement.warehouse),
            )
            quantity = Decimal(movement.quantity_delta)
            old_totals[key] = old_totals.get(key, Decimal("0")) + quantity

        line_totals = {}
        for line in old_lines:
            key = (
                int(line.product_id),
                str(line.warehouse or "main"),
            )
            quantity = Decimal(
                line.base_quantity
                if line.base_quantity is not None
                else line.quantity
            )
            line_totals[key] = (
                line_totals.get(key, Decimal("0")) + quantity
            )

        normalized_old_totals = {
            k: v for k, v in old_totals.items() if v != 0
        }
        normalized_line_totals = {
            k: v for k, v in line_totals.items() if v != 0
        }
        if normalized_old_totals != normalized_line_totals:
            raise HTTPException(
                409,
                "مجموع ردیف‌های فاکتور با گردش مؤثر انبار مطابقت ندارد؛ "
                "ویرایش برای جلوگیری از تغییر اشتباه موجودی متوقف شد.",
            )

        all_ids = sorted(set(ids) | {line.product_id for line in old_lines})
        products = await locked_products(session, all_ids)

        warehouse_codes = {
            str(raw.get("warehouse") or "main").strip() for raw in raw_lines
        }
        warehouse_rows = (
            await session.scalars(
                select(InventoryWarehouse)
                .where(InventoryWarehouse.code.in_(warehouse_codes))
                .with_for_update()
            )
        ).all()
        warehouse_map = {str(w.code): w for w in warehouse_rows}

        if len(warehouse_map) != len(warehouse_codes):
            raise HTTPException(400, "یکی از انبارهای انتخاب‌شده وجود ندارد.")
        if any(not w.is_active for w in warehouse_map.values()):
            raise HTTPException(400, "انبار انتخاب‌شده غیرفعال است.")

        prepared = []
        new_totals = {}
        total = Decimal("0")

        for index, raw in enumerate(raw_lines, start=1):
            product = products[int(raw["product_id"])]
            if not await product_is_tracked(session, product):
                raise HTTPException(400, f"«{product.name}» کالای انباردار نیست.")

            data = product_data(product)
            warehouse = str(raw.get("warehouse") or "main").strip()
            quantity = decimal_value(raw.get("quantity"), "تعداد")
            price = round_rial(decimal_value(raw.get("unit_price"), "قیمت خرید", True))

            entered_unit = str(
                raw.get("unit") or data.get("unit") or ""
            )[:40]
            resolved_unit = await resolve_product_unit(
                session,
                product,
                quantity,
                unit_code=raw.get("unit_code"),
                unit_name=entered_unit,
                unit_price=price,
            )

            line_total = money(quantity * price)
            base_cost = resolved_unit["base_unit_cost"]
            base_quantity = resolved_unit["base_quantity"]

            key = (product.id, warehouse)
            new_totals[key] = (
                new_totals.get(key, Decimal("0")) + base_quantity
            )
            total += line_total

            prepared.append({
                "product": product,
                "name": str(data.get("name") or product.name)[:200],
                "unit": resolved_unit["unit"],
                "unit_code": resolved_unit["unit_code"],
                "base_unit_code": resolved_unit["base_unit_code"],
                "base_unit": resolved_unit["base_unit"],
                "unit_factor_to_base": resolved_unit["unit_factor_to_base"],
                "base_quantity": base_quantity,
                "quantity": quantity,
                "price": price,
                "cost": base_cost,
                "base_cost": base_cost,
                "line_total": line_total,
                "warehouse": warehouse,
                "description": str(
                    raw.get("description") or raw.get("d") or ""
                )[:2000],
            })

        for key in set(old_totals) | set(new_totals):
            product_id, warehouse = key
            current = await stock_balance(session, product_id, warehouse)
            projected = (
                current - old_totals.get(key, Decimal("0"))
                + new_totals.get(key, Decimal("0"))
            )
            if projected < 0:
                raise HTTPException(
                    409,
                    detail=(
                        f"موجودی «{products[product_id].name}» در انبار "
                        f"«{warehouse}» پس از ویرایش منفی می‌شود: {projected}"
                    ),
                )

        # Keep the historical ledger immutable. Reverse every previous
        # effect exactly, then append the newly requested base-unit effects.
        for line in old_lines:
            await session.delete(line)
        await session.flush()

        next_source_line = max(
            (int(m.source_line or 0) for m in old_movements),
            default=0,
        )

        for movement in old_movements:
            next_source_line += 1
            session.add(
                InventoryMovement(
                    product_id=movement.product_id,
                    product_name=movement.product_name,
                    movement_date=date.today(),
                    warehouse=movement.warehouse,
                    quantity_delta=-Decimal(movement.quantity_delta),
                    unit_cost=movement.unit_cost,
                    source_type="purchase_edit",
                    source_id=doc.id,
                    source_line=next_source_line,
                    description=(
                        f"خنثی‌سازی گردش قبلی خرید {doc.document_no}"
                    ),
                )
            )

        for index, item in enumerate(prepared, start=1):
            product = item["product"]
            name = item["name"]

            session.add(
                InventoryDocumentLine(
                    document_id=doc.id,
                    line_no=index,
                    product_id=product.id,
                    product_name=name,
                    unit=item["unit"],
                    warehouse=item["warehouse"],
                    description=item["description"],
                    quantity=item["quantity"],
                    unit_price=item["price"],
                    unit_cost=item["base_cost"],
                    line_total=item["line_total"],
                    unit_code=item["unit_code"],
                    base_unit_code=item["base_unit_code"],
                    base_unit=item["base_unit"],
                    unit_factor_to_base=item["unit_factor_to_base"],
                    base_quantity=item["base_quantity"],
                )
            )

            next_source_line += 1
            session.add(
                InventoryMovement(
                    product_id=product.id,
                    product_name=name,
                    movement_date=document_date,
                    warehouse=item["warehouse"],
                    quantity_delta=item["base_quantity"],
                    unit_cost=item["base_cost"],
                    source_type="purchase_edit",
                    source_id=doc.id,
                    source_line=next_source_line,
                    description=f"اعمال ویرایش خرید {doc.document_no}",
                )
            )

        doc.document_date = document_date
        doc.party_name = supplier[:200]
        doc.description = str(body.get("description") or "").strip()[:2000] or None
        doc.total_amount = money(total)

        invoice_data = (
            dict(doc.invoice_data)
            if isinstance(doc.invoice_data, dict)
            else {}
        )
        customer_snapshot = (
            dict(invoice_data.get("cust") or {})
            if isinstance(invoice_data.get("cust"), dict)
            else {}
        )
        customer_snapshot["name"] = supplier[:200]

        invoice_data.update({
            "date": document_date.isoformat(),
            "status": "final",
            "cust": customer_snapshot,
            "rows": [
                {
                    "n": item["name"],
                    "q": plain_decimal_string(item["quantity"]),
                    "u": item["unit"],
                    "p": plain_decimal_string(item["price"]),
                    "d": item["description"],
                    "warehouse": item["warehouse"],
                    "product_id": item["product"].id,
                    "unit_code": item["unit_code"],
                    "base_unit_code": item["base_unit_code"],
                    "base_unit": item["base_unit"],
                    "unit_factor_to_base": plain_decimal_string(
                        item["unit_factor_to_base"]
                    ),
                    "base_quantity": plain_decimal_string(
                        item["base_quantity"]
                    ),
                }
                for item in prepared
            ],
        })
        doc.invoice_data = invoice_data

        await session.flush()
        from src.admin.routers.product_pricing import sync_latest_purchase_prices
        await sync_latest_purchase_prices(session, all_ids)
        await session.commit()

    except Exception:
        await session.rollback()
        raise

    return {
        "ok": True,
        "document": json_document(doc),
        "message": "فاکتور خرید اصلاح شد و گردش انبار به‌روزرسانی شد.",
    }

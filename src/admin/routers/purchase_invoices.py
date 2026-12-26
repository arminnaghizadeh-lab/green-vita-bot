
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.numeric import plain_decimal_string, round_rial
from src.inventory.units import resolve_product_unit

from src.admin.auth import SESSION_KEY
from src.admin.dependencies import get_session
from src.db.models.inventory import (
    InventoryDocument,
    InventoryDocumentLine,
    InventoryMovement,
    InventoryProductUnit,
    InventorySupplier,
    InventoryUnit,
    InventoryWarehouse,
)
from src.invoices.models import InvProduct, ProductCategory
from src.invoices.product_codes import list_product_categories


router = APIRouter(prefix="/api/purchase-invoices")

_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)


def api_auth(request: Request) -> None:
    if not request.session.get(SESSION_KEY):
        raise HTTPException(401, "نشست مدیر معتبر نیست.")


def name_key(value) -> str:
    return " ".join(
        str(value or "").translate(_DIGITS).casefold().split()
    )


def decimal_value(
    value,
    label="مقدار",
    allow_zero=False,
    max_scale=3,
) -> Decimal:
    raw = str(value if value is not None else "0").translate(_DIGITS)
    for char in (",", "٬", "،", "\u00a0", " "):
        raw = raw.replace(char, "")

    try:
        number = Decimal(raw or "0")
    except InvalidOperation as exc:
        raise HTTPException(400, f"{label} معتبر نیست.") from exc

    if not number.is_finite():
        raise HTTPException(400, f"{label} معتبر نیست.")

    if number < 0 or (number == 0 and not allow_zero):
        raise HTTPException(400, f"{label} باید مثبت باشد.")

    if number.as_tuple().exponent < -max_scale:
        raise HTTPException(
            400,
            f"{label} حداکثر {max_scale} رقم اعشار می‌تواند داشته باشد.",
        )

    quantum = Decimal("1").scaleb(-max_scale)
    return number.quantize(quantum)


def money(value) -> Decimal:
    return round_rial(value)


def jalali_to_gregorian(jy: int, jm: int, jd: int) -> date:
    jy += 1595
    days = (
        -355668
        + 365 * jy
        + (jy // 33) * 8
        + ((jy % 33 + 3) // 4)
        + jd
    )

    if jm < 7:
        days += (jm - 1) * 31
    else:
        days += (jm - 7) * 30 + 186

    gy = 400 * (days // 146097)
    days %= 146097

    if days > 36524:
        gy += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524

    if days >= 365:
        gy += days // 365
        days %= 365

    gd = days + 1
    leap = (gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0
    month_days = [
        31, 29 if leap else 28, 31, 30, 31, 30,
        31, 31, 30, 31, 30, 31,
    ]

    gm = 1
    while gm <= 12 and gd > month_days[gm - 1]:
        gd -= month_days[gm - 1]
        gm += 1

    if gm > 12:
        raise ValueError("تاریخ شمسی معتبر نیست.")

    return date(gy, gm, gd)


def parse_document_date(value) -> date:
    raw = str(value or "").translate(_DIGITS).strip()
    match = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", raw)

    if not match:
        raise HTTPException(400, "تاریخ فاکتور معتبر نیست.")

    year, month, day = map(int, match.groups())

    try:
        if year >= 1700:
            return date(year, month, day)
        return jalali_to_gregorian(year, month, day)
    except ValueError as exc:
        raise HTTPException(400, "تاریخ فاکتور معتبر نیست.") from exc


def supplier_json(item: InventorySupplier) -> dict:
    return {
        "id": item.id,
        "name": item.name,
        "phone": item.phone or "",
        "addr": item.address or "",
        "is_active": True,
        "legacy_names": [],
    }


def document_status(status: str) -> str:
    return {
        "draft": "draft",
        "posted": "final",
        "void": "void",
    }.get(status, status)


def document_json(doc: InventoryDocument) -> dict:
    return {
        "id": doc.id,
        "no": doc.document_no,
        "date": (
            (doc.invoice_data or {}).get("date")
            or doc.document_date.isoformat()
        ),
        "status": document_status(doc.status),
        "supplier_id": doc.supplier_id,
        "customer_id": doc.supplier_id,
        "cust": (doc.invoice_data or {}).get("cust") or {
            "name": doc.party_name or "",
            "phone": "",
            "addr": "",
        },
        "rows": [
            {
                **row,
                **{
                    key: plain_decimal_string(row[key])
                    for key in ("q", "p", "unit_price", "line_total")
                    if key in row
                },
            }
            for row in ((doc.invoice_data or {}).get("rows") or [])
            if isinstance(row, dict)
        ],
        "disc": (doc.invoice_data or {}).get("disc", "0"),
        "vat": (doc.invoice_data or {}).get("vat", "0"),
        "notes": (doc.invoice_data or {}).get("notes", ""),
        "description": doc.description or "",
    }


async def resolve_supplier(
    session: AsyncSession,
    body: dict,
) -> InventorySupplier:
    cust = body.get("cust")
    cust = cust if isinstance(cust, dict) else {}
    supplier_name = str(cust.get("name") or "").strip()

    if not supplier_name:
        raise HTTPException(400, "نام تأمین‌کننده را وارد کنید.")

    raw_id = body.get("supplier_id")
    if raw_id in (None, ""):
        raw_id = body.get("customer_id")

    if raw_id not in (None, ""):
        try:
            supplier_id = int(raw_id)
        except (TypeError, ValueError):
            raise HTTPException(400, "شناسه تأمین‌کننده معتبر نیست.")

        supplier = await session.scalar(
            select(InventorySupplier)
            .where(InventorySupplier.id == supplier_id)
            .with_for_update()
        )
        if supplier is None:
            raise HTTPException(404, "تأمین‌کننده پیدا نشد.")

        if name_key(supplier.name) != name_key(supplier_name):
            raise HTTPException(
                409,
                "نام تأمین‌کننده با پرونده انتخاب‌شده مطابقت ندارد.",
            )
        return supplier

    matches = (
        await session.scalars(
            select(InventorySupplier).where(
                func.lower(func.trim(InventorySupplier.name))
                == name_key(supplier_name)
            )
        )
    ).all()

    if len(matches) != 1:
        raise HTTPException(
            409,
            "پرونده تأمین‌کننده مشخص نیست؛ ابتدا تأمین‌کننده را ثبت یا انتخاب کنید.",
        )

    return matches[0]


async def prepare_lines(
    session: AsyncSession,
    raw_lines,
) -> list[dict]:
    if not isinstance(raw_lines, list) or not raw_lines:
        raise HTTPException(400, "حداقل یک ردیف کالا لازم است.")

    products = (
        await session.scalars(
            select(InvProduct).order_by(InvProduct.id).with_for_update()
        )
    ).all()

    product_map = {int(p.id): p for p in products}
    categories = {
        str(c.code_prefix): c
        for c in (
            await session.scalars(select(ProductCategory))
        ).all()
    }

    warehouses = (
        await session.scalars(
            select(InventoryWarehouse).where(
                InventoryWarehouse.is_active.is_(True)
            )
        )
    ).all()
    warehouse_codes = {str(w.code) for w in warehouses}

    prepared = []

    for index, raw in enumerate(raw_lines, start=1):
        if not isinstance(raw, dict):
            raise HTTPException(400, f"ساختار ردیف {index} معتبر نیست.")

        product = None
        raw_product_id = raw.get("product_id")

        if raw_product_id not in (None, ""):
            try:
                product = product_map.get(int(raw_product_id))
            except (TypeError, ValueError):
                product = None

        if product is None:
            target = name_key(raw.get("n"))
            matches = []

            for candidate in products:
                data = candidate.data if isinstance(candidate.data, dict) else {}
                aliases = data.get("legacy_names")
                aliases = aliases if isinstance(aliases, list) else []
                names = [candidate.name, data.get("name"), *aliases]

                if any(name_key(x) == target for x in names if x):
                    matches.append(candidate)

            if len(matches) != 1:
                raise HTTPException(
                    409,
                    f"کالای ردیف {index} باید دقیقاً در بانک کالاها مشخص باشد.",
                )
            product = matches[0]

        category = categories.get(str(product.category))
        data = product.data if isinstance(product.data, dict) else {}
        is_tracked = (
            bool(category.is_tracked)
            if category is not None
            else data.get("track_inventory") is True
        )

        if not is_tracked:
            raise HTTPException(
                400,
                f"«{product.name}» کالای انباردار نیست و در فاکتور خرید قابل ثبت نیست.",
            )

        quantity = decimal_value(
            raw.get("q", raw.get("quantity")),
            "تعداد",
            max_scale=9,
        )
        price = round_rial(decimal_value(
            raw.get("p", raw.get("unit_price")),
            "قیمت خرید",
            allow_zero=True,
        ))

        warehouse = str(raw.get("warehouse") or "main").strip()
        if warehouse not in warehouse_codes:
            raise HTTPException(
                400,
                f"انبار ردیف {index} معتبر یا فعال نیست.",
            )

        product_name = str(data.get("name") or product.name)[:200]
        unit = str(raw.get("u") or data.get("unit") or "")[:40]
        resolved_unit = await resolve_product_unit(
            session,
            product,
            quantity,
            unit_code=raw.get("unit_code"),
            unit_name=unit,
            unit_price=price,
        )
        unit = resolved_unit["unit"]
        description = str(raw.get("d") or "")[:2000]
        line_total = money(quantity * price)

        prepared.append({
            "line_no": index,
            "product_id": product.id,
            "product_name": product_name,
            "unit": unit,
            "unit_code": resolved_unit["unit_code"],
            "base_unit_code": resolved_unit["base_unit_code"],
            "base_unit": resolved_unit["base_unit"],
            "unit_factor_to_base": resolved_unit["unit_factor_to_base"],
            "base_quantity": resolved_unit["base_quantity"],
            "quantity": quantity,
            "price": price,
            "cost": money(price),
            "base_cost": resolved_unit["base_unit_cost"],
            "line_total": line_total,
            "warehouse": warehouse,
            "description": description,
        })

    return prepared


@router.get("/bootstrap")
async def bootstrap(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    suppliers = (
        await session.scalars(
            select(InventorySupplier).order_by(InventorySupplier.name)
        )
    ).all()

    product_rows = (
        await session.scalars(select(InvProduct).order_by(InvProduct.name))
    ).all()

    base_unit_rows = (
        await session.execute(
            select(
                InventoryProductUnit.product_id,
                InventoryProductUnit.unit_code,
                InventoryUnit.name,
            )
            .join(
                InventoryUnit,
                InventoryUnit.code == InventoryProductUnit.unit_code,
            )
            .where(
                InventoryProductUnit.is_base.is_(True),
                InventoryProductUnit.is_active.is_(True),
            )
        )
    ).all()

    base_units_by_product = {
        int(product_id): {"code": unit_code, "name": unit_name}
        for product_id, unit_code, unit_name in base_unit_rows
    }

    product_unit_rows = (
        await session.execute(
            select(
                InventoryProductUnit.product_id,
                InventoryProductUnit.unit_code,
                InventoryUnit.name,
                InventoryProductUnit.factor_to_base,
                InventoryProductUnit.is_base,
            )
            .join(
                InventoryUnit,
                InventoryUnit.code == InventoryProductUnit.unit_code,
            )
            .where(
                InventoryProductUnit.is_active.is_(True),
                InventoryUnit.is_active.is_(True),
            )
            .order_by(
                InventoryProductUnit.product_id,
                InventoryProductUnit.is_base.desc(),
                InventoryUnit.name,
            )
        )
    ).all()

    unit_options_by_product = {}
    for product_id, code, name, factor, is_base in product_unit_rows:
        unit_options_by_product.setdefault(int(product_id), []).append({
            "code": code,
            "name": name,
            "factor_to_base": plain_decimal_string(factor),
            "is_base": bool(is_base),
        })

    units_db = (
        await session.scalars(
            select(InventoryUnit)
            .where(InventoryUnit.is_active.is_(True))
            .order_by(InventoryUnit.dimension, InventoryUnit.name)
        )
    ).all()

    units = [
        {
            "code": unit.code,
            "name": unit.name,
            "dimension": unit.dimension,
        }
        for unit in units_db
    ]

    categories_db = (
        await session.scalars(select(ProductCategory))
    ).all()
    category_map = {str(c.code_prefix): c for c in categories_db}

    products = []
    for product in product_rows:
        item = dict(product.data) if isinstance(product.data, dict) else {}
        item["id"] = product.id
        item["name"] = item.get("name") or product.name
        item["code"] = product.code
        item["category"] = product.category
        item["unit_options"] = unit_options_by_product.get(product.id, [])

        base_unit = base_units_by_product.get(product.id)
        if base_unit:
            item["unit_code"] = base_unit["code"]
            item["unit"] = base_unit["name"]

        item["sale_price"] = plain_decimal_string(item.get("sale_price") or item.get("price") or "0")
        item["price"] = item["sale_price"]
        item["purchase_price"] = plain_decimal_string(item.get("purchase_price") or "0")
        category = category_map.get(str(product.category))
        item["track_inventory"] = (
            bool(category.is_tracked)
            if category is not None
            else bool(item.get("track_inventory"))
        )
        products.append(item)

    warehouses_db = (
        await session.scalars(
            select(InventoryWarehouse)
            .where(InventoryWarehouse.is_active.is_(True))
            .order_by(InventoryWarehouse.name)
        )
    ).all()
    warehouses = [
        {"code": w.code, "name": w.name}
        for w in warehouses_db
    ]

    docs = (
        await session.scalars(
            select(InventoryDocument)
            .where(InventoryDocument.document_type == "purchase")
            .order_by(InventoryDocument.id.desc())
        )
    ).all()

    lines = (
        await session.scalars(
            select(InventoryDocumentLine)
            .join(
                InventoryDocument,
                InventoryDocument.id == InventoryDocumentLine.document_id,
            )
            .where(InventoryDocument.document_type == "purchase")
            .order_by(
                InventoryDocumentLine.document_id,
                InventoryDocumentLine.line_no,
            )
        )
    ).all()

    lines_by_document = {}
    for line in lines:
        lines_by_document.setdefault(line.document_id, []).append(line)

    suppliers_by_id = {s.id: s for s in suppliers}
    invoices = []

    for doc in docs:
        snapshot = dict(doc.invoice_data or {})
        snapshot["rows"] = [
            {
                **row,
                **{
                    key: plain_decimal_string(row[key])
                    for key in ("q", "p", "unit_price", "line_total")
                    if key in row
                },
            }
            for row in (snapshot.get("rows") or [])
            if isinstance(row, dict)
        ]
        for key in ("disc", "vat"):
            if key in snapshot:
                snapshot[key] = plain_decimal_string(snapshot[key])
        supplier = suppliers_by_id.get(doc.supplier_id)

        if not snapshot.get("rows"):
            snapshot["rows"] = [
                {
                    "n": line.product_name,
                    "q": plain_decimal_string(line.quantity),
                    "u": line.unit or "",
                    "p": plain_decimal_string(line.unit_price),
                    "d": line.description or "",
                    "warehouse": line.warehouse,
                    "product_id": line.product_id,
                }
                for line in lines_by_document.get(doc.id, [])
            ]

        if not snapshot.get("cust"):
            snapshot["cust"] = {
                "name": doc.party_name or (supplier.name if supplier else ""),
                "phone": supplier.phone if supplier else "",
                "addr": supplier.address if supplier else "",
            }

        snapshot.update({
            "id": doc.id,
            "no": doc.document_no,
            "date": snapshot.get("date") or doc.document_date.isoformat(),
            "status": document_status(doc.status),
            "supplier_id": doc.supplier_id,
            "customer_id": doc.supplier_id,
            "disc": snapshot.get("disc", "0"),
            "vat": snapshot.get("vat", "0"),
            "notes": snapshot.get("notes") or doc.description or "",
        })
        invoices.append(snapshot)

    sequence = (
        await session.execute(
            text("SELECT last_value, is_called FROM inventory_purchase_number_seq")
        )
    ).one()
    next_number = int(sequence.last_value) + (1 if sequence.is_called else 0)

    category_rows = await list_product_categories(
        session,
        active_only=False,
    )
    categories = [
        {
            "code_prefix": c.code_prefix,
            "name": c.name,
            "is_tracked": bool(c.is_tracked),
            "is_active": bool(c.is_active),
        }
        for c in category_rows
    ]

    return {
        "c": [supplier_json(s) for s in suppliers],
        "p": products,
        "w": warehouses,
        "i": invoices,
        "n": next_number,
        "categories": categories,
        "units": units,
    }


@router.put("/c/{supplier_id}")
async def put_supplier(
    supplier_id: int,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    if int(body.get("id", -1)) != supplier_id:
        raise HTTPException(400, "شناسه تأمین‌کننده معتبر نیست.")

    name = str(body.get("name") or "").strip()[:200]
    if not name:
        raise HTTPException(400, "نام تأمین‌کننده را وارد کنید.")

    duplicate = await session.scalar(
        select(InventorySupplier.id).where(
            func.lower(func.trim(InventorySupplier.name)) == name_key(name),
            InventorySupplier.id != supplier_id,
        ).limit(1)
    )
    if duplicate is not None:
        raise HTTPException(409, "تأمین‌کننده‌ای با این نام قبلاً ثبت شده است.")

    try:
        supplier = await session.scalar(
            select(InventorySupplier)
            .where(InventorySupplier.id == supplier_id)
            .with_for_update()
        )

        if supplier is None:
            supplier = InventorySupplier(id=supplier_id, name=name)
            session.add(supplier)

        supplier.name = name
        supplier.phone = str(body.get("phone") or "")[:40]
        supplier.address = str(
            body.get("addr") or body.get("address") or ""
        )[:5000]

        await session.flush()
        await session.execute(text("""
            SELECT setval(
                pg_get_serial_sequence('inventory_suppliers', 'id')::regclass,
                GREATEST(
                    (SELECT COALESCE(MAX(id), 1) FROM inventory_suppliers),
                    1
                ),
                true
            )
        """))
        await session.commit()
        return {"ok": True, "record": supplier_json(supplier)}

    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "ثبت تأمین‌کننده تکراری است.")
    except Exception:
        await session.rollback()
        raise


@router.delete("/c/{supplier_id}")
async def delete_supplier(
    supplier_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    supplier = await session.get(InventorySupplier, supplier_id)
    if supplier is None:
        return {"ok": True}

    used = await session.scalar(
        select(InventoryDocument.id)
        .where(
            InventoryDocument.document_type == "purchase",
            InventoryDocument.supplier_id == supplier_id,
        )
        .limit(1)
    )
    if used is not None:
        raise HTTPException(
            409,
            "تأمین‌کننده‌ای که در فاکتور خرید استفاده شده قابل حذف نیست.",
        )

    await session.delete(supplier)
    await session.commit()
    return {"ok": True}


@router.put("/{document_id}")
async def save_purchase_invoice(
    document_id: int,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    if int(body.get("id", -1)) != document_id:
        raise HTTPException(400, "شناسه فاکتور معتبر نیست.")

    requested_status = str(body.get("status") or "")
    if requested_status not in {"draft", "final", "void"}:
        raise HTTPException(400, "وضعیت فاکتور معتبر نیست.")

    try:
        doc = await session.scalar(
            select(InventoryDocument)
            .where(
                InventoryDocument.id == document_id,
                InventoryDocument.document_type == "purchase",
            )
            .with_for_update()
        )

        if doc is None and requested_status == "void":
            raise HTTPException(400, "فاکتور جدید را نمی‌توان مستقیم باطل کرد.")

        is_existing_document = doc is not None

        supplier = await resolve_supplier(session, body)
        document_date = parse_document_date(body.get("date"))
        prepared = await prepare_lines(session, body.get("rows"))
        affected_product_ids = {int(item["product_id"]) for item in prepared}

        subtotal = sum(
            (item["line_total"] for item in prepared),
            Decimal("0"),
        )
        discount = round_rial(decimal_value(
            body.get("disc", "0"), "تخفیف", allow_zero=True
        ))
        vat = decimal_value(
            body.get("vat", "0"), "مالیات", allow_zero=True
        )
        payable = money((subtotal - discount) * (Decimal("1") + vat / 100))

        if payable < 0:
            raise HTTPException(400, "مبلغ قابل پرداخت نمی‌تواند منفی باشد.")

        # Reconcile the complete inventory effect of an existing document.
        # Old ledger rows are never deleted or overwritten.
        if is_existing_document:
            old_movements = (
                await session.scalars(
                    select(InventoryMovement)
                    .where(
                        InventoryMovement.source_id == doc.id,
                        InventoryMovement.source_type.in_(
                            ["purchase", "purchase_void", "purchase_edit"]
                        ),
                    )
                    .order_by(InventoryMovement.id)
                    .with_for_update()
                )
            ).all()

            current_qty = {}
            product_names = {}

            for movement in old_movements:
                key = (int(movement.product_id), str(movement.warehouse))
                quantity = Decimal(movement.quantity_delta)
                current_qty[key] = current_qty.get(key, Decimal("0")) + quantity
                product_names[key] = movement.product_name

            desired_qty = {}
            for item in prepared if requested_status == "final" else []:
                key = (int(item["product_id"]), str(item["warehouse"]))
                quantity = Decimal(item["base_quantity"])
                desired_qty[key] = desired_qty.get(key, Decimal("0")) + quantity
                product_names[key] = item["product_name"]

            # Check the final balance before appending any correction.
            for key in set(current_qty) | set(desired_qty):
                product_id, warehouse = key
                global_balance = await session.scalar(
                    select(
                        func.coalesce(
                            func.sum(InventoryMovement.quantity_delta), 0
                        )
                    ).where(
                        InventoryMovement.product_id == product_id,
                        InventoryMovement.warehouse == warehouse,
                    )
                )

                resulting_balance = (
                    Decimal(global_balance or 0)
                    - current_qty.get(key, Decimal("0"))
                    + desired_qty.get(key, Decimal("0"))
                )
                if resulting_balance < 0:
                    raise HTTPException(
                        409,
                        f"موجودی «{product_names[key]}» در انبار «{warehouse}» "
                        "برای اعمال اصلاح فاکتور کافی نیست.",
                    )

            edit_source_line = max(
                (
                    movement.source_line
                    for movement in old_movements
                    if movement.source_type == "purchase_edit"
                ),
                default=0,
            )

            # Reverse every historical movement at its exact original unit cost.
            for movement in old_movements:
                edit_source_line += 1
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
                        source_line=edit_source_line,
                        description=f"خنثی‌سازی دقیق گردش قبلی خرید {doc.document_no}",
                    )
                )

            # Append the new inventory effect only for a finalized purchase.
            if requested_status == "final":
                for item in prepared:
                    edit_source_line += 1
                    session.add(
                        InventoryMovement(
                            product_id=item["product_id"],
                            product_name=item["product_name"],
                            movement_date=document_date,
                            warehouse=item["warehouse"],
                            quantity_delta=item["base_quantity"],
                            unit_cost=item["base_cost"],
                            source_type="purchase_edit",
                            source_id=doc.id,
                            source_line=edit_source_line,
                            description=f"اعمال گردش اصلاح‌شده خرید {doc.document_no}",
                        )
                    )

        if doc is None:
            number = await session.scalar(
                text("SELECT nextval('inventory_purchase_number_seq')")
            )
            document_no = f"P-{int(number):05d}"

            doc = InventoryDocument(
                id=document_id,
                document_no=document_no,
                document_type="purchase",
                document_date=document_date,
                party_name=supplier.name,
                supplier_id=supplier.id,
                description=str(body.get("notes") or "")[:2000] or None,
                total_amount=payable,
                status="draft",
                invoice_data={},
            )
            session.add(doc)
            await session.flush()

            sequence_name = await session.scalar(
                text(
                    "SELECT pg_get_serial_sequence("
                    "'inventory_documents', 'id')"
                )
            )
            if sequence_name:
                await session.execute(
                    text(
                        "SELECT setval("
                        "CAST(:sequence_name AS regclass), "
                        "GREATEST("
                        "(SELECT COALESCE(MAX(id), 1) "
                        "FROM inventory_documents), 1"
                        "), true)"
                    ),
                    {"sequence_name": sequence_name},
                )

        else:
            old_lines = (
                await session.scalars(
                    select(InventoryDocumentLine)
                    .where(InventoryDocumentLine.document_id == doc.id)
                    .with_for_update()
                )
            ).all()
            for old_line in old_lines:
                affected_product_ids.add(int(old_line.product_id))
                await session.delete(old_line)
            await session.flush()

        snapshot = dict(body)
        snapshot.update({
            "id": doc.id,
            "no": doc.document_no,
            "date": str(body.get("date") or ""),
            "status": requested_status,
            "supplier_id": supplier.id,
            "cust": {
                "name": supplier.name,
                "phone": supplier.phone or "",
                "addr": supplier.address or "",
            },
            "disc": plain_decimal_string(body.get("disc") or "0"),
            "vat": plain_decimal_string(body.get("vat") or "0"),
            "notes": str(body.get("notes") or ""),
            "rows": [
                {
                    "n": item["product_name"],
                    "q": plain_decimal_string(item["quantity"]),
                    "u": item["unit"],
                    "p": plain_decimal_string(item["price"]),
                    "d": item["description"],
                    "warehouse": item["warehouse"],
                    "product_id": item["product_id"],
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

        doc.document_date = document_date
        doc.party_name = supplier.name
        doc.supplier_id = supplier.id
        doc.description = str(body.get("notes") or "")[:2000] or None
        doc.total_amount = payable
        doc.invoice_data = snapshot
        doc.status = (
            "posted" if requested_status == "final"
            else "void" if requested_status == "void"
            else "draft"
        )

        for item in prepared:
            session.add(
                InventoryDocumentLine(
                    document_id=doc.id,
                    line_no=item["line_no"],
                    product_id=item["product_id"],
                    product_name=item["product_name"],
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

        await session.flush()

        if requested_status == "final" and not is_existing_document:
            for item in prepared:
                session.add(
                    InventoryMovement(
                        product_id=item["product_id"],
                        product_name=item["product_name"],
                        movement_date=document_date,
                        warehouse=item["warehouse"],
                        quantity_delta=item["base_quantity"],
                        unit_cost=item["base_cost"],
                        source_type="purchase",
                        source_id=doc.id,
                        source_line=item["line_no"],
                        description=f"خرید {doc.document_no}",
                    )
                )

        await session.flush()
        from src.admin.routers.product_pricing import sync_latest_purchase_prices
        await sync_latest_purchase_prices(session, affected_product_ids)
        await session.commit()

        return {
            "ok": True,
            "document": document_json(doc),
            "message": (
                "فاکتور خرید ثبت نهایی شد و موجودی افزایش یافت."
                if requested_status == "final"
                else "پیش‌نویس فاکتور خرید ذخیره شد؛ موجودی تغییری نکرد."
            ),
        }

    except HTTPException:
        await session.rollback()
        raise
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            409,
            "تداخل اطلاعات یا شماره تکراری رخ داد؛ فاکتور ذخیره نشد.",
        )
    except Exception:
        await session.rollback()
        raise

@router.post("/{document_id}/convert")
async def convert_purchase_invoice(
    document_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    doc = await session.scalar(
        select(InventoryDocument)
        .where(
            InventoryDocument.id == document_id,
            InventoryDocument.document_type == "purchase",
        )
        .with_for_update()
    )
    if doc is None:
        raise HTTPException(404, "پیش‌فاکتور خرید پیدا نشد.")
    if doc.status != "draft":
        raise HTTPException(
            409,
            "این پیش‌فاکتور قبلاً تبدیل شده یا دیگر قابل تبدیل نیست.",
        )

    body = dict(doc.invoice_data or {})
    if not isinstance(body.get("cust"), dict) or not isinstance(body.get("rows"), list):
        raise HTTPException(409, "اطلاعات پیش‌فاکتور خرید برای تبدیل کامل نیست.")

    body.update({
        "id": document_id,
        "status": "final",
        "supplier_id": doc.supplier_id,
    })
    return await save_purchase_invoice(
        document_id, body, request, session
    )

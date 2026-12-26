from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, inspect as sa_inspect, select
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
    InventoryUnit,
    InventoryProductUnit,
)
from src.invoices.models import Invoice, InvProduct, ProductCategory
from src.invoices.product_codes import list_product_categories

router = APIRouter()
templates = Jinja2Templates(directory="src/admin/templates")

DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)


def name_key(value):
    return " ".join(
        str(value or "").translate(DIGITS).casefold().split()
    )


def tracked(data):
    value = (data or {}).get("track_inventory")
    return value is True or str(value or "").lower() in (
        "1", "true", "yes", "on"
    )


async def product_is_tracked(session, product):
    category = await session.get(ProductCategory, product.category)
    if category is not None:
        return bool(category.is_tracked)
    return tracked(product_data(product))


def decimal_value(
    value,
    label="مقدار",
    allow_zero=False,
    max_scale=3,
):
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

    if number.as_tuple().exponent < -max_scale:
        raise HTTPException(
            400,
            f"{label} حداکثر {max_scale} رقم اعشار می‌تواند داشته باشد.",
        )

    quantum = Decimal("1").scaleb(-max_scale)
    return number.quantize(quantum)


def money(value):
    return round_rial(value)


def valid_date(value):
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError):
        raise HTTPException(400, "تاریخ معتبر نیست.")


def page_auth(request):
    return require_authentication(request)


def api_auth(request):
    if not request.session.get(SESSION_KEY):
        raise HTTPException(401, "نشست مدیر معتبر نیست.")


def product_data(product):
    return product.data if isinstance(product.data, dict) else {}


def product_lookup(products):
    result = {}

    # Register all current names first.
    for product in products:
        data = product_data(product)
        for candidate in (data.get("name"), product.name):
            key = name_key(candidate)
            if key:
                result[key] = product

    # Historical names are fallback aliases.
    for product in products:
        aliases = product_data(product).get("legacy_names")
        if isinstance(aliases, list):
            for alias in aliases:
                key = name_key(alias)
                if key:
                    result.setdefault(key, product)

    return result


async def locked_products(session, ids):
    result = await session.scalars(
        select(InvProduct)
        .where(InvProduct.id.in_(ids))
        .order_by(InvProduct.id)
        .with_for_update()
    )
    products = list(result)

    if len({p.id for p in products}) != len(set(ids)):
        raise HTTPException(404, "یک یا چند کالا در فهرست محصولات پیدا نشد.")

    return {p.id: p for p in products}


async def stock_balance(session, product_id, warehouse="main"):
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
        "party_name": doc.party_name,
        "reference_invoice_no": doc.reference_invoice_no,
        "description": doc.description,
        "total_amount": str(doc.total_amount),
        "status": doc.status,
    }


# ---------------------------------------------------------
# PAGES
# ---------------------------------------------------------

@router.get("/inventory/")
async def inventory_home(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    redirect = page_auth(request)
    if redirect:
        return redirect

    products = (
        await session.scalars(
            select(InvProduct).order_by(InvProduct.name)
        )
    ).all()

    categories = await list_product_categories(
        session,
        active_only=False,
    )
    category_map = {
        item.code_prefix: item
        for item in categories
    }

    tracked_categories = [
        item for item in categories
        if item.is_active and item.is_tracked
    ]
    service_categories = [
        item for item in categories
        if item.is_active and not item.is_tracked
    ]

    balances = (
        await session.execute(
            select(
                InventoryMovement.product_id,
                InventoryMovement.warehouse,
                func.sum(InventoryMovement.quantity_delta),
            ).group_by(
                InventoryMovement.product_id,
                InventoryMovement.warehouse,
            )
        )
    ).all()

    balance_map = {}
    for product_id, warehouse, quantity in balances:
        balance_map[(product_id, warehouse)] = Decimal(quantity or 0)

    warehouse_rows = (
        await session.scalars(
            select(InventoryWarehouse).order_by(InventoryWarehouse.code)
        )
    ).all()
    active_warehouse_rows = [
        item for item in warehouse_rows if item.is_active
    ]

    requested_warehouse = str(
        request.query_params.get("warehouse") or "main"
    ).strip()

    selected_warehouse = next(
        (item for item in warehouse_rows
         if str(item.code) == requested_warehouse),
        None,
    )

    if selected_warehouse is None:
        selected_warehouse = next(
            (item for item in active_warehouse_rows
             if item.code == "main"),
            active_warehouse_rows[0] if active_warehouse_rows else
            (warehouse_rows[0] if warehouse_rows else None),
        )

    warehouse_names = {
        str(item.code): item.name for item in warehouse_rows
    }

    rows = []
    service_rows = []

    for product in products:
        data = product_data(product)
        category_record = category_map.get(product.category)
        category_label = (
            category_record.name
            if category_record is not None
            else product.category
        )
        is_tracked_category = (
            bool(category_record.is_tracked)
            if category_record is not None
            else tracked(data)
        )

        if not is_tracked_category:
            service_rows.append({
                "id": product.id,
                "name": data.get("name") or product.name,
                "unit": data.get("unit") or "",
                "price": plain_decimal_string(data.get("price") or "0"),
                "code": product.code,
                "category": product.category,
                "category_label": category_label,
                "is_active": data.get("is_active", True) is not False,
            })
            continue

        warehouse_balances = {}
        available_total = Decimal("0")

        for warehouse in warehouse_rows:
            code = str(warehouse.code)
            quantity = balance_map.get(
                (product.id, code), Decimal("0")
            )
            warehouse_balances[code] = plain_decimal_string(quantity)

            if warehouse.is_active and code != "quarantine":
                available_total += quantity

        minimum = Decimal(str(data.get("min_stock") or "0"))
        selected_balance = (
            balance_map.get(
                (product.id, str(selected_warehouse.code)),
                Decimal("0"),
            )
            if selected_warehouse else Decimal("0")
        )

        rows.append({
            "id": product.id,
            "name": data.get("name") or product.name,
            "unit": data.get("unit") or "",
            "price": plain_decimal_string(data.get("sale_price") or data.get("price") or "0"),
            "sale_price": plain_decimal_string(data.get("sale_price") or data.get("price") or "0"),
            "purchase_price": plain_decimal_string(data.get("purchase_price") or "0"),
            "code": product.code,
            "category": product.category,
            "category_label": category_label,
            "stock": plain_decimal_string(selected_balance),
            "balances": warehouse_balances,
            "minimum": plain_decimal_string(minimum),
            "low": selected_balance <= minimum,
            "is_active": data.get("is_active", True) is not False,
        })

    movements = (
        await session.scalars(
            select(InventoryMovement)
            .order_by(InventoryMovement.id.desc())
            .limit(15)
        )
    ).all()

    # Older databases may not have the units table until migration 0025.
    units_table_exists = await session.run_sync(
        lambda sync_session: sa_inspect(
            sync_session.get_bind()
        ).has_table("inventory_units")
    )
    unit_rows = []
    if units_table_exists:
        unit_rows = (
            await session.scalars(
                select(InventoryUnit)
                .where(InventoryUnit.is_active.is_(True))
                .order_by(InventoryUnit.dimension, InventoryUnit.name)
            )
        ).all()

    product_unit_options = {}
    product_units_table_exists = await session.run_sync(
        lambda sync_session: sa_inspect(
            sync_session.get_bind()
        ).has_table("inventory_product_units")
    )
    if units_table_exists and product_units_table_exists and rows:
        mapped_rows = (
            await session.execute(
                select(InventoryProductUnit, InventoryUnit)
                .join(
                    InventoryUnit,
                    InventoryUnit.code == InventoryProductUnit.unit_code,
                )
                .where(
                    InventoryProductUnit.product_id.in_(
                        [item["id"] for item in rows]
                    ),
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

        for mapping, unit_record in mapped_rows:
            product_unit_options.setdefault(
                mapping.product_id, []
            ).append({
                "code": unit_record.code,
                "name": unit_record.name,
                "factor_to_base": plain_decimal_string(
                    mapping.factor_to_base
                ),
                "is_base": bool(mapping.is_base),
            })

    for product_row in rows:
        options = product_unit_options.get(product_row["id"], [])
        product_row["unit_options"] = options
        base_option = next(
            (item for item in options if item["is_base"]),
            None,
        )
        product_row["unit_code"] = (
            base_option["code"] if base_option else ""
        )

    inventory_view = (
        "services"
        if request.query_params.get("view") == "services"
        else "warehouse"
    )

    return templates.TemplateResponse(
        "finance/inventory.html",
        {
            "request": request,
            "app_name": "Green Vita",
            "products": rows,
            "services": service_rows,
            "services_count": len(service_rows),
            "categories": categories,
            "tracked_categories": tracked_categories,
            "units": unit_rows,
            "service_categories": service_categories,
            "inventory_view": inventory_view,
            "movements": movements,
            "warehouses": warehouse_rows,
            "active_warehouses": active_warehouse_rows,
            "selected_warehouse": selected_warehouse,
            "warehouse_names": warehouse_names,
            "tracked_count": len(rows),
            "purchase_url": "/admin/invoices?mode=purchase&new=1",
            "return_url": "/finance/sales-returns/new/",
        },
    )


@router.get("/purchases/", include_in_schema=False)
async def purchases_page(request: Request):
    redirect = page_auth(request)
    if redirect:
        return redirect
    return RedirectResponse(
        "/admin/invoices?mode=purchase",
        status_code=302,
    )


@router.get("/purchases/new/", include_in_schema=False)
async def purchase_form(request: Request):
    redirect = page_auth(request)
    if redirect:
        return redirect
    return RedirectResponse(
        "/admin/invoices?mode=purchase&new=1",
        status_code=302,
    )


@router.get("/sales-returns/")
async def returns_page(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    redirect = page_auth(request)
    if redirect:
        return redirect

    docs = (
        await session.scalars(
            select(InventoryDocument)
            .where(InventoryDocument.document_type == "sales_return")
            .order_by(InventoryDocument.id.desc())
            .limit(100)
        )
    ).all()

    return templates.TemplateResponse(
        "finance/sales_returns.html",
        {"request": request, "app_name": "Green Vita", "documents": docs},
    )


@router.get("/sales-returns/new/")
async def return_form(request: Request):
    redirect = page_auth(request)
    if redirect:
        return redirect

    return templates.TemplateResponse(
        "finance/sales_return_new.html",
        {"request": request, "app_name": "Green Vita"},
    )


# ---------------------------------------------------------
# INVENTORY QUERIES
# ---------------------------------------------------------

@router.get("/api/products")
async def inventory_products(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    products = (
        await session.scalars(select(InvProduct).order_by(InvProduct.name))
    ).all()

    unit_rows = (
        await session.execute(
            select(InventoryProductUnit, InventoryUnit)
            .join(
                InventoryUnit,
                InventoryUnit.code == InventoryProductUnit.unit_code,
            )
            .where(
                InventoryProductUnit.is_active.is_(True),
                InventoryUnit.is_active.is_(True),
            )
            .order_by(
                InventoryProductUnit.is_base.desc(),
                InventoryUnit.name,
            )
        )
    ).all()

    unit_options_by_product = {}
    for mapping, unit_record in unit_rows:
        unit_options_by_product.setdefault(
            int(mapping.product_id), []
        ).append({
            "code": unit_record.code,
            "name": unit_record.name,
            "dimension": unit_record.dimension,
            "factor_to_base": plain_decimal_string(
                mapping.factor_to_base
            ),
            "is_base": bool(mapping.is_base),
        })

    warehouse_rows = (
        await session.scalars(
            select(InventoryWarehouse)
            .where(InventoryWarehouse.is_active.is_(True))
            .order_by(InventoryWarehouse.name, InventoryWarehouse.code)
        )
    ).all()

    balance_rows = (
        await session.execute(
            select(
                InventoryMovement.product_id,
                InventoryMovement.warehouse,
                func.coalesce(func.sum(InventoryMovement.quantity_delta), 0),
            ).group_by(
                InventoryMovement.product_id,
                InventoryMovement.warehouse,
            )
        )
    ).all()

    balance_map = {
        (product_id, str(warehouse)): Decimal(quantity or 0)
        for product_id, warehouse, quantity in balance_rows
    }

    result = []
    for product in products:
        data = product_data(product)
        if not await product_is_tracked(session, product):
            continue

        warehouse_balances = {
            str(warehouse.code): str(
                balance_map.get((product.id, str(warehouse.code)), Decimal("0"))
            )
            for warehouse in warehouse_rows
        }

        main = balance_map.get((product.id, "main"), Decimal("0"))
        quarantine = balance_map.get((product.id, "quarantine"), Decimal("0"))

        result.append({
            "id": product.id,
            "name": data.get("name") or product.name,
            "unit": data.get("unit") or "",
            "unit_code": next(
                (
                    item["code"]
                    for item in unit_options_by_product.get(int(product.id), [])
                    if item["is_base"]
                ),
                "",
            ),
            "unit_options": unit_options_by_product.get(
                int(product.id), []
            ),
            "price": plain_decimal_string(data.get("sale_price") or data.get("price") or "0"),
            "sale_price": plain_decimal_string(data.get("sale_price") or data.get("price") or "0"),
            "purchase_price": plain_decimal_string(data.get("purchase_price") or "0"),
            "minimum": str(data.get("min_stock") or "0"),
            "main": str(main),
            "quarantine": str(quarantine),
            "balances": warehouse_balances,
        })

    return {
        "warehouses": [
            {"code": row.code, "name": row.name}
            for row in warehouse_rows
        ],
        "products": result,
    }


@router.get("/api/kardex/{product_id}")
async def inventory_kardex(
    product_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    product = await session.get(InvProduct, product_id)
    if not product or not await product_is_tracked(session, product):
        raise HTTPException(404, "کالای انباردار پیدا نشد.")

    rows = (
        await session.scalars(
            select(InventoryMovement)
            .where(InventoryMovement.product_id == product_id)
            .order_by(
                InventoryMovement.movement_date,
                InventoryMovement.id,
            )
        )
    ).all()

    warehouse_rows = (
        await session.scalars(select(InventoryWarehouse))
    ).all()
    warehouse_names = {str(item.code): item.name for item in warehouse_rows}

    running = {}
    result = []

    for row in rows:
        code = str(row.warehouse)
        running[code] = running.get(code, Decimal("0")) + Decimal(row.quantity_delta)
        result.append({
            "date": row.movement_date.isoformat(),
            "warehouse": code,
            "warehouse_name": warehouse_names.get(code, code),
            "quantity": plain_decimal_string(row.quantity_delta),
            "balance": plain_decimal_string(running[code]),
            "source": row.source_type,
            "source_id": row.source_id,
            "description": row.description or "",
            "unit_cost": plain_decimal_string(row.unit_cost),
        })

    return {
        "product": product_data(product).get("name") or product.name,
        "movements": result,
    }


# ---------------------------------------------------------
# PURCHASE INVOICE
# ---------------------------------------------------------

@router.post("/api/purchases")
async def create_purchase(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    supplier = str(body.get("supplier_name") or "").strip()
    if not supplier:
        raise HTTPException(400, "نام تأمین‌کننده را وارد کنید.")

    # Legacy purchase form still submits a supplier name.
    # Resolve it to the required relational supplier record.
    from src.admin.routers.purchase_invoices import resolve_supplier
    supplier_record = await resolve_supplier(
        session,
        {"cust": {"name": supplier}},
    )

    document_date = valid_date(body.get("document_date"))
    raw_lines = body.get("lines")

    if not isinstance(raw_lines, list) or not raw_lines:
        raise HTTPException(400, "حداقل یک ردیف خرید لازم است.")

    ids = [int(x.get("product_id") or 0) for x in raw_lines]
    if any(x <= 0 for x in ids):
        raise HTTPException(400, "کالای یکی از ردیف‌ها مشخص نیست.")

    products = await locked_products(session, ids)
    prepared = []
    total = Decimal("0")

    for index, raw in enumerate(raw_lines, start=1):
        product = products[int(raw["product_id"])]
        data = product_data(product)

        warehouse = str(raw.get("warehouse") or "main").strip()
        warehouse_record = await session.get(InventoryWarehouse, warehouse)
        if not warehouse_record or not warehouse_record.is_active:
            raise HTTPException(
                400,
                detail=f"انبار انتخاب‌شده در ردیف {index} معتبر یا فعال نیست.",
            )

        if not await product_is_tracked(session, product):
            raise HTTPException(
                400,
                detail=f"«{product.name}» کالای انباردار نیست.",
            )

        quantity = decimal_value(raw.get("quantity"), "تعداد", max_scale=9)
        price = round_rial(decimal_value(raw.get("unit_price"), "قیمت خرید", True))

        unit_name = str(
            raw.get("unit") or raw.get("u") or data.get("unit") or ""
        )[:40]

        resolved_unit = await resolve_product_unit(
            session,
            product,
            quantity,
            unit_code=raw.get("unit_code"),
            unit_name=unit_name,
            unit_price=price,
        )

        line_total = money(quantity * price)
        total += line_total

        prepared.append({
            "line_no": index,
            "product": product,
            "data": data,
            "quantity": quantity,
            "price": price,
            "base_cost": resolved_unit["base_unit_cost"],
            "base_quantity": resolved_unit["base_quantity"],
            "unit": resolved_unit["unit"],
            "unit_code": resolved_unit["unit_code"],
            "base_unit_code": resolved_unit["base_unit_code"],
            "base_unit": resolved_unit["base_unit"],
            "unit_factor_to_base": resolved_unit["unit_factor_to_base"],
            "line_total": line_total,
            "warehouse": warehouse,
        })

    doc = InventoryDocument(
        document_no=f"TMP-{uuid4().hex[:20]}",
        document_type="purchase",
        document_date=document_date,
        party_name=supplier[:200],
        supplier_id=supplier_record.id,
        description=str(body.get("description") or "").strip()[:2000] or None,
        total_amount=money(total),
        status="posted",
    )

    try:
        session.add(doc)
        await session.flush()
        doc.document_no = f"PUR-{doc.id:08d}"

        doc.invoice_data = {
            "no": doc.document_no,
            "date": document_date.isoformat(),
            "status": "final",
            "cust": {"name": supplier[:200]},
            "rows": [
                {
                    "n": (
                        item["data"].get("name")
                        or item["product"].name
                    ),
                    "q": plain_decimal_string(item["quantity"]),
                    "u": item["unit"],
                    "p": plain_decimal_string(item["price"]),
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
        }

        for item in prepared:
            product = item["product"]
            data = item["data"]
            index = item["line_no"]

            session.add(
                InventoryDocumentLine(
                    document_id=doc.id,
                    line_no=index,
                    product_id=product.id,
                    product_name=data.get("name") or product.name,
                    unit=item["unit"],
                    warehouse=item["warehouse"],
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

            session.add(
                InventoryMovement(
                    product_id=product.id,
                    product_name=data.get("name") or product.name,
                    movement_date=document_date,
                    warehouse=item["warehouse"],
                    quantity_delta=item["base_quantity"],
                    unit_cost=item["base_cost"],
                    source_type="purchase",
                    source_id=doc.id,
                    source_line=index,
                    description=f"خرید {doc.document_no}",
                )
            )

        await session.flush()
        from src.admin.routers.product_pricing import sync_latest_purchase_prices
        await sync_latest_purchase_prices(
            session, {int(item["product"].id) for item in prepared}
        )
        await session.commit()

    except Exception:
        await session.rollback()
        raise

    return {
        "ok": True,
        "document": json_document(doc),
        "message": "فاکتور خرید ثبت شد و موجودی افزایش یافت.",
    }


# ---------------------------------------------------------
# FINAL SALES INVOICES ELIGIBLE FOR RETURN
# ---------------------------------------------------------

@router.get("/api/final-sales")
async def final_sales(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    invoices = (
        await session.scalars(
            select(Invoice)
            .where(Invoice.status == "final")
            .order_by(Invoice.id.desc())
            .limit(500)
        )
    ).all()

    invoice_ids = [invoice.id for invoice in invoices]
    sale_movement_keys = set()

    if invoice_ids:
        movement_rows = (
            await session.execute(
                select(
                    InventoryMovement.source_id,
                    InventoryMovement.source_type,
                    InventoryMovement.source_line,
                ).where(
                    InventoryMovement.source_type.in_(
                        ["sale_invoice", "sale_edit"]
                    ),
                    InventoryMovement.source_id.in_(invoice_ids),
                )
            )
        ).all()

        sale_movement_keys = {
            (int(invoice_id), str(source_type), int(source_line))
            for invoice_id, source_type, source_line in movement_rows
        }

    sale_line_keys = set()
    for invoice in invoices:
        data = invoice.data if isinstance(invoice.data, dict) else {}
        for index, row in enumerate(data.get("rows", []), start=1):
            if not isinstance(row, dict):
                continue

            source_type = str(
                row.get("_inventory_source_type") or "sale_invoice"
            )
            try:
                source_line = int(
                    row.get("_inventory_source_line") or index
                )
            except (TypeError, ValueError):
                continue

            if (
                invoice.id,
                source_type,
                source_line,
            ) in sale_movement_keys:
                sale_line_keys.add((invoice.id, index))

    returned_rows = (
        await session.execute(
            select(
                InventoryDocument.reference_invoice_id,
                InventoryDocumentLine.reference_line_no,
                func.sum(
                    func.coalesce(
                        InventoryDocumentLine.base_quantity,
                        InventoryDocumentLine.quantity
                        * InventoryDocumentLine.unit_factor_to_base,
                    )
                ),
            )
            .join(
                InventoryDocumentLine,
                InventoryDocumentLine.document_id == InventoryDocument.id,
            )
            .where(
                InventoryDocument.document_type == "sales_return",
                InventoryDocument.status == "posted",
            )
            .group_by(
                InventoryDocument.reference_invoice_id,
                InventoryDocumentLine.reference_line_no,
            )
        )
    ).all()

    returned_map = {
        (invoice_id, line_no): Decimal(quantity or 0)
        for invoice_id, line_no, quantity in returned_rows
    }

    products = (
        await session.scalars(select(InvProduct))
    ).all()

    product_map = product_lookup(products)

    result = []

    for invoice in invoices:
        data = invoice.data if isinstance(invoice.data, dict) else {}
        invoice_lines = []

        for index, row in enumerate(data.get("rows", []), start=1):
            if not isinstance(row, dict):
                continue

            if (invoice.id, index) not in sale_line_keys:
                continue

            key = name_key(row.get("n"))
            product = product_map.get(key)
            if not product or not await product_is_tracked(session, product):
                continue

            sold = decimal_value(row.get("q"), "تعداد فروش")
            factor = Decimal(str(row.get("unit_factor_to_base") or "1"))
            if not factor.is_finite() or factor <= 0:
                raise HTTPException(
                    409,
                    f"ضریب واحد فاکتور فروش ردیف {index} معتبر نیست.",
                )

            raw_sold_base = row.get("base_quantity")
            sold_base = (
                Decimal(str(raw_sold_base))
                if raw_sold_base not in (None, "")
                else sold * factor
            )
            already_base = returned_map.get(
                (invoice.id, index), Decimal("0")
            )
            available_base = sold_base - already_base
            if available_base <= 0:
                continue

            already = already_base / factor
            available = available_base / factor

            invoice_lines.append({
                "line_no": index,
                "product_id": product.id,
                "product_name": row.get("n") or product.name,
                "unit": row.get("u") or "",
                "unit_code": row.get("unit_code") or "",
                "base_unit_code": row.get("base_unit_code") or "",
                "unit_factor_to_base": plain_decimal_string(factor),
                "sold": plain_decimal_string(sold),
                "returned": plain_decimal_string(already),
                "available": plain_decimal_string(available),
                "unit_price": plain_decimal_string(row.get("p") or "0"),
            })

        if invoice_lines:
            customer = data.get("cust") or {}
            result.append({
                "id": invoice.id,
                "no": invoice.no,
                "date": data.get("date") or invoice.date_text,
                "customer": customer.get("name") or invoice.customer_name,
                "lines": invoice_lines,
            })

    return {"invoices": result}


# ---------------------------------------------------------
# SALES RETURN
# ---------------------------------------------------------

@router.post("/api/sales-returns")
async def create_sales_return(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    invoice_id = int(body.get("invoice_id") or 0)
    if invoice_id <= 0:
        raise HTTPException(400, "فاکتور فروش اصلی را انتخاب کنید.")

    invoice = await session.scalar(
        select(Invoice)
        .where(Invoice.id == invoice_id)
        .with_for_update()
    )

    if not invoice or invoice.status != "final":
        raise HTTPException(409, "فاکتور اصلی باید نهایی و معتبر باشد.")

    raw_lines = body.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise HTTPException(400, "حداقل یک قلم برگشتی لازم است.")

    try:
        return_date = valid_date(body.get("document_date"))
    except HTTPException:
        raise

    invoice_data = invoice.data if isinstance(invoice.data, dict) else {}
    original_rows = invoice_data.get("rows", [])
    selected = {}
    total = Decimal("0")

    for raw in raw_lines:
        try:
            line_no = int(raw.get("reference_line_no"))
        except (TypeError, ValueError):
            raise HTTPException(400, "ردیف فاکتور اصلی نامعتبر است.")

        if line_no < 1 or line_no > len(original_rows) or line_no in selected:
            raise HTTPException(400, "ردیف فاکتور اصلی تکراری یا نامعتبر است.")

        original = original_rows[line_no - 1]
        if not isinstance(original, dict):
            raise HTTPException(400, "ردیف فاکتور اصلی معتبر نیست.")

        quantity = decimal_value(raw.get("quantity"), "تعداد برگشتی", max_scale=9)
        condition = str(raw.get("condition") or "good")
        if condition not in ("good", "quarantine"):
            raise HTTPException(400, "وضعیت کالای برگشتی معتبر نیست.")

        selected[line_no] = {
            "original": original,
            "quantity": quantity,
            "condition": condition,
        }

    names = [str(x["original"].get("n") or "").strip() for x in selected.values()]
    products = (
        await session.scalars(
            select(InvProduct).order_by(InvProduct.id).with_for_update()
        )
    ).all()

    product_map = product_lookup(products)

    product_ids = set()
    prepared = []

    for line_no, item in selected.items():
        original = item["original"]
        name = str(original.get("n") or "").strip()
        product = product_map.get(name_key(name))

        if not product or not await product_is_tracked(session, product):
            raise HTTPException(
                409,
                detail=f"«{name}» کالای انباردار معتبر نیست.",
            )

        if product.id in product_ids:
            # Different original rows of a same product are supported,
            # but each original row is independently validated below.
            pass
        product_ids.add(product.id)

        sold = decimal_value(original.get("q"), "تعداد فروش")
        factor = Decimal(str(original.get("unit_factor_to_base") or "1"))
        if not factor.is_finite() or factor <= 0:
            raise HTTPException(
                409,
                f"ضریب واحد فروش «{name}» معتبر نیست.",
            )

        raw_sold_base = original.get("base_quantity")
        sold_base = (
            Decimal(str(raw_sold_base))
            if raw_sold_base not in (None, "")
            else sold * factor
        )

        already_base = await session.scalar(
            select(
                func.coalesce(
                    func.sum(
                        func.coalesce(
                            InventoryDocumentLine.base_quantity,
                            InventoryDocumentLine.quantity
                            * InventoryDocumentLine.unit_factor_to_base,
                        )
                    ),
                    0,
                )
            )
            .join(
                InventoryDocument,
                InventoryDocument.id == InventoryDocumentLine.document_id,
            )
            .where(
                InventoryDocument.reference_invoice_id == invoice.id,
                InventoryDocument.document_type == "sales_return",
                InventoryDocument.status == "posted",
                InventoryDocumentLine.reference_line_no == line_no,
            )
        )

        already_base = Decimal(already_base or 0)
        available_base = sold_base - already_base
        requested_base = (
            item["quantity"] * factor
        ).quantize(
            Decimal("0.000000001"),
            rounding=ROUND_HALF_UP,
        )
        available = available_base / factor

        if requested_base > available_base:
            raise HTTPException(
                409,
                detail=(
                    f"مقدار برگشت «{name}» بیشتر از مقدار قابل برگشت است. "
                    f"مانده قابل برگشت: {available}."
                ),
            )

        original_source_type = str(
            original.get("_inventory_source_type") or ""
        )
        original_source_line = original.get("_inventory_source_line")

        original_sale = None
        if original_source_type in ("sale_invoice", "sale_edit"):
            try:
                original_source_line = int(original_source_line)
            except (TypeError, ValueError):
                original_source_line = None

            if original_source_line is not None:
                original_sale = await session.scalar(
                    select(InventoryMovement)
                    .where(
                        InventoryMovement.source_type == original_source_type,
                        InventoryMovement.source_id == invoice.id,
                        InventoryMovement.source_line == original_source_line,
                    )
                    .with_for_update()
                )

        else:
            # Backward compatibility for invoices created before movement
            # metadata was stored in their row snapshots.
            original_sale = await session.scalar(
                select(InventoryMovement)
                .where(
                    InventoryMovement.source_type == "sale_invoice",
                    InventoryMovement.source_id == invoice.id,
                    InventoryMovement.source_line == line_no,
                )
                .with_for_update()
            )

        if original_sale is None:
            candidates = (
                await session.scalars(
                    select(InventoryMovement)
                    .where(
                        InventoryMovement.source_type.in_(
                            ["sale_invoice", "sale_edit"]
                        ),
                        InventoryMovement.source_id == invoice.id,
                        InventoryMovement.product_id == product.id,
                    )
                    .order_by(InventoryMovement.id.desc())
                    .with_for_update()
                )
            ).all()

            negative_candidates = [
                movement
                for movement in candidates
                if Decimal(movement.quantity_delta) < 0
            ]
            quantity_matches = [
                movement
                for movement in negative_candidates
                if abs(Decimal(movement.quantity_delta)) == sold_base
            ]

            if len(quantity_matches) == 1:
                original_sale = quantity_matches[0]
            elif len(negative_candidates) == 1:
                original_sale = negative_candidates[0]

        if original_sale is not None:
            movement_quantity = Decimal(original_sale.quantity_delta)
            if (
                movement_quantity >= 0
                or abs(movement_quantity) != sold_base
            ):
                original_sale = None

        if original_sale is None:
            raise HTTPException(
                409,
                detail=(
                    f"گردش خروج معتبر و منطبق با مقدار فروش «{name}» پیدا نشد؛ "
                    "برگشت از فروش برای جلوگیری از اصلاح اشتباه موجودی متوقف شد."
                ),
            )

        price = round_rial(decimal_value(original.get("p"), "قیمت فروش", True))
        unit_cost = Decimal(original_sale.unit_cost or 0)
        qty = item["quantity"]
        total += money(qty * price)

        prepared.append({
            "line_no": line_no,
            "product": product,
            "original": original,
            "quantity": qty,
            "base_quantity": requested_base,
            "unit_code": original.get("unit_code") or None,
            "base_unit_code": original.get("base_unit_code") or None,
            "base_unit": original.get("base_unit") or None,
            "unit_factor_to_base": factor,
            "condition": item["condition"],
            "unit_cost": unit_cost,
            "price": price,
            "line_total": money(qty * price),
        })

    doc = InventoryDocument(
        document_no=f"TMP-{uuid4().hex[:20]}",
        document_type="sales_return",
        document_date=return_date,
        party_name=str((invoice_data.get("cust") or {}).get("name") or invoice.customer_name)[:200],
        reference_invoice_id=invoice.id,
        reference_invoice_no=invoice.no,
        description=str(body.get("description") or "").strip()[:2000] or None,
        total_amount=money(total),
        status="posted",
    )

    try:
        session.add(doc)
        await session.flush()
        doc.document_no = f"SRT-{doc.id:08d}"

        for index, item in enumerate(prepared, start=1):
            product = item["product"]
            data = product_data(product)
            warehouse = (
                "main" if item["condition"] == "good" else "quarantine"
            )

            session.add(
                InventoryDocumentLine(
                    document_id=doc.id,
                    line_no=index,
                    reference_line_no=item["line_no"],
                    product_id=product.id,
                    product_name=data.get("name") or product.name,
                    unit=str(item["original"].get("u") or data.get("unit") or "")[:40],
                    warehouse=warehouse,
                    quantity=item["quantity"],
                    unit_price=item["price"],
                    unit_cost=item["unit_cost"],
                    line_total=item["line_total"],
                    unit_code=item["unit_code"],
                    base_unit_code=item["base_unit_code"],
                    base_unit=item["base_unit"],
                    unit_factor_to_base=item["unit_factor_to_base"],
                    base_quantity=item["base_quantity"],
                    condition=item["condition"],
                )
            )

            session.add(
                InventoryMovement(
                    product_id=product.id,
                    product_name=data.get("name") or product.name,
                    movement_date=return_date,
                    warehouse=warehouse,
                    quantity_delta=item["base_quantity"],
                    unit_cost=item["unit_cost"],
                    source_type="sales_return",
                    source_id=doc.id,
                    source_line=index,
                    description=f"برگشت از فروش {invoice.no} - {doc.document_no}",
                )
            )

        await session.commit()

    except Exception:
        await session.rollback()
        raise

    return {
        "ok": True,
        "document": json_document(doc),
        "message": "برگشت از فروش ثبت شد و گردش انبار ایجاد شد.",
    }



# ---------------------------------------------------------
# STOCKTAKE / INVENTORY ADJUSTMENTS
# ---------------------------------------------------------

_STOCK_ADJUSTMENT_REASONS = {
    "count_difference": "مغایرت انبارگردانی",
    "found_stock": "موجودی پیدا شده",
    "damage_loss": "کسری یا ضایعات",
    "expiry": "انقضا یا غیرقابل‌فروش شدن",
    "correction": "اصلاح اشتباه ثبت",
    "other": "سایر",
}


@router.post("/api/stock-adjustments")
async def create_stock_adjustment(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    document_date = valid_date(body.get("document_date"))
    raw_lines = body.get("lines")

    if not isinstance(raw_lines, list) or not raw_lines:
        raise HTTPException(400, "حداقل یک ردیف شمارش لازم است.")

    if len(raw_lines) > 200:
        raise HTTPException(400, "در هر انبارگردانی حداکثر ۲۰۰ ردیف مجاز است.")

    reason = str(body.get("reason") or "").strip()
    if reason not in _STOCK_ADJUSTMENT_REASONS:
        raise HTTPException(400, "علت تعدیل معتبر نیست.")

    reason_label = _STOCK_ADJUSTMENT_REASONS[reason]
    note = str(body.get("description") or "").strip()[:1000]

    normalized_lines = []
    seen = set()
    product_ids = []

    for index, raw in enumerate(raw_lines, start=1):
        if not isinstance(raw, dict):
            raise HTTPException(400, f"ردیف {index} معتبر نیست.")

        try:
            product_id = int(raw.get("product_id") or 0)
        except (TypeError, ValueError):
            product_id = 0

        warehouse = str(raw.get("warehouse") or "").strip()

        if product_id <= 0 or not warehouse:
            raise HTTPException(400, f"کالا یا انبار ردیف {index} معتبر نیست.")

        key = (product_id, warehouse)
        if key in seen:
            raise HTTPException(
                400,
                f"کالا و انبار ردیف {index} تکراری است؛ هر کالا در هر انبار فقط یک‌بار وارد شود.",
            )

        seen.add(key)
        product_ids.append(product_id)

        counted = decimal_value(
            raw.get("counted_quantity"),
            f"موجودی شمارش‌شده ردیف {index}",
            allow_zero=True,
            max_scale=9,
        )

        normalized_lines.append({
            "index": index,
            "product_id": product_id,
            "warehouse": warehouse,
            "counted": counted,
            "unit_code": str(raw.get("unit_code") or "").strip(),
            "unit": str(raw.get("unit") or "").strip()[:40],
            "raw_unit_cost": raw.get("unit_cost"),
        })

    products = await locked_products(session, product_ids)

    warehouse_rows = (
        await session.scalars(
            select(InventoryWarehouse)
            .where(
                InventoryWarehouse.code.in_(
                    sorted({item["warehouse"] for item in normalized_lines})
                ),
                InventoryWarehouse.is_active.is_(True),
            )
            .order_by(InventoryWarehouse.code)
            .with_for_update()
        )
    ).all()

    warehouse_by_code = {str(item.code): item for item in warehouse_rows}

    for item in normalized_lines:
        if item["warehouse"] not in warehouse_by_code:
            raise HTTPException(
                400,
                f"انبار ردیف {item['index']} معتبر یا فعال نیست.",
            )

        product = products[item["product_id"]]
        if not await product_is_tracked(session, product):
            raise HTTPException(
                400,
                f"«{product.name}» کالای انباردار نیست.",
            )

    prepared = []

    for item in normalized_lines:
        index = item["index"]
        product = products[item["product_id"]]
        warehouse = item["warehouse"]
        counted = item["counted"]

        # Resolve the selected unit independently of the entered count.
        unit_info = await resolve_product_unit(
            session,
            product,
            Decimal("1"),
            unit_code=item["unit_code"],
            unit_name=item["unit"],
        )

        factor = Decimal(unit_info["unit_factor_to_base"])
        counted_base = (counted * factor).quantize(
            Decimal("0.000000001"),
            rounding=ROUND_HALF_UP,
        )

        on_hand, stock_value = (
            await session.execute(
                select(
                    func.coalesce(
                        func.sum(InventoryMovement.quantity_delta), 0
                    ),
                    func.coalesce(
                        func.sum(
                            InventoryMovement.quantity_delta
                            * InventoryMovement.unit_cost
                        ),
                        0,
                    ),
                ).where(
                    InventoryMovement.product_id == product.id,
                    InventoryMovement.warehouse == warehouse,
                )
            )
        ).one()

        on_hand = Decimal(on_hand or 0)
        stock_value = Decimal(stock_value or 0)
        delta = (counted_base - on_hand).quantize(
            Decimal("0.000000001"),
            rounding=ROUND_HALF_UP,
        )

        # A row with no difference is intentionally omitted from the document.
        if delta == 0:
            continue

        valuation_method = ""
        if delta > 0:
            raw_cost = item["raw_unit_cost"]
            if raw_cost is None or str(raw_cost).strip() == "":
                raise HTTPException(
                    400,
                    f"برای افزایش موجودی «{product.name}» بهای واحد ورود را وارد کن.",
                )

            entered_cost = round_rial(decimal_value(
                raw_cost,
                f"بهای واحد ردیف {index}",
                allow_zero=True,
                max_scale=3,
            ))
            base_cost = (entered_cost / factor).quantize(
                Decimal("0.000000001"),
                rounding=ROUND_HALF_UP,
            )
            valuation_method = "manual_increase_cost"

        else:
            if on_hand <= 0:
                raise HTTPException(
                    409,
                    f"مانده فعلی «{product.name}» در این انبار برای تعدیل کاهشی معتبر نیست.",
                )

            if stock_value < 0:
                raise HTTPException(
                    409,
                    f"ارزش ریالی موجودی «{product.name}» منفی است؛ ابتدا کاردکس را بررسی کن.",
                )

            base_cost = (stock_value / on_hand).quantize(
                Decimal("0.000000001"),
                rounding=ROUND_HALF_UP,
            )
            valuation_method = "current_warehouse_average_cost"

        if counted_base < 0 or on_hand + delta < 0:
            raise HTTPException(
                409,
                f"تعدیل «{product.name}» باعث موجودی منفی می‌شود.",
            )

        delta_quantity = (abs(delta) / factor).quantize(
            Decimal("0.000000001"),
            rounding=ROUND_HALF_UP,
        )
        display_unit_cost = (base_cost * factor).quantize(
            Decimal("0.001"),
            rounding=ROUND_HALF_UP,
        )
        line_total = money(abs(delta) * base_cost)

        prepared.append({
            "index": index,
            "product": product,
            "product_name": product_data(product).get("name") or product.name,
            "warehouse": warehouse,
            "unit": unit_info["unit"],
            "unit_code": unit_info["unit_code"],
            "base_unit_code": unit_info["base_unit_code"],
            "base_unit": unit_info["base_unit"],
            "factor": factor,
            "counted": counted,
            "counted_base": counted_base,
            "on_hand": on_hand,
            "delta": delta,
            "delta_quantity": delta_quantity,
            "base_cost": base_cost,
            "display_unit_cost": display_unit_cost,
            "line_total": line_total,
            "valuation_method": valuation_method,
        })

    if not prepared:
        raise HTTPException(
            400,
            "هیچ مغایرتی وجود ندارد؛ موجودی شمارش‌شده با موجودی سیستم برابر است.",
        )

    description_parts = [reason_label]
    if note:
        description_parts.append(note)
    document_description = " — ".join(description_parts)

    history_lines = [{
        "product_id": item["product"].id,
        "product_name": item["product_name"],
        "warehouse": item["warehouse"],
        "unit": item["unit"],
        "system_before_base": plain_decimal_string(item["on_hand"]),
        "counted_quantity": plain_decimal_string(item["counted"]),
        "counted_base": plain_decimal_string(item["counted_base"]),
        "delta_base": plain_decimal_string(item["delta"]),
        "balance_after_base": plain_decimal_string(item["counted_base"]),
        "base_unit_cost": plain_decimal_string(item["base_cost"]),
        "valuation_method": item["valuation_method"],
    } for item in prepared]

    doc = InventoryDocument(
        document_no=f"TMP-{uuid4().hex[:20]}",
        document_type="adjustment",
        document_date=document_date,
        party_name="انبارگردانی",
        description=document_description,
        total_amount=money(
            sum((item["line_total"] for item in prepared), Decimal("0"))
        ),
        invoice_data={
            "adjustment_type": "stocktake",
            "reason": reason,
            "reason_label": reason_label,
            "description": note,
            "registered_by": "admin_authenticated_session",
            "lines": history_lines,
        },
        status="posted",
    )

    try:
        session.add(doc)
        await session.flush()
        doc.document_no = f"ADJ-{doc.id:08d}"

        for item in prepared:
            is_increase = item["delta"] > 0
            movement_description = (
                f"تعدیل افزایشی - {reason_label}"
                if is_increase
                else f"تعدیل کاهشی - {reason_label}"
            )
            if note:
                movement_description += f" - {note[:250]}"

            session.add(
                InventoryDocumentLine(
                    document_id=doc.id,
                    line_no=item["index"],
                    product_id=item["product"].id,
                    product_name=item["product_name"],
                    unit=item["unit"],
                    warehouse=item["warehouse"],
                    description=movement_description,
                    quantity=item["delta_quantity"],
                    unit_price=item["display_unit_cost"],
                    unit_cost=item["base_cost"],
                    line_total=item["line_total"],
                    unit_code=item["unit_code"],
                    base_unit_code=item["base_unit_code"],
                    base_unit=item["base_unit"],
                    unit_factor_to_base=item["factor"],
                    base_quantity=abs(item["delta"]),
                    condition="increase" if is_increase else "decrease",
                )
            )

            session.add(
                InventoryMovement(
                    product_id=item["product"].id,
                    product_name=item["product_name"],
                    movement_date=document_date,
                    warehouse=item["warehouse"],
                    quantity_delta=item["delta"],
                    unit_cost=item["base_cost"],
                    source_type="stock_adjustment",
                    source_id=doc.id,
                    source_line=item["index"],
                    description=movement_description[:500],
                )
            )

        await session.commit()

    except Exception:
        await session.rollback()
        raise

    return {
        "ok": True,
        "document": json_document(doc),
        "lines": history_lines,
        "message": (
            f"انبارگردانی ثبت شد؛ {len(prepared)} ردیف دارای مغایرت اصلاح شد."
        ),
    }


@router.get("/api/stock-adjustments")
async def list_stock_adjustments(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    documents = (
        await session.scalars(
            select(InventoryDocument)
            .where(
                InventoryDocument.document_type == "adjustment",
                InventoryDocument.document_no.like("ADJ-%"),
            )
            .order_by(InventoryDocument.id.desc())
            .limit(50)
        )
    ).all()

    result = []
    for doc in documents:
        data = doc.invoice_data if isinstance(doc.invoice_data, dict) else {}
        result.append({
            **json_document(doc),
            "reason": data.get("reason") or "",
            "reason_label": data.get("reason_label") or "",
            "registered_by": data.get("registered_by") or "",
            "lines": data.get("lines") if isinstance(data.get("lines"), list) else [],
            "created_at": (
                doc.created_at.isoformat()
                if doc.created_at is not None
                else None
            ),
        })

    return {"ok": True, "documents": result}


# ---------------------------------------------------------
# OPENING STOCK
# ---------------------------------------------------------

@router.post("/api/opening-stock")
async def create_opening_stock(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    document_date = valid_date(body.get("document_date"))
    raw_lines = body.get("lines")

    if not isinstance(raw_lines, list) or not raw_lines:
        raise HTTPException(400, "حداقل یک کالا برای موجودی اول دوره لازم است.")

    ids = [int(x.get("product_id") or 0) for x in raw_lines]
    if any(x <= 0 for x in ids):
        raise HTTPException(400, "کالای یکی از ردیف‌ها معتبر نیست.")

    products = await locked_products(session, ids)
    prepared = []

    for index, raw in enumerate(raw_lines, start=1):
        product = products[int(raw["product_id"])]
        data = product_data(product)

        warehouse = str(raw.get("warehouse") or "main").strip()
        warehouse_record = await session.get(InventoryWarehouse, warehouse)
        if not warehouse_record or not warehouse_record.is_active:
            raise HTTPException(
                400,
                detail=f"انبار انتخاب‌شده برای «{product.name}» معتبر یا فعال نیست.",
            )

        if not await product_is_tracked(session, product):
            raise HTTPException(400, f"«{product.name}» کالای انباردار نیست.")

        quantity = decimal_value(raw.get("quantity"), "موجودی اول دوره", max_scale=9)
        cost = decimal_value(
            raw.get("unit_cost"),
            "بهای واحد",
            allow_zero=True,
            max_scale=3,
        )
        unit_name = str(
            raw.get("unit") or data.get("unit") or ""
        )[:40]

        resolved_unit = await resolve_product_unit(
            session,
            product,
            quantity,
            unit_code=raw.get("unit_code"),
            unit_name=unit_name,
            unit_price=cost,
        )

        existing = await session.scalar(
            select(InventoryMovement.id)
            .where(InventoryMovement.product_id == product.id)
            .limit(1)
        )
        if existing:
            raise HTTPException(
                409,
                detail=f"برای «{product.name}» قبلاً گردش انبار ثبت شده است.",
            )

        prepared.append({
            "index": index,
            "product": product,
            "data": data,
            "quantity": quantity,
            "cost": cost,
            "base_cost": resolved_unit["base_unit_cost"],
            "base_quantity": resolved_unit["base_quantity"],
            "unit": resolved_unit["unit"],
            "unit_code": resolved_unit["unit_code"],
            "base_unit_code": resolved_unit["base_unit_code"],
            "base_unit": resolved_unit["base_unit"],
            "unit_factor_to_base": resolved_unit["unit_factor_to_base"],
            "warehouse": warehouse,
            "line_total": money(quantity * cost),
        })

    doc = InventoryDocument(
        document_no=f"TMP-{uuid4().hex[:20]}",
        document_type="adjustment",
        document_date=document_date,
        description="موجودی اول دوره",
        total_amount=money(sum(item["line_total"] for item in prepared)),
        status="posted",
    )

    try:
        session.add(doc)
        await session.flush()
        doc.document_no = f"OPN-{doc.id:08d}"

        for item in prepared:
            index = item["index"]
            product = item["product"]
            data = item["data"]

            session.add(
                InventoryDocumentLine(
                    document_id=doc.id,
                    line_no=index,
                    product_id=product.id,
                    product_name=data.get("name") or product.name,
                    unit=item["unit"],
                    warehouse=item["warehouse"],
                    quantity=item["quantity"],
                    unit_price=item["cost"],
                    unit_cost=item["base_cost"],
                    line_total=item["line_total"],
                    unit_code=item["unit_code"],
                    base_unit_code=item["base_unit_code"],
                    base_unit=item["base_unit"],
                    unit_factor_to_base=item["unit_factor_to_base"],
                    base_quantity=item["base_quantity"],
                    condition="good",
                )
            )

            session.add(
                InventoryMovement(
                    product_id=product.id,
                    product_name=data.get("name") or product.name,
                    movement_date=document_date,
                    warehouse=item["warehouse"],
                    quantity_delta=item["base_quantity"],
                    unit_cost=item["base_cost"],
                    source_type="opening_stock",
                    source_id=doc.id,
                    source_line=index,
                    description="موجودی اول دوره",
                )
            )

        await session.commit()

    except Exception:
        await session.rollback()
        raise

    return {
        "ok": True,
        "document": json_document(doc),
        "message": "موجودی اول دوره ثبت شد.",
    }


# GV WAREHOUSE MANAGEMENT API V1

@router.get("/api/warehouses")
async def list_warehouses(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    rows = (
        await session.scalars(
            select(InventoryWarehouse).order_by(
                InventoryWarehouse.name,
                InventoryWarehouse.code,
            )
        )
    ).all()

    return {
        "warehouses": [
            {
                "code": row.code,
                "name": row.name,
                "is_active": row.is_active,
            }
            for row in rows
        ]
    }


@router.post("/api/warehouses")
async def create_warehouse(
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    name = str(body.get("name") or "").strip()
    if not name or len(name) > 100:
        raise HTTPException(400, "نام انبار باید بین ۱ تا ۱۰۰ نویسه باشد.")

    existing = (
        await session.scalars(select(InventoryWarehouse))
    ).all()

    if any(name_key(row.name) == name_key(name) for row in existing):
        raise HTTPException(409, "انبار دیگری با این نام وجود دارد.")

    warehouse = InventoryWarehouse(
        code=f"wh_{uuid4().hex[:12]}",
        name=name,
        is_active=True,
    )
    session.add(warehouse)
    await session.commit()
    await session.refresh(warehouse)

    return {
        "ok": True,
        "warehouse": {
            "code": warehouse.code,
            "name": warehouse.name,
            "is_active": warehouse.is_active,
        },
    }


@router.patch("/api/warehouses/{code}")
async def update_warehouse(
    code: str,
    body: dict,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    warehouse = await session.get(
        InventoryWarehouse,
        code,
        with_for_update=True,
    )
    if warehouse is None:
        raise HTTPException(404, "انبار پیدا نشد.")

    if "name" in body:
        name = str(body.get("name") or "").strip()
        if not name or len(name) > 100:
            raise HTTPException(400, "نام انبار باید بین ۱ تا ۱۰۰ نویسه باشد.")

        existing = (
            await session.scalars(
                select(InventoryWarehouse).where(
                    InventoryWarehouse.code != code
                )
            )
        ).all()

        if any(name_key(row.name) == name_key(name) for row in existing):
            raise HTTPException(409, "انبار دیگری با این نام وجود دارد.")

        warehouse.name = name

    if "is_active" in body:
        active = body["is_active"]
        if not isinstance(active, bool):
            raise HTTPException(400, "وضعیت انبار معتبر نیست.")

        if code in {"main", "quarantine"} and not active:
            raise HTTPException(
                409,
                "انبارهای سیستمی قابل غیرفعال‌سازی نیستند؛ فقط نام آن‌ها را تغییر دهید.",
            )

        if not active:
            if warehouse.is_active:
                other_active = await session.scalar(
                    select(func.count()).select_from(InventoryWarehouse).where(
                        InventoryWarehouse.is_active.is_(True),
                        InventoryWarehouse.code != code,
                    )
                )
                if int(other_active or 0) == 0:
                    raise HTTPException(409, "حداقل یک انبار باید فعال باقی بماند.")

            balance = await session.scalar(
                select(
                    func.coalesce(
                        func.sum(InventoryMovement.quantity_delta), 0
                    )
                ).where(InventoryMovement.warehouse == code)
            )
            if Decimal(balance or 0) != 0:
                raise HTTPException(
                    409,
                    "مانده موجودی این انبار صفر نیست؛ ابتدا موجودی آن را تعیین تکلیف کنید.",
                )

        warehouse.is_active = active

    await session.commit()
    await session.refresh(warehouse)

    return {
        "ok": True,
        "warehouse": {
            "code": warehouse.code,
            "name": warehouse.name,
            "is_active": warehouse.is_active,
        },
    }


@router.delete("/api/warehouses/{code}")
async def delete_warehouse(
    code: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    api_auth(request)

    warehouse = await session.get(
        InventoryWarehouse,
        code,
        with_for_update=True,
    )
    if warehouse is None:
        return {"ok": True}

    if code in {"main", "quarantine"}:
        raise HTTPException(
            409,
            "انبارهای سیستمی قابل حذف نیستند؛ فقط نام آن‌ها را تغییر دهید.",
        )

    has_movements = await session.scalar(
        select(InventoryMovement.id)
        .where(InventoryMovement.warehouse == code)
        .limit(1)
    )

    if has_movements:
        raise HTTPException(
            409,
            "این انبار سابقه گردش دارد و قابل حذف نیست؛ آن را غیرفعال کنید.",
        )

    await session.delete(warehouse)
    await session.commit()

    return {"ok": True}

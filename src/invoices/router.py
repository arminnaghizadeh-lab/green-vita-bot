from pathlib import Path
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from fastapi.responses import FileResponse, RedirectResponse, Response, HTMLResponse
from playwright.async_api import async_playwright
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .compat import get_session, require_admin
from .models import InvCustomer, Invoice, InvProduct
from .product_codes import (
    get_product_category,
    list_product_categories,
    next_product_code,
    normalize_product_category,
)
from .name_sync import (
    sync_customer_invoice_names,
    sync_product_invoice_names,
)
from src.core.numeric import plain_decimal_string, round_rial
from src.inventory.units import resolve_product_unit
from src.db.models.inventory import (
    InventoryDocument,
    InventoryMovement,
    InventoryProductUnit,
    InventoryUnit,
    InventoryWarehouse,
)

STATIC = Path(__file__).parent / "static" / "invoice.html"
INVOICE_ADMIN_TEMPLATES = Jinja2Templates(directory="src/admin/templates")
KINDS = {"c": InvCustomer, "p": InvProduct, "i": Invoice}
STATUSES = {"draft", "final", "void"}

# صفحهٔ فاکتور (اگر لاگین نباشد به /login می‌رود)
page_router = APIRouter()


@page_router.get("/admin/invoices", include_in_schema=False)
async def invoice_page(request: Request):
    try:
        require_admin(request)
    except HTTPException:
        return RedirectResponse("/login", status_code=302)

    html = STATIC.read_text(encoding="utf-8")

    # Use the exact shared dashboard partials.
    topbar = INVOICE_ADMIN_TEMPLATES.get_template(
        "partials/admin-topbar.html"
    ).render(request=request)

    sidebar = INVOICE_ADMIN_TEMPLATES.get_template(
        "partials/admin-sidebar.html"
    ).render(request=request)

    # Load the same dashboard stylesheets, in the same order.
    dashboard_styles = """
<link rel="stylesheet" href="/static/css/admin.css">
<link rel="stylesheet" href="/static/css/dashboard-redesign.css?v=gv-mobile-menu-one-column-v1">
<link rel="stylesheet" href="/static/css/global-vazir.css?v=20261119-remove-after-v1">
<link rel="stylesheet" href="/static/css/gv-tokens.css?v=1">
<link rel="stylesheet" href="/static/css/gv-luxury-theme.css?v=13">
<link rel="stylesheet" href="/static/css/gv-modern-admin.css?v=1">
<link rel="stylesheet" href="/static/css/green-vita-final.css?v=20260914-final9">
"""

    if html.count("</title>") != 1:
        raise RuntimeError("Unexpected invoice HTML title structure.")
    if html.count("<body>") != 1 or html.count("</body>") != 1:
        raise RuntimeError("Unexpected invoice HTML body structure.")

    html = html.replace(
        "</title>",
        "</title>\n" + dashboard_styles,
        1,
    )

    # Keep the invoice itself intact while applying dashboard layout.
    invoice_layout_css = """
<style id="gv-invoice-dashboard-layout-v2">
html body.gv-dashboard.gv-invoice-page {
    padding: 0 !important;
    min-height: 100vh !important;
    box-sizing: border-box !important;
}

/* Desktop: reserve the complete right sidebar column. */
body.gv-dashboard.gv-invoice-page aside#gv-mobile-sidebar {
    position: fixed !important;
    top: 0 !important;
    right: 0 !important;
    bottom: 0 !important;
    left: auto !important;
    width: 250px !important;
    max-width: 250px !important;
    height: 100vh !important;
    display: flex !important;
    transform: none !important;
    visibility: visible !important;
    z-index: 9990 !important;
}

body.gv-dashboard.gv-invoice-page main.gv-command-main.gv-invoice-command-main {
    display: block !important;
    position: relative !important;
    z-index: 1 !important;
    float: none !important;
    transform: none !important;
    width: calc(100% - 282px) !important;
    max-width: none !important;
    min-width: 0 !important;
    margin: 28px 266px 50px 16px !important;
    padding: 12px !important;
    box-sizing: border-box !important;
}

.gv-invoice-page .invoice-nav {
    display: none !important;
}

/* Mobile: keep the dashboard sidebar as a slide-out drawer. */
@media (max-width: 768px) {
    body.gv-dashboard.gv-invoice-page aside#gv-mobile-sidebar {
        top: 0 !important;
        right: 0 !important;
        bottom: 0 !important;
        left: auto !important;
        width: min(82vw, 310px) !important;
        max-width: 310px !important;
        transform: translateX(105%) !important;
        transition: transform .25s ease !important;
        z-index: 10002 !important;
    }

    body.gv-dashboard.gv-invoice-page aside#gv-mobile-sidebar.open {
        transform: translateX(0) !important;
    }

    body.gv-dashboard.gv-invoice-page main.gv-command-main.gv-invoice-command-main {
        width: auto !important;
        max-width: none !important;
        margin: 56px 12px 30px !important;
        padding: 12px !important;
    }
}

@media (min-width: 769px) {
    body.gv-dashboard.gv-invoice-page #gv-mobile-menu-toggle,
    body.gv-dashboard.gv-invoice-page #gv-mobile-menu-overlay {
        display: none !important;
    }
}

@media print {
    body.gv-dashboard.gv-invoice-page {
        padding: 0 !important;
        margin: 0 !important;
    }

    body.gv-dashboard.gv-invoice-page aside#gv-mobile-sidebar,
    body.gv-dashboard.gv-invoice-page header.gv-admin-topbar,
    body.gv-dashboard.gv-invoice-page #gv-mobile-menu-overlay,
    body.gv-dashboard.gv-invoice-page #gv-mobile-menu-toggle {
        display: none !important;
    }

    body.gv-dashboard.gv-invoice-page main.gv-command-main.gv-invoice-command-main {
        display: block !important;
        width: 100% !important;
        max-width: none !important;
        margin: 0 !important;
        padding: 0 !important;
    }
}
</style>
"""

    html = html.replace(
        "</head>",
        invoice_layout_css + "\n</head>",
        1,
    )

    # Match dashboard partial order and wrap invoice content in its layout.
    body_open = (
        '<body class="gv-dashboard rv-layout gv-invoice-page">'
        + topbar
        + sidebar
        + '<main class="container gv-command-main gv-invoice-command-main">'
    )

    html = html.replace("<body>", body_open, 1)
    html = html.replace("</body>", "</main></body>", 1)

    return HTMLResponse(html)


# API (همه نیازمند ادمین)
api = APIRouter(prefix="/admin/api/invoices", dependencies=[Depends(require_admin)])

_T = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def num(v) -> float:
    s = str(v or "").translate(_T)
    for ch in ",٬،\u00a0 ":
        s = s.replace(ch, "")
    try:
        return float(s or 0)
    except ValueError:
        return 0.0


def payable(d: dict) -> int:
    subtotal = Decimal("0")
    for row in d.get("rows", []):
        quantity = Decimal(plain_decimal_string(row.get("q") or "0"))
        unit_price = round_rial(row.get("p") or "0")
        subtotal += round_rial(quantity * unit_price)

    subtotal = round_rial(subtotal)
    discount = round_rial(d.get("disc") or "0")
    vat = Decimal(plain_decimal_string(d.get("vat") or "0"))
    vat_amount = round_rial(
        (subtotal - discount) * vat / Decimal("100")
    )
    return int(round_rial(subtotal - discount + vat_amount))


# GV INVOICE MASTER DATA REFERENCE PROTECTION V1
def _name_key(value) -> str:
    return " ".join(
        str(value or "").translate(_T).casefold().split()
    )


def _record_name_keys(record) -> set[str]:
    data = record.data if isinstance(record.data, dict) else {}
    candidates = [data.get("name"), record.name]

    aliases = data.get("legacy_names")
    if isinstance(aliases, list):
        candidates.extend(x for x in aliases if isinstance(x, str))

    return {
        _name_key(value)
        for value in candidates
        if _name_key(value)
    }


async def _is_referenced(
    s: AsyncSession,
    kind: str,
    name: str,
) -> bool:
    target = _name_key(name)
    if not target:
        return False

    invoices = (
        await s.scalars(select(Invoice.data))
    ).all()

    for invoice in invoices:
        if not isinstance(invoice, dict):
            continue

        if kind == "c":
            customer = invoice.get("cust")
            if (
                isinstance(customer, dict)
                and _name_key(customer.get("name")) == target
            ):
                return True

        elif kind == "p":
            rows = invoice.get("rows")
            if not isinstance(rows, list):
                continue

            for row in rows:
                if (
                    isinstance(row, dict)
                    and _name_key(row.get("n")) == target
                ):
                    return True

    return False


def _reference_error(kind: str, action: str) -> str:
    noun = "مشتری" if kind == "c" else "کالا یا خدمت"
    if action == "delete":
        return f"این {noun} در یک یا چند فاکتور استفاده شده و قابل حذف نیست."
    return f"نام این {noun} در فاکتورهای قبلی استفاده شده و قابل تغییر نیست."


# GV SALE INVENTORY TRANSACTION V1
def _inventory_enabled(data: dict) -> bool:
    value = data.get("track_inventory")
    return value is True or str(value or "").strip().lower() in {
        "1", "true", "yes", "on", "کالا", "انباردار"
    }


def _inventory_quantity(value) -> Decimal:
    raw = str(value if value is not None else "0").translate(_T)
    for char in (",", "٬", "،", "\u00a0", " "):
        raw = raw.replace(char, "")
    try:
        qty = Decimal(raw or "0")
    except InvalidOperation as exc:
        raise HTTPException(400, "تعداد یکی از کالاهای انباردار معتبر نیست.") from exc

    if not qty.is_finite() or qty <= 0:
        raise HTTPException(400, "تعداد کالای انباردار باید بیشتر از صفر باشد.")

    if qty.as_tuple().exponent < -9:
        raise HTTPException(
            400,
            "تعداد کالا حداکثر می‌تواند ۹ رقم اعشار داشته باشد.",
        )

    return qty.quantize(Decimal("0.000000001"))


async def _post_sale_inventory(
    s: AsyncSession,
    invoice_id: int,
    invoice_data: dict,
    source_type: str = "sale_invoice",
    source_line_offset: int = 0,
    description_prefix: str = "فروش فاکتور",
) -> None:
    products = (
        await s.scalars(
            select(InvProduct).order_by(InvProduct.id).with_for_update()
        )
    ).all()

    product_by_name = {}

    for product in products:
        for key in _record_name_keys(product):
            product_by_name.setdefault(key, {})[product.id] = product

    warehouses = (
        await s.scalars(
            select(InventoryWarehouse).where(
                InventoryWarehouse.is_active.is_(True)
            )
        )
    ).all()
    warehouse_by_code = {str(item.code): item for item in warehouses}

    stock_lines = []
    required = {}

    for index, row in enumerate(invoice_data.get("rows", []), start=1):
        if not isinstance(row, dict):
            continue

        row_name = _name_key(row.get("n"))
        if not row_name:
            continue

        matches = list(product_by_name.get(row_name, {}).values())
        if not matches:
            raise HTTPException(
                409,
                detail=(
                    f"کالا/خدمت ردیف {index} با نام «{row.get('n', '')}» "
                    "در بانک کالا و خدمات ثبت نشده است. ابتدا آن را با دسته‌بندی معتبر ثبت کنید."
                ),
            )
        if len(matches) > 1:
            raise HTTPException(
                409,
                detail=(
                    f"نام کالا/خدمت ردیف {index} به چند پرونده اشاره می‌کند؛ "
                    "نام را یکتا کنید."
                ),
            )

        product = matches[0]
        data = product.data if isinstance(product.data, dict) else {}
        if not _inventory_enabled(data):
            continue

        warehouse = str(row.get("warehouse") or "main").strip()
        if warehouse not in warehouse_by_code:
            raise HTTPException(
                400,
                detail=f"انبار انتخاب‌شده برای «{product.name}» معتبر یا فعال نیست.",
            )

        qty = _inventory_quantity(row.get("q"))
        resolved_unit = await resolve_product_unit(
            s,
            product,
            qty,
            unit_code=row.get("unit_code"),
            unit_name=str(row.get("u") or data.get("unit") or ""),
        )

        base_quantity = resolved_unit["base_quantity"]
        stock_key = (product.id, warehouse)
        required[stock_key] = (
            required.get(stock_key, Decimal("0")) + base_quantity
        )

        movement_source_line = index + source_line_offset
        row.update({
            "product_id": product.id,
            "u": resolved_unit["unit"],
            "unit_code": resolved_unit["unit_code"],
            "base_unit_code": resolved_unit["base_unit_code"],
            "base_unit": resolved_unit["base_unit"],
            "unit_factor_to_base": plain_decimal_string(
                resolved_unit["unit_factor_to_base"]
            ),
            "base_quantity": plain_decimal_string(base_quantity),
            "_inventory_source_type": source_type,
            "_inventory_source_line": movement_source_line,
        })

        stock_lines.append((
            index,
            product,
            row,
            qty,
            base_quantity,
            warehouse,
            movement_source_line,
        ))

    average_costs = {}

    for (product_id, warehouse), requested in required.items():
        on_hand, stock_value = (
            await s.execute(
                select(
                    func.coalesce(func.sum(InventoryMovement.quantity_delta), 0),
                    func.coalesce(
                        func.sum(
                            InventoryMovement.quantity_delta
                            * InventoryMovement.unit_cost
                        ),
                        0,
                    ),
                ).where(
                    InventoryMovement.product_id == product_id,
                    InventoryMovement.warehouse == warehouse,
                )
            )
        ).one()

        on_hand = Decimal(on_hand or 0)
        stock_value = Decimal(stock_value or 0)

        product = next(p for p in products if p.id == product_id)
        warehouse_label = warehouse_by_code[warehouse].name

        if on_hand < requested:
            available = str(on_hand.normalize()).translate(
                str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹.")
            )
            needed = str(requested.normalize()).translate(
                str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹.")
            )
            raise HTTPException(
                409,
                detail=(
                    f"موجودی «{product.name}» در {warehouse_label} کافی نیست. "
                    f"موجودی: {available}؛ درخواست: {needed}."
                ),
            )

        average_costs[(product_id, warehouse)] = (
            (stock_value / on_hand).quantize(
                Decimal("0.000000001"),
                rounding=ROUND_HALF_UP,
            )
            if on_hand > 0
            else Decimal("0")
        )

    for (
        line_no,
        product,
        row,
        qty,
        base_quantity,
        warehouse,
        movement_source_line,
    ) in stock_lines:
        base_unit_cost = average_costs[(product.id, warehouse)]
        row["base_unit_cost"] = plain_decimal_string(base_unit_cost)

        s.add(
            InventoryMovement(
                product_id=product.id,
                product_name=product.name,
                movement_date=date.today(),
                warehouse=warehouse,
                quantity_delta=-base_quantity,
                unit_cost=base_unit_cost,
                source_type=source_type,
                source_id=invoice_id,
                source_line=movement_source_line,
                description=f"{description_prefix} {invoice_data.get('no', '')}",
            )
        )


async def _reverse_sale_inventory(
    s: AsyncSession,
    invoice_id: int,
) -> None:
    existing_reversal = await s.scalar(
        select(InventoryMovement.id)
        .where(
            InventoryMovement.source_type == "sale_void",
            InventoryMovement.source_id == invoice_id,
        )
        .limit(1)
    )
    if existing_reversal:
        return

    original_moves = (
        await s.scalars(
            select(InventoryMovement)
            .where(
                InventoryMovement.source_type == "sale_invoice",
                InventoryMovement.source_id == invoice_id,
            )
            .order_by(InventoryMovement.source_line)
        )
    ).all()

    for movement in original_moves:
        s.add(
            InventoryMovement(
                product_id=movement.product_id,
                product_name=movement.product_name,
                movement_date=date.today(),
                warehouse=movement.warehouse,
                quantity_delta=-Decimal(movement.quantity_delta),
                unit_cost=movement.unit_cost,
                source_type="sale_void",
                source_id=invoice_id,
                source_line=movement.source_line,
                description=f"برگشت موجودی بابت ابطال فاکتور {invoice_id}",
            )
        )


async def _resolve_invoice_customer_id(
    s: AsyncSession,
    candidate_id,
    customer_name: str,
    *,
    fallback_id: int | None = None,
) -> int:
    target = _name_key(customer_name)
    if not target:
        raise HTTPException(400, "نام مشتری معتبر نیست.")

    if candidate_id not in (None, ""):
        if isinstance(candidate_id, bool):
            raise HTTPException(400, "شناسه مشتری معتبر نیست.")
        try:
            selected_id = int(str(candidate_id).strip())
        except (TypeError, ValueError):
            raise HTTPException(400, "شناسه مشتری معتبر نیست.")

        customer = await s.scalar(
            select(InvCustomer)
            .where(InvCustomer.id == selected_id)
            .with_for_update()
        )
        if customer is None:
            raise HTTPException(404, "پرونده مشتری پیدا نشد.")

        data = customer.data if isinstance(customer.data, dict) else {}
        stored_name = data.get("name") or customer.name

        if target not in _record_name_keys(customer):
            raise HTTPException(
                409,
                "نام مشتری با پرونده انتخاب‌شده یا نام تاریخی آن مطابقت ندارد.",
            )
        return customer.id

    if fallback_id is not None:
        previous = await s.get(InvCustomer, fallback_id)
        if previous is not None:
            data = previous.data if isinstance(previous.data, dict) else {}
            if target in _record_name_keys(previous):
                return previous.id

    customers = (await s.scalars(select(InvCustomer))).all()
    matches = []

    for customer in customers:
        data = customer.data if isinstance(customer.data, dict) else {}
        if target in _record_name_keys(customer):
            matches.append(customer)

    if len(matches) > 1:
        raise HTTPException(
            409,
            "چند پرونده مشتری با این نام وجود دارد؛ شناسه مشتری باید مشخص شود.",
        )

    if len(matches) == 1:
        return matches[0].id

    raise HTTPException(
        409,
        "پرونده این مشتری در بانک اطلاعات پیدا نشد؛ ابتدا مشتری را ثبت کنید.",
    )


@api.get("/bootstrap")
async def bootstrap(s: AsyncSession = Depends(get_session)):
    c = (await s.scalars(
        select(InvCustomer.data).order_by(InvCustomer.name)
    )).all()

    product_rows = (await s.scalars(
        select(InvProduct).order_by(InvProduct.name)
    )).all()

    base_unit_rows = (
        await s.execute(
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
        await s.execute(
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

    unit_rows = (
        await s.scalars(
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
        for unit in unit_rows
    ]

    p = []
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
        item["purchase_price_manual"] = plain_decimal_string(item.get("purchase_price_manual") or item.get("purchase_price") or "0")
        if "min_stock" in item:
            item["min_stock"] = plain_decimal_string(item["min_stock"])
        p.append(item)

    warehouse_rows = (await s.scalars(
        select(InventoryWarehouse)
        .where(InventoryWarehouse.is_active.is_(True))
        .order_by(InventoryWarehouse.name, InventoryWarehouse.code)
    )).all()
    w = [{"code": item.code, "name": item.name} for item in warehouse_rows]

    invoice_rows = (await s.scalars(
        select(Invoice).order_by(Invoice.id.desc())
    )).all()

    invoices = []
    for invoice in invoice_rows:
        item = dict(invoice.data) if isinstance(invoice.data, dict) else {}
        # Relational metadata is returned separately from the historical JSON snapshot.
        rows = item.get("rows")
        if isinstance(rows, list):
            normalized_rows = []
            for row in rows:
                if not isinstance(row, dict):
                    normalized_rows.append(row)
                    continue
                clean = dict(row)
                for key in (
                    "q", "p", "price", "unit_price",
                    "unit_cost", "line_total"
                ):
                    if key in clean:
                        clean[key] = plain_decimal_string(clean[key])
                normalized_rows.append(clean)
            item["rows"] = normalized_rows

        for key in ("disc", "vat"):
            if key in item:
                item[key] = plain_decimal_string(item[key])

        item["customer_id"] = invoice.customer_id
        invoices.append(item)

    nos = (await s.scalars(select(Invoice.no))).all()
    nums = [int(x) for x in nos if x.isdigit()]

    category_rows = await list_product_categories(
        s,
        active_only=False,
    )
    categories = [
        {
            "code_prefix": item.code_prefix,
            "name": item.name,
            "is_tracked": bool(item.is_tracked),
            "is_active": bool(item.is_active),
        }
        for item in category_rows
    ]

    return {
        "c": c,
        "p": p,
        "w": w,
        "i": invoices,
        "n": (max(nums) if nums else 1000) + 1,
        "categories": categories,
        "units": units,
    }



async def _reconcile_sale_inventory(
    s: AsyncSession,
    invoice_id: int,
    invoice_data: dict,
    requested_status: str,
) -> None:
    """Append exact reversals of old movements, then optionally post the edit."""
    movements = (
        await s.scalars(
            select(InventoryMovement)
            .where(
                InventoryMovement.source_id == invoice_id,
                InventoryMovement.source_type.in_(
                    ["sale_invoice", "sale_void", "sale_edit"]
                ),
            )
            .order_by(InventoryMovement.id)
            .with_for_update()
        )
    ).all()

    quantity_by_stock = {}
    names_by_stock = {}

    for movement in movements:
        key = (int(movement.product_id), str(movement.warehouse))
        quantity = Decimal(movement.quantity_delta)
        quantity_by_stock[key] = (
            quantity_by_stock.get(key, Decimal("0")) + quantity
        )
        names_by_stock[key] = movement.product_name

    # Verify that removing the previous net sale effect cannot make stock negative.
    for (product_id, warehouse), old_quantity in quantity_by_stock.items():
        balance = await s.scalar(
            select(
                func.coalesce(
                    func.sum(InventoryMovement.quantity_delta), 0
                )
            ).where(
                InventoryMovement.product_id == product_id,
                InventoryMovement.warehouse == warehouse,
            )
        )

        if Decimal(balance or 0) - old_quantity < 0:
            raise HTTPException(
                409,
                f"موجودی «{names_by_stock[(product_id, warehouse)]}» "
                f"در انبار «{warehouse}» برای اصلاح فاکتور کافی نیست.",
            )

    next_line = max(
        (
            movement.source_line
            for movement in movements
            if movement.source_type == "sale_edit"
        ),
        default=0,
    )

    # Reverse each historical movement using its exact original unit cost.
    for movement in movements:
        next_line += 1
        s.add(
            InventoryMovement(
                product_id=movement.product_id,
                product_name=movement.product_name,
                movement_date=date.today(),
                warehouse=movement.warehouse,
                quantity_delta=-Decimal(movement.quantity_delta),
                unit_cost=movement.unit_cost,
                source_type="sale_edit",
                source_id=invoice_id,
                source_line=next_line,
                description=f"خنثی‌سازی دقیق گردش قبلی فاکتور فروش {invoice_id}",
            )
        )

    await s.flush()

    if requested_status == "final":
        await _post_sale_inventory(
            s,
            invoice_id,
            invoice_data,
            source_type="sale_edit",
            source_line_offset=next_line,
            description_prefix="اعمال اصلاح فاکتور فروش",
        )


@api.put("/{kind}/{oid}")
async def put_item(
    kind: str,
    oid: int,
    body: dict,
    s: AsyncSession = Depends(get_session),
):
    M = KINDS.get(kind)
    if not M:
        raise HTTPException(404, "unknown kind")
    if int(body.get("id", -1)) != oid:
        raise HTTPException(400, "id mismatch")

    if kind == "i":
        rows = body.get("rows")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    for key in ("p", "price", "unit_price"):
                        if key in row:
                            row[key] = plain_decimal_string(round_rial(row[key]))
        if "disc" in body:
            body["disc"] = plain_decimal_string(round_rial(body["disc"]))

    if kind == "p":
        purchase_price_was_supplied = "purchase_price" in body
        sale_price = str(body.get("sale_price", body.get("price", "0")) or "0")
        body["sale_price"] = sale_price
        body["price"] = sale_price
        body["purchase_price"] = str(body.get("purchase_price") or "0")
        # Unit options are derived from inventory_product_units;
        # do not duplicate this UI-only catalog data in product JSON.
        body.pop("unit_options", None)
    vals = {"data": body, "updated_at": func.now()}
    new_product_unit_code = None
    name_changed = False
    old_names = []

    if kind == "i":
        # Keep relational customer_id out of the historical JSON snapshot.
        supplied_customer_id = body.pop("customer_id", None)
        status = body.get("status")
        if status not in STATUSES:
            raise HTTPException(400, "bad status")

        old = await s.scalar(
            select(Invoice)
            .where(Invoice.id == oid)
            .with_for_update()
        )

        if old is None:
            if status == "void":
                raise HTTPException(400, "فاکتور جدید را نمی‌توان مستقیم باطل کرد.")
            if status == "final":
                await _post_sale_inventory(s, oid, body)
        else:
            posted_return_id = await s.scalar(
                select(InventoryDocument.id)
                .where(
                    InventoryDocument.reference_invoice_id == oid,
                    InventoryDocument.document_type == "sales_return",
                    InventoryDocument.status == "posted",
                )
                .limit(1)
            )

            if posted_return_id is not None:
                raise HTTPException(
                    409,
                    detail=(
                        "این فاکتور برگشت از فروش ثبت‌شده دارد و برای حفظ "
                        "ارتباط ردیف‌ها و موجودی، ویرایش یا ابطال آن مجاز نیست."
                    ),
                )

            await _reconcile_sale_inventory(s, oid, body, status)

        cust = body.get("cust") or {}
        customer_name = str(cust.get("name", "")).strip()[:200]
        invoice_no = str(body.get("no", "")).strip()[:32]

        if not invoice_no or not customer_name:
            raise HTTPException(400, "no and customer required")

        vals["customer_id"] = await _resolve_invoice_customer_id(
            s,
            supplied_customer_id,
            customer_name,
            fallback_id=old.customer_id if old else None,
        )

        vals.update(
            no=invoice_no,
            status=status,
            customer_name=customer_name,
            date_text=str(body.get("date", ""))[:16],
            payable=payable(body),
        )

    else:
        old = await s.scalar(
            select(M)
            .where(M.id == oid)
            .with_for_update()
        )

        if kind == "p":
            old_product_data = (
                dict(old.data)
                if old is not None and isinstance(old.data, dict)
                else {}
            )
            submitted_price = str(body.get("purchase_price") or "0")
            previous_price = str(old_product_data.get("purchase_price") or "0")
            explicit_manual = body.get("purchase_price_manual")
            if explicit_manual is not None:
                manual_price = explicit_manual
            elif old is None:
                manual_price = submitted_price
            elif purchase_price_was_supplied and submitted_price != previous_price:
                manual_price = submitted_price
            else:
                manual_price = old_product_data.get(
                    "purchase_price_manual", previous_price
                )
            body["purchase_price_manual"] = str(manual_price or "0")

            requested_category = (
                body.get("category")
                or (old.category if old is not None else None)
            )

            try:
                category = normalize_product_category(
                    requested_category
                )

                category_record = await get_product_category(
                    s,
                    category,
                    allow_inactive=(
                        old is not None and category == old.category
                    ),
                )
            except ValueError as exc:
                raise HTTPException(400, str(exc))

            if old is not None and category != old.category:
                old_category_record = await get_product_category(
                    s,
                    old.category,
                    allow_inactive=True,
                )

                was_tracked = bool(old_category_record.is_tracked)
                will_be_tracked = bool(category_record.is_tracked)

                if was_tracked and not will_be_tracked:
                    has_history = await s.scalar(
                        select(InventoryMovement.id)
                        .where(InventoryMovement.product_id == oid)
                        .limit(1)
                    )
                    if has_history:
                        raise HTTPException(
                            409,
                            detail="کالایی که سابقه گردش انبار دارد، نمی‌تواند به خدمت تبدیل شود.",
                        )

            if old is not None and category == old.category:
                code = old.code
            else:
                code = await next_product_code(s, category)

            vals["category"] = category
            vals["code"] = code
            body["category"] = category
            body["track_inventory"] = bool(category_record.is_tracked)

            if not category_record.is_tracked:
                body["min_stock"] = "0"

            body.pop("code", None)

            if old is None:
                requested_unit_code = str(
                    body.get("unit_code") or ""
                ).strip()

                if not requested_unit_code:
                    raise HTTPException(
                        400,
                        "واحد پایه کالا را از فهرست واحدها انتخاب کنید.",
                    )

                unit_record = await s.get(
                    InventoryUnit,
                    requested_unit_code,
                )

                if unit_record is None or not unit_record.is_active:
                    raise HTTPException(
                        400,
                        "واحد انتخاب‌شده وجود ندارد یا غیرفعال است.",
                    )

                body["unit_code"] = unit_record.code
                body["unit"] = unit_record.name
                new_product_unit_code = unit_record.code

            else:
                base_mapping = await s.scalar(
                    select(InventoryProductUnit)
                    .where(
                        InventoryProductUnit.product_id == oid,
                        InventoryProductUnit.is_base.is_(True),
                        InventoryProductUnit.is_active.is_(True),
                    )
                    .with_for_update()
                )

                if base_mapping is None:
                    raise HTTPException(
                        409,
                        "واحد پایه این کالا در اطلاعات انبار ثبت نشده است؛ "
                        "ابتدا از اطلاعات پایه آن را اصلاح کنید.",
                    )

                base_unit_record = await s.get(
                    InventoryUnit,
                    base_mapping.unit_code,
                )

                if (
                    base_unit_record is None
                    or not base_unit_record.is_active
                ):
                    raise HTTPException(
                        409,
                        "واحد پایه ثبت‌شده این کالا غیرفعال یا نامعتبر است.",
                    )

                submitted_unit_code = str(
                    body.get("unit_code") or ""
                ).strip()

                if (
                    submitted_unit_code
                    and submitted_unit_code != base_unit_record.code
                ):
                    raise HTTPException(
                        409,
                        "تغییر واحد پایه از این مسیر مجاز نیست؛ "
                        "از مدیریت واحدهای کالا استفاده کنید.",
                    )

                body["unit_code"] = base_unit_record.code
                body["unit"] = base_unit_record.name

        vals["name"] = str(body.get("name", "")).strip()[:200]
        if not vals["name"]:
            raise HTTPException(400, "name required")

        if old:
            old_data = old.data if isinstance(old.data, dict) else {}
            old_name = str(old_data.get("name") or old.name or "").strip()
            aliases = old_data.get("legacy_names")
            aliases = list(aliases) if isinstance(aliases, list) else []
            old_names = [old.name, old_name, *aliases]

            name_changed = (
                _name_key(old_name) != _name_key(vals["name"])
                or _name_key(old.name) != _name_key(vals["name"])
            )

            if name_changed:
                new_key = _name_key(vals["name"])
                kept_aliases = []
                for candidate in old_names:
                    key = _name_key(candidate)
                    if (
                        key
                        and key != new_key
                        and key not in {_name_key(x) for x in kept_aliases}
                    ):
                        kept_aliases.append(str(candidate).strip())

                body["name"] = vals["name"]
                body["legacy_names"] = kept_aliases[-50:]

            if kind == "p" and _inventory_enabled(old_data):
                if not _inventory_enabled(body):
                    balances = (
                        await s.execute(
                            select(
                                InventoryMovement.warehouse,
                                func.coalesce(
                                    func.sum(InventoryMovement.quantity_delta), 0
                                ),
                            )
                            .where(InventoryMovement.product_id == oid)
                            .group_by(InventoryMovement.warehouse)
                        )
                    ).all()

                    if any(Decimal(balance or 0) != 0 for _, balance in balances):
                        raise HTTPException(
                            409,
                            detail="تا وقتی موجودی کالا صفر نشده، نمی‌توان انبارداری آن را غیرفعال کرد.",
                        )

    if old and name_changed:
        if kind == "c":
            await sync_customer_invoice_names(
                s, oid, old_names, vals["name"]
            )
        elif kind == "p":
            await sync_product_invoice_names(
                s, oid, old_names, vals["name"]
            )

    stmt = (
        insert(M)
        .values(id=oid, **vals)
        .on_conflict_do_update(index_elements=[M.id], set_=vals)
    )

    try:
        await s.execute(stmt)

        if kind == "p" and new_product_unit_code is not None:
            s.add(
                InventoryProductUnit(
                    product_id=oid,
                    unit_code=new_product_unit_code,
                    factor_to_base=Decimal("1"),
                    is_base=True,
                    is_active=True,
                )
            )
            await s.flush()

        if kind == "p":
            from src.admin.routers.product_pricing import sync_latest_purchase_prices
            await sync_latest_purchase_prices(s, {oid})
        await s.commit()
    except IntegrityError:
        await s.rollback()
        raise HTTPException(409, "duplicate invoice number")

    result = {"ok": True}
    if kind == "p":
        result["record"] = {
            "id": oid,
            "code": vals["code"],
            "category": vals["category"],
            "unit_code": body.get("unit_code"),
            "unit": body.get("unit"),
        }
    return result



@api.post("/i/{oid}/convert")
async def convert_sales_invoice(
    oid: int,
    s: AsyncSession = Depends(get_session),
):
    old = await s.scalar(
        select(Invoice)
        .where(Invoice.id == oid)
        .with_for_update()
    )
    if old is None:
        raise HTTPException(404, "پیش‌فاکتور فروش پیدا نشد.")
    if old.status != "draft":
        raise HTTPException(
            409,
            "این پیش‌فاکتور قبلاً تبدیل شده یا دیگر قابل تبدیل نیست.",
        )

    body = dict(old.data) if isinstance(old.data, dict) else {}
    if not isinstance(body.get("cust"), dict) or not isinstance(body.get("rows"), list):
        raise HTTPException(409, "اطلاعات پیش‌فاکتور برای تبدیل کامل نیست.")

    body.update({
        "id": oid,
        "status": "final",
        "customer_id": old.customer_id,
    })
    return await put_item("i", oid, body, s)


@api.delete("/{kind}/{oid}")
async def delete_item(kind: str, oid: int, s: AsyncSession = Depends(get_session)):
    M = KINDS.get(kind)
    if not M:
        raise HTTPException(404, "unknown kind")
    if kind == "i":  # فاکتور حذف نمی‌شود، فقط ابطال
        raise HTTPException(405, "invoices cannot be deleted; void instead")

    record = await s.get(M, oid)
    if record:
        data = record.data if isinstance(record.data, dict) else {}
        name = data.get("name", "")

        if await _is_referenced(s, kind, name):
            raise HTTPException(
                409,
                detail=_reference_error(kind, "delete"),
            )

        if kind == "p":
            has_movement = await s.scalar(
                select(InventoryMovement.id)
                .where(InventoryMovement.product_id == oid)
                .limit(1)
            )
            if has_movement:
                raise HTTPException(
                    409,
                    detail="کالایی که سابقه گردش انبار دارد قابل حذف نیست.",
                )

    await s.execute(delete(M).where(M.id == oid))
    await s.commit()
    return {"ok": True}


@api.post("/pdf")
async def invoice_pdf(body: dict, request: Request):
    if not isinstance(body.get("cust"), dict) or not isinstance(body.get("rows"), list):
        raise HTTPException(400, "invalid invoice data")
    if body.get("status") not in (STATUSES | {"new"}):
        raise HTTPException(400, "invalid invoice status")

    session_cookie = request.cookies.get("session")
    if not session_cookie:
        raise HTTPException(401, "admin session required")

    base_url = "http://127.0.0.1:8000"

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--no-sandbox"],
            )
            try:
                context = await browser.new_context()
                await context.add_cookies([{
                    "name": "session",
                    "value": session_cookie,
                    "url": base_url,
                    "httpOnly": True,
                    "sameSite": "Lax",
                }])

                page = await context.new_page()
                await page.goto(
                    base_url + "/admin/invoices" + ("?mode=purchase" if body.get("_invoice_mode") == "purchase" else ""),
                    wait_until="networkidle",
                    timeout=30000,
                )
                await page.wait_for_function(
                    "window.gvInvoiceReady === true",
                    timeout=20000,
                )
                await page.evaluate(
                    "(data) => window.gvLoadInvoiceForPdf(data)",
                    body,
                )
                await page.evaluate(
                    "() => document.fonts.ready.then(() => true)"
                )
                await page.evaluate("""async () => {
                    await Promise.all(Array.from(document.images).map(img => {
                        if (img.complete) return Promise.resolve();
                        return new Promise(resolve => {
                            img.onload = resolve;
                            img.onerror = resolve;
                        });
                    }));
                }""")
                await page.emulate_media(media="print")
                pdf_bytes = await page.pdf(
                    format="A4",
                    print_background=True,
                    prefer_css_page_size=True,
                )
            finally:
                await browser.close()

        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'inline; filename="greenvita-invoice.pdf"',
                "Cache-Control": "no-store",
            },
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500, "PDF generation failed")

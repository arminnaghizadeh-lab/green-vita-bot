from sqlalchemy import func, select, update

from src.invoices.models import Invoice, InvCustomer, InvProduct
from src.db.models.inventory import InventoryDocumentLine, InventoryMovement


def _key(value):
    digits = str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
        "01234567890123456789",
    )
    return " ".join(str(value or "").translate(digits).casefold().split())


def _record_names(record):
    data = record.data if isinstance(record.data, dict) else {}
    values = [record.name, data.get("name")]
    aliases = data.get("legacy_names")
    if isinstance(aliases, list):
        values.extend(x for x in aliases if isinstance(x, str))
    return {_key(x) for x in values if _key(x)}


def _unique_keys(records, wanted, record_id):
    owners = {}
    for record in records:
        for key in _record_names(record):
            owners.setdefault(key, set()).add(record.id)

    for value in wanted:
        key = _key(value)
        if key:
            owners.setdefault(key, set()).add(record_id)

    return {
        _key(value)
        for value in wanted
        if _key(value) and owners.get(_key(value)) == {record_id}
    }


async def sync_customer_invoice_names(session, customer_id, old_names, new_name):
    customers = (await session.scalars(select(InvCustomer))).all()
    keys = _unique_keys(customers, old_names, customer_id)
    invoices = (await session.scalars(
        select(Invoice).where(
            (Invoice.customer_id == customer_id)
            | Invoice.customer_id.is_(None)
        )
    )).all()

    changed = 0
    for invoice in invoices:
        data = dict(invoice.data) if isinstance(invoice.data, dict) else {}
        customer = data.get("cust")
        customer = dict(customer) if isinstance(customer, dict) else {}

        linked = invoice.customer_id == customer_id
        json_match = _key(customer.get("name")) in keys
        column_match = _key(invoice.customer_name) in keys

        if not (linked or json_match or column_match):
            continue

        if linked or column_match:
            invoice.customer_name = new_name

        if linked or json_match:
            customer["name"] = new_name
            data["cust"] = customer
            invoice.data = data

        invoice.updated_at = func.now()
        changed += 1

    return changed


async def sync_product_invoice_names(session, product_id, old_names, new_name):
    products = (await session.scalars(select(InvProduct))).all()
    keys = _unique_keys(products, old_names, product_id)
    invoices = (await session.scalars(select(Invoice))).all()

    changed = 0
    for invoice in invoices:
        data = dict(invoice.data) if isinstance(invoice.data, dict) else {}
        rows = data.get("rows")
        if not isinstance(rows, list):
            continue

        new_rows = []
        invoice_changed = False

        for row in rows:
            if not isinstance(row, dict):
                new_rows.append(row)
                continue

            if _key(row.get("n")) in keys:
                row = dict(row)
                row["n"] = new_name
                invoice_changed = True

            new_rows.append(row)

        if invoice_changed:
            data["rows"] = new_rows
            invoice.data = data
            invoice.updated_at = func.now()
            changed += 1

    await session.execute(
        update(InventoryDocumentLine)
        .where(InventoryDocumentLine.product_id == product_id)
        .values(product_name=new_name)
    )
    await session.execute(
        update(InventoryMovement)
        .where(InventoryMovement.product_id == product_id)
        .values(product_name=new_name)
    )

    return changed

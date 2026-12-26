from sqlalchemy import select

from src.core.numeric import plain_decimal_string, round_rial
from src.db.models.inventory import InventoryDocument, InventoryDocumentLine
from src.invoices.models import InvProduct


async def sync_latest_purchase_prices(session, product_ids):
    ids = {int(value) for value in product_ids if value is not None}
    if not ids:
        return

    rows = await session.execute(
        select(
            InventoryDocumentLine.product_id,
            InventoryDocumentLine.unit_cost,
        )
        .join(
            InventoryDocument,
            InventoryDocument.id == InventoryDocumentLine.document_id,
        )
        .where(
            InventoryDocument.document_type == "purchase",
            InventoryDocument.status == "posted",
            InventoryDocumentLine.product_id.in_(ids),
        )
        .order_by(
            InventoryDocument.created_at.desc(),
            InventoryDocument.id.desc(),
            InventoryDocumentLine.line_no.desc(),
        )
    )

    latest = {}
    for product_id, unit_cost in rows:
        latest.setdefault(int(product_id), unit_cost)

    products = await session.scalars(
        select(InvProduct)
        .where(InvProduct.id.in_(ids))
        .execution_options(populate_existing=True)
        .with_for_update()
    )

    for product in products:
        data = dict(product.data) if isinstance(product.data, dict) else {}
        manual = data.get("purchase_price_manual")

        if manual is None:
            manual = data.get("purchase_price") or "0"
            data["purchase_price_manual"] = plain_decimal_string(round_rial(manual))

        if product.id in latest:
            data["purchase_price"] = plain_decimal_string(round_rial(latest[product.id]))
        else:
            data["purchase_price"] = plain_decimal_string(round_rial(manual or "0"))

        product.data = data

    await session.flush()

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from fastapi import HTTPException
from sqlalchemy import select

from src.db.models.inventory import InventoryProductUnit, InventoryUnit


BASE_QUANTITY_SCALE = Decimal("0.000000001")
FACTOR_SCALE = Decimal("0.000000000001")


def _decimal(value, label):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(400, f"{label} معتبر نیست.")

    if not result.is_finite():
        raise HTTPException(400, f"{label} معتبر نیست.")

    return result


async def resolve_product_unit(
    session,
    product,
    quantity,
    unit_code=None,
    unit_name=None,
    unit_price=None,
):
    """
    Resolve a product unit.

    factor_to_base:
        one selected unit = factor_to_base base units.

    Use base_quantity for inventory movements.
    Use base_unit_cost for movement unit cost.
    """
    quantity = _decimal(quantity, "مقدار")
    if quantity <= 0:
        raise HTTPException(400, "مقدار باید مثبت باشد.")

    rows = (
        await session.execute(
            select(InventoryProductUnit, InventoryUnit)
            .join(
                InventoryUnit,
                InventoryUnit.code == InventoryProductUnit.unit_code,
            )
            .where(
                InventoryProductUnit.product_id == product.id,
                InventoryProductUnit.is_active.is_(True),
                InventoryUnit.is_active.is_(True),
            )
        )
    ).all()

    if not rows:
        raise HTTPException(
            409,
            f"برای کالای «{product.name}» واحد پایه و واحدهای مجاز تعریف نشده است.",
        )

    base_rows = [(mapping, unit) for mapping, unit in rows if mapping.is_base]
    if len(base_rows) != 1:
        raise HTTPException(
            409,
            f"برای کالای «{product.name}» باید دقیقاً یک واحد پایه تعریف شود.",
        )

    base_mapping, base_unit = base_rows[0]
    if Decimal(base_mapping.factor_to_base) != Decimal("1"):
        raise HTTPException(409, "ضریب واحد پایه کالا باید یک باشد.")

    requested_code = str(unit_code or "").strip()
    requested_name = str(unit_name or "").strip()

    selected = None

    if requested_code:
        selected = next(
            (
                (mapping, unit)
                for mapping, unit in rows
                if unit.code == requested_code
            ),
            None,
        )
    elif requested_name:
        matches = [
            (mapping, unit)
            for mapping, unit in rows
            if unit.name.strip().casefold() == requested_name.casefold()
        ]
        if len(matches) == 1:
            selected = matches[0]
    else:
        selected = (base_mapping, base_unit)

    if selected is None:
        label = requested_code or requested_name or "انتخاب‌شده"
        raise HTTPException(
            400,
            f"واحد «{label}» برای این کالا تعریف نشده یا فعال نیست.",
        )

    mapping, selected_unit = selected
    factor = Decimal(mapping.factor_to_base)

    if not factor.is_finite() or factor <= 0:
        raise HTTPException(409, "ضریب تبدیل واحد کالا معتبر نیست.")

    factor = factor.quantize(FACTOR_SCALE)
    base_quantity = (quantity * factor).quantize(
        BASE_QUANTITY_SCALE,
        rounding=ROUND_HALF_UP,
    )

    base_unit_cost = None
    if unit_price is not None:
        price = _decimal(unit_price, "قیمت واحد")
        if price < 0:
            raise HTTPException(400, "قیمت واحد نمی‌تواند منفی باشد.")

        base_unit_cost = (price / factor).quantize(
            Decimal("0.000000001"),
            rounding=ROUND_HALF_UP,
        )

    return {
        "unit_code": selected_unit.code,
        "unit": selected_unit.name,
        "base_unit_code": base_unit.code,
        "base_unit": base_unit.name,
        "unit_factor_to_base": factor,
        "base_quantity": base_quantity,
        "base_unit_cost": base_unit_cost,
    }

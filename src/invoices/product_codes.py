import re

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .models import InvProductCodeCounter, ProductCategory


def normalize_product_category(value):
    category = str(value or "").strip().upper()
    if not re.fullmatch(r"[A-Z]", category):
        raise ValueError("پیشوند دسته‌بندی باید یک حرف لاتین باشد.")
    return category


async def get_product_category(
    session,
    value,
    allow_inactive=False,
):
    prefix = normalize_product_category(value)
    category = await session.get(ProductCategory, prefix)

    if category is None:
        raise ValueError("دسته‌بندی انتخاب‌شده وجود ندارد.")

    if not allow_inactive and not category.is_active:
        raise ValueError("این دسته‌بندی غیرفعال است.")

    return category


async def list_product_categories(session, active_only=False):
    statement = select(ProductCategory)

    if active_only:
        statement = statement.where(
            ProductCategory.is_active.is_(True)
        )

    statement = statement.order_by(
        ProductCategory.is_tracked.desc(),
        ProductCategory.name,
    )

    return list((await session.scalars(statement)).all())


async def next_product_code(session, category):
    category_record = await get_product_category(
        session,
        category,
        allow_inactive=False,
    )
    prefix = category_record.code_prefix

    statement = (
        pg_insert(InvProductCodeCounter)
        .values(category=prefix, last_number=1)
        .on_conflict_do_update(
            index_elements=[InvProductCodeCounter.category],
            set_={
                "last_number": InvProductCodeCounter.last_number + 1
            },
        )
        .returning(InvProductCodeCounter.last_number)
    )

    number = await session.scalar(statement)
    return f"GV-{prefix}-{int(number):04d}"

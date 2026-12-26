"""Add permanent product and service codes."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0022_product_codes"
down_revision = "0021_daily_request_codes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inv_product_code_counters",
        sa.Column("category", sa.String(length=1), primary_key=True),
        sa.Column("last_number", sa.Integer(), nullable=False),
    )

    op.add_column(
        "inv_products",
        sa.Column("code", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "inv_products",
        sa.Column("category", sa.String(length=1), nullable=True),
    )

    products = sa.table(
        "inv_products",
        sa.column("id", sa.BigInteger()),
        sa.column("data", postgresql.JSONB()),
        sa.column("code", sa.String(length=20)),
        sa.column("category", sa.String(length=1)),
    )

    counters = {}
    connection = op.get_bind()

    rows = connection.execute(
        sa.select(products.c.id, products.c.data).order_by(products.c.id)
    ).mappings().all()

    for row in rows:
        data = row["data"] if isinstance(row["data"], dict) else {}
        tracked_value = data.get("track_inventory")
        tracked = (
            tracked_value is True
            or str(tracked_value or "").strip().lower()
            in {"1", "true", "yes", "on"}
        )

        # Existing non-inventory records are shown in the Services view.
        # Existing inventory records receive O until their category is reviewed.
        category = "O" if tracked else "V"
        counters[category] = counters.get(category, 0) + 1
        number = counters[category]
        code = f"GV-{category}-{number:04d}"

        connection.execute(
            products.update()
            .where(products.c.id == row["id"])
            .values(code=code, category=category)
        )

    if counters:
        counter_table = sa.table(
            "inv_product_code_counters",
            sa.column("category", sa.String(length=1)),
            sa.column("last_number", sa.Integer()),
        )
        connection.execute(
            sa.insert(counter_table),
            [
                {"category": category, "last_number": number}
                for category, number in counters.items()
            ],
        )

    op.alter_column(
        "inv_products",
        "code",
        existing_type=sa.String(length=20),
        nullable=False,
    )
    op.alter_column(
        "inv_products",
        "category",
        existing_type=sa.String(length=1),
        nullable=False,
    )

    op.create_unique_constraint(
        "uq_inv_products_code",
        "inv_products",
        ["code"],
    )
    op.create_index(
        "ix_inv_products_category",
        "inv_products",
        ["category"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_inv_products_category",
        table_name="inv_products",
    )
    op.drop_constraint(
        "uq_inv_products_code",
        "inv_products",
        type_="unique",
    )
    op.drop_column("inv_products", "category")
    op.drop_column("inv_products", "code")
    op.drop_table("inv_product_code_counters")

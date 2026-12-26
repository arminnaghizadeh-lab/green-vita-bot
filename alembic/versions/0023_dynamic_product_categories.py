"""Add database-backed product and service categories."""

from alembic import op
import sqlalchemy as sa


revision = "0023_dynamic_product_categories"
down_revision = "0022_product_codes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inv_product_categories",
        sa.Column("code_prefix", sa.String(length=1), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("is_tracked", sa.Boolean(), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "code_prefix ~ '^[A-Z]$'",
            name="ck_inv_product_categories_prefix",
        ),
        sa.PrimaryKeyConstraint("code_prefix"),
        sa.UniqueConstraint(
            "name",
            name="uq_inv_product_categories_name",
        ),
    )

    categories = sa.table(
        "inv_product_categories",
        sa.column("code_prefix", sa.String(length=1)),
        sa.column("name", sa.String(length=80)),
        sa.column("is_tracked", sa.Boolean()),
        sa.column("is_active", sa.Boolean()),
    )

    op.bulk_insert(
        categories,
        [
            {
                "code_prefix": "F",
                "name": "کودها",
                "is_tracked": True,
                "is_active": True,
            },
            {
                "code_prefix": "P",
                "name": "سموم",
                "is_tracked": True,
                "is_active": True,
            },
            {
                "code_prefix": "S",
                "name": "خاک",
                "is_tracked": True,
                "is_active": True,
            },
            {
                "code_prefix": "V",
                "name": "ویزیت‌ها",
                "is_tracked": False,
                "is_active": True,
            },
            {
                "code_prefix": "O",
                "name": "سایر",
                "is_tracked": True,
                "is_active": True,
            },
        ],
    )

    op.create_foreign_key(
        "fk_inv_products_category_inv_product_categories",
        "inv_products",
        "inv_product_categories",
        ["category"],
        ["code_prefix"],
        ondelete="RESTRICT",
    )

    op.create_foreign_key(
        "fk_inv_product_code_counters_category_inv_product_categories",
        "inv_product_code_counters",
        "inv_product_categories",
        ["category"],
        ["code_prefix"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_inv_product_code_counters_category_inv_product_categories",
        "inv_product_code_counters",
        type_="foreignkey",
    )

    op.drop_constraint(
        "fk_inv_products_category_inv_product_categories",
        "inv_products",
        type_="foreignkey",
    )

    op.drop_table("inv_product_categories")

"""Increase precision of inventory unit costs."""

from alembic import op
import sqlalchemy as sa


revision = "0026_unit_cost_precision"
down_revision = "0025_inventory_units"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "inventory_document_lines",
        "unit_cost",
        existing_type=sa.Numeric(18, 0),
        type_=sa.Numeric(27, 9),
        existing_nullable=False,
        existing_server_default=sa.text("0"),
    )

    op.alter_column(
        "inventory_movements",
        "unit_cost",
        existing_type=sa.Numeric(18, 0),
        type_=sa.Numeric(27, 9),
        existing_nullable=False,
        existing_server_default=sa.text("0"),
    )


def downgrade() -> None:
    # Never silently discard fractional unit-cost information.
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM inventory_document_lines
                WHERE unit_cost <> trunc(unit_cost)
            ) OR EXISTS (
                SELECT 1
                FROM inventory_movements
                WHERE unit_cost <> trunc(unit_cost)
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade: fractional inventory unit costs exist.';
            END IF;
        END
        $$;
    """))

    op.alter_column(
        "inventory_movements",
        "unit_cost",
        existing_type=sa.Numeric(27, 9),
        type_=sa.Numeric(18, 0),
        existing_nullable=False,
        existing_server_default=sa.text("0"),
    )

    op.alter_column(
        "inventory_document_lines",
        "unit_cost",
        existing_type=sa.Numeric(27, 9),
        type_=sa.Numeric(18, 0),
        existing_nullable=False,
        existing_server_default=sa.text("0"),
    )

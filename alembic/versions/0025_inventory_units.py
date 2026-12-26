"""Add central inventory units and per-product conversion factors."""

from alembic import op
import sqlalchemy as sa


revision = "0025_inventory_units"
down_revision = "0024_purchase_invoice_workflow"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inventory_units",
        sa.Column("code", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("dimension", sa.String(40), nullable=False),
        sa.Column("reference_factor", sa.Numeric(24, 12), nullable=True),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "is_system", sa.Boolean(), nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            nullable=False, server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True),
            nullable=False, server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "length(trim(name)) > 0",
            name="ck_inventory_units_name",
        ),
        sa.CheckConstraint(
            "length(trim(dimension)) > 0",
            name="ck_inventory_units_dimension",
        ),
        sa.CheckConstraint(
            "reference_factor IS NULL OR reference_factor > 0",
            name="ck_inventory_units_reference_factor",
        ),
    )
    op.create_index(
        "ix_inventory_units_dimension_active",
        "inventory_units",
        ["dimension", "is_active"],
    )

    op.create_table(
        "inventory_product_units",
        sa.Column(
            "id", sa.BigInteger(), primary_key=True, autoincrement=True
        ),
        sa.Column(
            "product_id", sa.BigInteger(),
            sa.ForeignKey("inv_products.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "unit_code", sa.String(40),
            sa.ForeignKey("inventory_units.code", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "factor_to_base", sa.Numeric(24, 12),
            nullable=False, server_default="1",
        ),
        sa.Column(
            "is_base", sa.Boolean(), nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            nullable=False, server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True),
            nullable=False, server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "product_id", "unit_code",
            name="uq_inventory_product_units_product_unit",
        ),
        sa.CheckConstraint(
            "factor_to_base > 0",
            name="ck_inventory_product_units_factor",
        ),
    )
    op.create_index(
        "ix_inventory_product_units_product",
        "inventory_product_units",
        ["product_id"],
    )
    op.create_index(
        "uq_inventory_product_units_base",
        "inventory_product_units",
        ["product_id"],
        unique=True,
        postgresql_where=sa.text("is_base IS TRUE"),
    )

    # Standard units. Reference factors use gram, milliliter,
    # piece, hour, and session as their respective reference units.
    op.execute(sa.text("""
        INSERT INTO inventory_units
            (code, name, dimension, reference_factor, is_active, is_system)
        VALUES
            ('kg', 'کیلوگرم', 'mass', 1000, true, true),
            ('g', 'گرم', 'mass', 1, true, true),
            ('mg', 'میلی‌گرم', 'mass', 0.001, true, true),
            ('liter', 'لیتر', 'volume', 1000, true, true),
            ('ml', 'میلی‌لیتر', 'volume', 1, true, true),
            ('cc', 'سی‌سی', 'volume', 1, true, true),
            ('km', 'کیلومتر', 'length', 1000, true, true),
            ('m', 'متر', 'length', 1, true, true),
            ('cm', 'سانتی‌متر', 'length', 0.01, true, true),
            ('mm', 'میلی‌متر', 'length', 0.001, true, true),
            ('km2', 'کیلومتر مربع', 'area', 1000000, true, true),
            ('m2', 'متر مربع', 'area', 1, true, true),
            ('cm2', 'سانتی‌متر مربع', 'area', 0.0001, true, true),
            ('hectare', 'هکتار', 'area', 10000, true, true),
            ('piece', 'عدد', 'count', 1, true, true),
            ('package', 'بسته', 'count', NULL, true, true),
            ('pack', 'پک', 'count', NULL, true, true),
            ('carton', 'کارتن', 'count', NULL, true, true),
            ('box', 'جعبه', 'count', NULL, true, true),
            ('hour', 'ساعت', 'time', 1, true, true),
            ('session', 'دوره', 'session', 1, true, true),
            ('unspecified', '-', 'legacy_custom', NULL, true, true)
        ON CONFLICT (code) DO NOTHING
    """))

    # Preserve any other legacy unit labels without assuming their dimension.
    op.execute(sa.text("""
        INSERT INTO inventory_units
            (code, name, dimension, reference_factor, is_active, is_system)
        SELECT
            'legacy_' || substr(md5(unit_name), 1, 20),
            unit_name,
            'legacy_custom',
            NULL,
            true,
            true
        FROM (
            SELECT COALESCE(NULLIF(BTRIM(data->>'unit'), ''), '-') AS unit_name
            FROM inv_products
            UNION
            SELECT COALESCE(NULLIF(BTRIM(unit), ''), '-') AS unit_name
            FROM inventory_document_lines
        ) AS old_units
        WHERE unit_name NOT IN (
            'کیلوگرم', 'گرم', 'میلی‌گرم',
            'لیتر', 'میلی‌لیتر', 'سی‌سی',
            'عدد', 'بسته', 'پک', 'کارتن', 'جعبه',
            'کیلومتر', 'متر', 'سانتی‌متر', 'میلی‌متر',
            'کیلومتر مربع', 'متر مربع', 'سانتی‌متر مربع', 'هکتار',
            'ساعت', 'دوره', 'میل', '-'
        )
        ON CONFLICT (code) DO NOTHING
    """))

    # Historical document units are authoritative for existing inventory.
    # Abort if a product has multiple historical units.
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT p.id
                FROM inv_products AS p
                JOIN inventory_document_lines AS l
                  ON l.product_id = p.id
                WHERE NULLIF(BTRIM(l.unit), '') IS NOT NULL
                GROUP BY p.id
                HAVING COUNT(
                    DISTINCT NULLIF(BTRIM(l.unit), '')
                ) > 1
            ) THEN
                RAISE EXCEPTION
                    'Cannot infer base unit: product has multiple historical units.';
            END IF;
        END
        $$;
    """))

    # Historical unit takes priority; products without history keep their
    # currently configured unit. No stock quantity is converted.
    op.execute(sa.text("""
        INSERT INTO inventory_product_units
            (product_id, unit_code, factor_to_base, is_base, is_active)
        SELECT
            p.id,
            CASE COALESCE(
                hist.unit_name,
                NULLIF(BTRIM(p.data->>'unit'), ''),
                '-'
            )
                WHEN 'کیلوگرم' THEN 'kg'
                WHEN 'گرم' THEN 'g'
                WHEN 'میلی‌گرم' THEN 'mg'
                WHEN 'لیتر' THEN 'liter'
                WHEN 'میلی‌لیتر' THEN 'ml'
                WHEN 'سی‌سی' THEN 'cc'
                WHEN 'میل' THEN 'ml'
                WHEN 'عدد' THEN 'piece'
                WHEN 'بسته' THEN 'package'
                WHEN 'پک' THEN 'pack'
                WHEN 'کارتن' THEN 'carton'
                WHEN 'جعبه' THEN 'box'
                WHEN 'کیلومتر' THEN 'km'
                WHEN 'متر' THEN 'm'
                WHEN 'سانتی‌متر' THEN 'cm'
                WHEN 'میلی‌متر' THEN 'mm'
                WHEN 'کیلومتر مربع' THEN 'km2'
                WHEN 'متر مربع' THEN 'm2'
                WHEN 'سانتی‌متر مربع' THEN 'cm2'
                WHEN 'هکتار' THEN 'hectare'
                WHEN 'ساعت' THEN 'hour'
                WHEN 'دوره' THEN 'session'
                WHEN '-' THEN 'unspecified'
                ELSE 'legacy_' || substr(
                    md5(COALESCE(
                        hist.unit_name,
                        NULLIF(BTRIM(p.data->>'unit'), ''),
                        '-'
                    )),
                    1, 20
                )
            END,
            1,
            true,
            true
        FROM inv_products AS p
        LEFT JOIN (
            SELECT
                product_id,
                MAX(NULLIF(BTRIM(unit), '')) AS unit_name
            FROM inventory_document_lines
            WHERE NULLIF(BTRIM(unit), '') IS NOT NULL
            GROUP BY product_id
        ) AS hist ON hist.product_id = p.id
        ON CONFLICT (product_id, unit_code) DO NOTHING
    """))

    # Align the legacy product display unit with the inferred historical
    # base unit. Preserve the previous value for later review.
    op.execute(sa.text("""
        UPDATE inv_products AS p
        SET data = jsonb_set(
            jsonb_set(
                COALESCE(p.data, '{}'::jsonb),
                '{unit_before_0025}',
                COALESCE(p.data->'unit', 'null'::jsonb),
                true
            ),
            '{unit}',
            to_jsonb(u.name),
            true
        )
        FROM inventory_product_units AS pu
        JOIN inventory_units AS u
          ON u.code = pu.unit_code
        WHERE pu.product_id = p.id
          AND pu.is_base IS TRUE
          AND COALESCE(NULLIF(BTRIM(p.data->>'unit'), ''), '-') <> u.name
    """))

    # Preserve the unit entered on old document lines.
    # For old records the original quantity remains the base quantity.
    op.add_column(
        "inventory_document_lines",
        sa.Column("unit_code", sa.String(40), nullable=True),
    )
    op.add_column(
        "inventory_document_lines",
        sa.Column("base_unit_code", sa.String(40), nullable=True),
    )
    op.add_column(
        "inventory_document_lines",
        sa.Column("base_unit", sa.String(80), nullable=True),
    )
    op.add_column(
        "inventory_document_lines",
        sa.Column(
            "unit_factor_to_base",
            sa.Numeric(24, 12),
            nullable=False,
            server_default="1",
        ),
    )
    op.add_column(
        "inventory_document_lines",
        sa.Column("base_quantity", sa.Numeric(24, 9), nullable=True),
    )

    op.create_foreign_key(
        "fk_inventory_document_lines_unit_code",
        "inventory_document_lines",
        "inventory_units",
        ["unit_code"],
        ["code"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_inventory_document_lines_base_unit_code",
        "inventory_document_lines",
        "inventory_units",
        ["base_unit_code"],
        ["code"],
        ondelete="RESTRICT",
    )

    op.execute(sa.text("""
        UPDATE inventory_document_lines AS l
        SET
            base_quantity = l.quantity,
            base_unit = (SELECT u.name FROM inventory_units AS u WHERE u.code = mapped.unit_code),
            unit_factor_to_base = 1,
            unit_code = mapped.unit_code,
            base_unit_code = mapped.unit_code
        FROM inv_products AS p
        LEFT JOIN (
            SELECT
                product_id,
                MAX(NULLIF(BTRIM(unit), '')) AS unit_name
            FROM inventory_document_lines
            WHERE NULLIF(BTRIM(unit), '') IS NOT NULL
            GROUP BY product_id
        ) AS hist ON hist.product_id = p.id
        CROSS JOIN LATERAL (
            SELECT COALESCE(
                hist.unit_name,
                NULLIF(BTRIM(p.data->>'unit'), ''),
                '-'
            ) AS unit_name
        ) AS effective
        CROSS JOIN LATERAL (
            SELECT CASE effective.unit_name
                WHEN 'کیلوگرم' THEN 'kg'
                WHEN 'گرم' THEN 'g'
                WHEN 'میلی‌گرم' THEN 'mg'
                WHEN 'لیتر' THEN 'liter'
                WHEN 'میلی‌لیتر' THEN 'ml'
                WHEN 'سی‌سی' THEN 'cc'
                WHEN 'میل' THEN 'ml'
                WHEN 'عدد' THEN 'piece'
                WHEN 'بسته' THEN 'package'
                WHEN 'پک' THEN 'pack'
                WHEN 'کارتن' THEN 'carton'
                WHEN 'جعبه' THEN 'box'
                WHEN 'کیلومتر' THEN 'km'
                WHEN 'متر' THEN 'm'
                WHEN 'سانتی‌متر' THEN 'cm'
                WHEN 'میلی‌متر' THEN 'mm'
                WHEN 'کیلومتر مربع' THEN 'km2'
                WHEN 'متر مربع' THEN 'm2'
                WHEN 'سانتی‌متر مربع' THEN 'cm2'
                WHEN 'هکتار' THEN 'hectare'
                WHEN 'ساعت' THEN 'hour'
                WHEN 'دوره' THEN 'session'
                WHEN '-' THEN 'unspecified'
                ELSE 'legacy_' || substr(
                    md5(effective.unit_name), 1, 20
                )
            END AS unit_code
        ) AS mapped
        WHERE p.id = l.product_id
    """))

    op.alter_column(
        "inventory_document_lines",
        "base_quantity",
        existing_type=sa.Numeric(24, 9),
        nullable=False,
    )

    # Support small converted quantities such as milligrams represented
    # in a kilogram-based or gram-based inventory.
    op.alter_column(
        "inventory_document_lines",
        "quantity",
        existing_type=sa.Numeric(18, 3),
        type_=sa.Numeric(24, 9),
        existing_nullable=False,
    )
    op.alter_column(
        "inventory_movements",
        "quantity_delta",
        existing_type=sa.Numeric(18, 3),
        type_=sa.Numeric(24, 9),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM inventory_product_units
                GROUP BY product_id
                HAVING COUNT(*) > 1
            ) OR EXISTS (
                SELECT 1
                FROM inventory_document_lines
                WHERE unit_factor_to_base <> 1
                   OR base_quantity <> quantity
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade: product conversions or unit snapshots exist.';
            END IF;

            IF EXISTS (
                SELECT 1 FROM inventory_movements
                WHERE quantity_delta <> round(quantity_delta, 3)
            ) OR EXISTS (
                SELECT 1 FROM inventory_document_lines
                WHERE quantity <> round(quantity, 3)
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade: quantities require more than 3 decimals.';
            END IF;
        END
        $$;
    """))

    # Restore original product unit JSON values when rolling back.
    op.execute(sa.text("""
        UPDATE inv_products
        SET data = CASE
            WHEN data->'unit_before_0025' = 'null'::jsonb THEN
                COALESCE(data, '{}'::jsonb) - 'unit' - 'unit_before_0025'
            ELSE
                jsonb_set(
                    COALESCE(data, '{}'::jsonb),
                    '{unit}',
                    data->'unit_before_0025',
                    true
                ) - 'unit_before_0025'
        END
        WHERE data ? 'unit_before_0025';
    """))

    op.drop_constraint(
        "fk_inventory_document_lines_base_unit_code",
        "inventory_document_lines",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_inventory_document_lines_unit_code",
        "inventory_document_lines",
        type_="foreignkey",
    )

    op.drop_column("inventory_document_lines", "base_quantity")
    op.drop_column("inventory_document_lines", "unit_factor_to_base")
    op.drop_column("inventory_document_lines", "base_unit")
    op.drop_column("inventory_document_lines", "base_unit_code")
    op.drop_column("inventory_document_lines", "unit_code")

    op.alter_column(
        "inventory_movements",
        "quantity_delta",
        existing_type=sa.Numeric(24, 9),
        type_=sa.Numeric(18, 3),
        existing_nullable=False,
    )
    op.alter_column(
        "inventory_document_lines",
        "quantity",
        existing_type=sa.Numeric(24, 9),
        type_=sa.Numeric(18, 3),
        existing_nullable=False,
    )

    op.drop_index(
        "uq_inventory_product_units_base",
        table_name="inventory_product_units",
    )
    op.drop_index(
        "ix_inventory_product_units_product",
        table_name="inventory_product_units",
    )
    op.drop_table("inventory_product_units")

    op.drop_index(
        "ix_inventory_units_dimension_active",
        table_name="inventory_units",
    )
    op.drop_table("inventory_units")

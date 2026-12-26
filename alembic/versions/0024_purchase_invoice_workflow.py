"""Prepare purchase invoices for the shared invoice workflow."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0024_purchase_invoice_workflow"
down_revision = "0023_dynamic_product_categories"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Draft is allowed only for purchase documents.
    op.drop_constraint(
        "ck_inventory_document_status",
        "inventory_documents",
        type_="check",
    )
    op.create_check_constraint(
        "ck_inventory_document_status",
        "inventory_documents",
        """
        status IN ('posted', 'void')
        OR (document_type = 'purchase' AND status = 'draft')
        """,
    )

    # Complete invoice snapshot for the shared sales/purchase UI.
    op.add_column(
        "inventory_documents",
        sa.Column(
            "invoice_data",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "inventory_documents",
        sa.Column("supplier_id", sa.BigInteger(), nullable=True),
    )

    # Warehouse and description must exist even before stock is posted.
    op.add_column(
        "inventory_document_lines",
        sa.Column(
            "warehouse",
            sa.String(20),
            nullable=False,
            server_default="main",
        ),
    )
    op.add_column(
        "inventory_document_lines",
        sa.Column(
            "description",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
    )
    op.create_foreign_key(
        "fk_inventory_document_lines_warehouse",
        "inventory_document_lines",
        "inventory_warehouses",
        ["warehouse"],
        ["code"],
        ondelete="RESTRICT",
    )

    # Preserve the warehouse of existing purchase lines.
    op.execute(
        """
        UPDATE inventory_document_lines AS l
        SET warehouse = m.warehouse
        FROM inventory_movements AS m
        JOIN inventory_documents AS d
          ON d.id = m.source_id
        WHERE d.document_type = 'purchase'
          AND m.source_type = 'purchase'
          AND m.source_id = l.document_id
          AND m.source_line = l.line_no
        """
    )

    # Suppliers are separate from sales customers.
    op.create_table(
        "inventory_suppliers",
        sa.Column(
            "id",
            sa.BigInteger(),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("phone", sa.String(40), nullable=False, server_default=""),
        sa.Column("address", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_inventory_suppliers_name",
        "inventory_suppliers",
        ["name"],
    )
    op.create_foreign_key(
        "fk_inventory_documents_supplier_id",
        "inventory_documents",
        "inventory_suppliers",
        ["supplier_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # Create one supplier record per normalized existing supplier name.
    op.execute("""
        INSERT INTO inventory_suppliers (name)
        SELECT MIN(BTRIM(party_name))
        FROM inventory_documents
        WHERE document_type = 'purchase'
          AND NULLIF(BTRIM(party_name), '') IS NOT NULL
        GROUP BY LOWER(BTRIM(party_name))
    """)

    op.execute("""
        UPDATE inventory_documents AS d
        SET supplier_id = s.id
        FROM inventory_suppliers AS s
        WHERE d.document_type = 'purchase'
          AND LOWER(BTRIM(d.party_name)) = LOWER(BTRIM(s.name))
    """)

    op.create_check_constraint(
        "ck_inventory_document_supplier",
        "inventory_documents",
        "document_type <> 'purchase' OR supplier_id IS NOT NULL",
    )

    # Existing P-20100 ... P-20104 are preserved.
    # The next generated number will be P-20105.
    op.execute(
        """
        CREATE SEQUENCE inventory_purchase_number_seq
        START WITH 20100 INCREMENT BY 1 CACHE 1
        """
    )
    op.execute(
        """
        SELECT setval(
            'inventory_purchase_number_seq',
            COALESCE(
                (
                    SELECT MAX(
                        substring(document_no FROM '^P-([0-9]+)$')::bigint
                    )
                    FROM inventory_documents
                    WHERE document_type = 'purchase'
                      AND document_no ~ '^P-[0-9]+$'
                ),
                20100
            ),
            EXISTS (
                SELECT 1
                FROM inventory_documents
                WHERE document_type = 'purchase'
                  AND document_no ~ '^P-[0-9]+$'
            )
        )
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM inventory_documents
                WHERE document_type = 'purchase'
                  AND status = 'draft'
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while purchase drafts exist.';
            END IF;
        END
        $$;
        """
    )

    op.drop_constraint(
        "ck_inventory_document_supplier",
        "inventory_documents",
        type_="check",
    )
    op.drop_constraint(
        "fk_inventory_documents_supplier_id",
        "inventory_documents",
        type_="foreignkey",
    )
    op.drop_column("inventory_documents", "supplier_id")

    op.drop_index(
        "ix_inventory_suppliers_name",
        table_name="inventory_suppliers",
    )
    op.drop_table("inventory_suppliers")

    op.execute("DROP SEQUENCE inventory_purchase_number_seq")

    op.drop_constraint(
        "fk_inventory_document_lines_warehouse",
        "inventory_document_lines",
        type_="foreignkey",
    )
    op.drop_column("inventory_document_lines", "description")
    op.drop_column("inventory_document_lines", "warehouse")
    op.drop_column("inventory_documents", "invoice_data")

    op.drop_constraint(
        "ck_inventory_document_status",
        "inventory_documents",
        type_="check",
    )
    op.create_check_constraint(
        "ck_inventory_document_status",
        "inventory_documents",
        "status IN ('posted','void')",
    )

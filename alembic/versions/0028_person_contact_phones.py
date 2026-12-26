"""Add multiple labeled contact phones to party records."""

from alembic import op
import sqlalchemy as sa

revision = "0028_person_contact_phones"
down_revision = "0027_other_parties"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "person_contact_phones",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("customer_id", sa.BigInteger(), nullable=True),
        sa.Column("supplier_id", sa.BigInteger(), nullable=True),
        sa.Column("other_party_id", sa.BigInteger(), nullable=True),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("phone", sa.String(40), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "num_nonnulls(customer_id, supplier_id, other_party_id) = 1",
            name="ck_person_contact_phone_one_owner",
        ),
        sa.CheckConstraint("length(btrim(label)) > 0", name="ck_person_contact_phone_label"),
        sa.CheckConstraint("length(btrim(phone)) > 0", name="ck_person_contact_phone_value"),
        sa.ForeignKeyConstraint(["customer_id"], ["inv_customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["supplier_id"], ["inventory_suppliers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["other_party_id"], ["other_parties.id"], ondelete="CASCADE"),
    )

    for name, column in (
        ("ix_person_contact_phones_customer", "customer_id"),
        ("ix_person_contact_phones_supplier", "supplier_id"),
        ("ix_person_contact_phones_other_party", "other_party_id"),
    ):
        op.create_index(name, "person_contact_phones", [column])

    for name, column in (
        ("uq_person_contact_customer_primary", "customer_id"),
        ("uq_person_contact_supplier_primary", "supplier_id"),
        ("uq_person_contact_other_primary", "other_party_id"),
    ):
        op.create_index(
            name,
            "person_contact_phones",
            [column],
            unique=True,
            postgresql_where=sa.text(f"{column} IS NOT NULL AND is_primary"),
        )

    # Preserve existing phone values as the initial primary numbers.
    op.execute("""
        INSERT INTO person_contact_phones
            (customer_id, label, phone, is_primary)
        SELECT id, 'اصلی', data ->> 'phone', TRUE
        FROM inv_customers
        WHERE NULLIF(BTRIM(COALESCE(data ->> 'phone', '')), '') IS NOT NULL
    """)

    op.execute("""
        INSERT INTO person_contact_phones
            (supplier_id, label, phone, is_primary)
        SELECT id, 'اصلی', phone, TRUE
        FROM inventory_suppliers
        WHERE NULLIF(BTRIM(COALESCE(phone, '')), '') IS NOT NULL
    """)

    op.execute("""
        INSERT INTO person_contact_phones
            (other_party_id, label, phone, is_primary)
        SELECT id, 'اصلی', phone, TRUE
        FROM other_parties
        WHERE NULLIF(BTRIM(COALESCE(phone, '')), '') IS NOT NULL
    """)


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM person_contact_phones) THEN
                RAISE EXCEPTION
                    'Cannot downgrade: contact phone records exist.';
            END IF;
        END
        $$;
    """)
    op.drop_table("person_contact_phones")

"""Create independent records for other counterparties."""

from alembic import op
import sqlalchemy as sa


revision = "0027_other_parties"
down_revision = "0026_unit_cost_precision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "other_parties",
        sa.Column(
            "id",
            sa.BigInteger(),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "phone",
            sa.String(length=40),
            server_default="",
            nullable=False,
        ),
        sa.Column(
            "address",
            sa.Text(),
            server_default="",
            nullable=False,
        ),
        sa.Column(
            "description",
            sa.Text(),
            server_default="",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_index(
        "ix_other_parties_name",
        "other_parties",
        ["name"],
        unique=False,
    )


def downgrade() -> None:
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM other_parties) THEN
                RAISE EXCEPTION
                    'Cannot downgrade: other-party records exist.';
            END IF;
        END
        $$;
    """))

    op.drop_index("ix_other_parties_name", table_name="other_parties")
    op.drop_table("other_parties")

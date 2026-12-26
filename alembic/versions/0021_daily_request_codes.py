"""Add shared daily request codes."""

from alembic import op
import sqlalchemy as sa

revision = "0021_daily_request_codes"
down_revision = "0020_booking_customer_address"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "daily_request_codes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("request_date", sa.Date(), nullable=False),
        sa.Column("suffix", sa.String(length=4), nullable=False),
        sa.Column("source", sa.String(length=1), nullable=False),
        sa.Column("code", sa.String(length=20), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source IN ('S', 'B', 'T', 'A')",
            name="ck_daily_request_codes_source",
        ),
        sa.UniqueConstraint(
            "request_date",
            "suffix",
            name="uq_daily_request_codes_date_suffix",
        ),
        sa.UniqueConstraint(
            "code",
            name="uq_daily_request_codes_code",
        ),
    )
    op.create_index(
        "ix_daily_request_codes_request_date",
        "daily_request_codes",
        ["request_date"],
    )

    op.add_column(
        "diagnoses",
        sa.Column("request_code", sa.String(length=20), nullable=True),
    )
    op.create_index(
        "ix_diagnoses_request_code",
        "diagnoses",
        ["request_code"],
        unique=True,
    )

    op.add_column(
        "plant_identifications",
        sa.Column("request_code", sa.String(length=20), nullable=True),
    )
    op.create_index(
        "ix_plant_identifications_request_code",
        "plant_identifications",
        ["request_code"],
        unique=True,
    )

    op.add_column(
        "visit_appointments",
        sa.Column("request_code", sa.String(length=20), nullable=True),
    )
    op.create_index(
        "ix_visit_appointments_request_code",
        "visit_appointments",
        ["request_code"],
        unique=False,
    )

    op.add_column(
        "web_diagnosis_usages",
        sa.Column("request_code", sa.String(length=20), nullable=True),
    )
    op.create_index(
        "ix_web_diagnosis_usages_request_code",
        "web_diagnosis_usages",
        ["request_code"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_web_diagnosis_usages_request_code",
        table_name="web_diagnosis_usages",
    )
    op.drop_column("web_diagnosis_usages", "request_code")
    op.drop_index(
        "ix_visit_appointments_request_code",
        table_name="visit_appointments",
    )
    op.drop_column("visit_appointments", "request_code")
    op.drop_index(
        "ix_plant_identifications_request_code",
        table_name="plant_identifications",
    )
    op.drop_column("plant_identifications", "request_code")

    op.drop_index(
        "ix_diagnoses_request_code",
        table_name="diagnoses",
    )
    op.drop_column("diagnoses", "request_code")

    op.drop_index(
        "ix_daily_request_codes_request_date",
        table_name="daily_request_codes",
    )
    op.drop_table("daily_request_codes")

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Index,
    Numeric,
        String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base


class InventoryWarehouse(Base):
    __tablename__ = "inventory_warehouses"

    code: Mapped[str] = mapped_column(
        String(20), primary_key=True
    )
    name: Mapped[str] = mapped_column(
        String(100), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class InventorySupplier(Base):
    __tablename__ = "inventory_suppliers"
    __table_args__ = (Index("ix_inventory_suppliers_name", "name"),)

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    phone: Mapped[str] = mapped_column(
        String(40), nullable=False, default="", server_default=""
    )
    address: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=func.now(), nullable=False
    )


class InventoryDocument(Base):
    __tablename__ = "inventory_documents"
    __table_args__ = (
        UniqueConstraint("document_no", name="uq_inventory_documents_no"),
        CheckConstraint(
            "document_type IN ('purchase','sales_return','adjustment')",
            name="ck_inventory_document_type",
        ),
        CheckConstraint(
            "status IN ('posted','void') OR "
            "(document_type = 'purchase' AND status = 'draft')",
            name="ck_inventory_document_status",
        ),
        CheckConstraint(
            "document_type <> 'purchase' OR supplier_id IS NOT NULL",
            name="ck_inventory_document_supplier",
        ),
        Index("ix_inventory_documents_type_date", "document_type", "document_date"),
        Index("ix_inventory_documents_reference_invoice", "reference_invoice_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    document_no: Mapped[str] = mapped_column(String(40), nullable=False)
    document_type: Mapped[str] = mapped_column(String(24), nullable=False)
    document_date: Mapped[date] = mapped_column(Date, nullable=False)

    party_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    supplier_id: Mapped[int | None] = mapped_column(
        ForeignKey("inventory_suppliers.id", ondelete="RESTRICT"),
        nullable=True,
    )

    reference_invoice_id: Mapped[int | None] = mapped_column(
        ForeignKey("inv_invoices.id", ondelete="RESTRICT"),
        nullable=True,
    )
    reference_invoice_no: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )

    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 0), nullable=False,
        default=Decimal("0"), server_default="0"
    )
    invoice_data: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict,
        server_default=text("'{}'::jsonb"),
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False,
        default="posted", server_default="posted"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class InventoryDocumentLine(Base):
    __tablename__ = "inventory_document_lines"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "line_no",
            name="uq_inventory_document_line_no",
        ),
        CheckConstraint(
            "quantity > 0",
            name="ck_inventory_document_line_quantity",
        ),
        Index("ix_inventory_document_lines_document", "document_id"),
        Index("ix_inventory_document_lines_product", "product_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    document_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_documents.id", ondelete="RESTRICT"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    reference_line_no: Mapped[int | None] = mapped_column(Integer, nullable=True)

    product_id: Mapped[int] = mapped_column(
        ForeignKey("inv_products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    unit: Mapped[str] = mapped_column(
        String(40), nullable=False, default="", server_default=""
    )

    # Immutable document-time unit conversion snapshot.
    unit_code: Mapped[str | None] = mapped_column(
        ForeignKey("inventory_units.code", ondelete="RESTRICT"),
        nullable=True,
    )
    base_unit_code: Mapped[str | None] = mapped_column(
        ForeignKey("inventory_units.code", ondelete="RESTRICT"),
        nullable=True,
    )
    base_unit: Mapped[str | None] = mapped_column(String(80), nullable=True)
    unit_factor_to_base: Mapped[Decimal] = mapped_column(
        Numeric(24, 12), nullable=False, default=Decimal("1"),
        server_default="1"
    )
    base_quantity: Mapped[Decimal] = mapped_column(
        Numeric(24, 9), nullable=False, default=Decimal("0"),
        server_default="0"
    )
    warehouse: Mapped[str] = mapped_column(
        String(20),
        ForeignKey("inventory_warehouses.code", ondelete="RESTRICT"),
        nullable=False, default="main", server_default="main",
    )
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )

    quantity: Mapped[Decimal] = mapped_column(
        Numeric(24, 9), nullable=False
    )
    unit_price: Mapped[Decimal] = mapped_column(
        Numeric(18, 3), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(27, 9), nullable=False, default=Decimal("0"), server_default="0"
    )
    line_total: Mapped[Decimal] = mapped_column(
        Numeric(18, 0), nullable=False,
        default=Decimal("0"), server_default="0"
    )

    condition: Mapped[str | None] = mapped_column(
        String(20), nullable=True
    )


class InventoryMovement(Base):
    __tablename__ = "inventory_movements"
    __table_args__ = (
        UniqueConstraint(
            "source_type",
            "source_id",
            "source_line",
            "warehouse",
            name="uq_inventory_movement_source_line",
        ),
        CheckConstraint(
            "quantity_delta <> 0",
            name="ck_inventory_movement_nonzero",
        ),
        Index("ix_inventory_movements_product_date", "product_id", "movement_date"),
        Index("ix_inventory_movements_source", "source_type", "source_id"),
        Index("ix_inventory_movements_product_warehouse", "product_id", "warehouse"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )

    product_id: Mapped[int] = mapped_column(
        ForeignKey("inv_products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)

    movement_date: Mapped[date] = mapped_column(Date, nullable=False)
    warehouse: Mapped[str] = mapped_column(
        String(20),
        ForeignKey("inventory_warehouses.code", ondelete="RESTRICT"),
        nullable=False,
        default="main",
        server_default="main",
    )

    quantity_delta: Mapped[Decimal] = mapped_column(
        Numeric(24, 9), nullable=False
    )
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(27, 9), nullable=False,
        default=Decimal("0"), server_default="0"
    )

    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    source_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_line: Mapped[int] = mapped_column(Integer, nullable=False)

    description: Mapped[str | None] = mapped_column(String(500), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class InventoryUnit(Base):
    __tablename__ = "inventory_units"
    __table_args__ = (
        CheckConstraint(
            "length(trim(name)) > 0",
            name="ck_inventory_units_name",
        ),
        CheckConstraint(
            "length(trim(dimension)) > 0",
            name="ck_inventory_units_dimension",
        ),
        CheckConstraint(
            "reference_factor IS NULL OR reference_factor > 0",
            name="ck_inventory_units_reference_factor",
        ),
        Index(
            "ix_inventory_units_dimension_active",
            "dimension",
            "is_active",
        ),
    )

    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    dimension: Mapped[str] = mapped_column(String(40), nullable=False)
    reference_factor: Mapped[Decimal | None] = mapped_column(
        Numeric(24, 12), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=func.now(), nullable=False
    )


class InventoryProductUnit(Base):
    __tablename__ = "inventory_product_units"
    __table_args__ = (
        UniqueConstraint(
            "product_id",
            "unit_code",
            name="uq_inventory_product_units_product_unit",
        ),
        CheckConstraint(
            "factor_to_base > 0",
            name="ck_inventory_product_units_factor",
        ),
        Index(
            "ix_inventory_product_units_product",
            "product_id",
        ),
        Index(
            "uq_inventory_product_units_base",
            "product_id",
            unique=True,
            postgresql_where=text("is_base IS TRUE"),
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    product_id: Mapped[int] = mapped_column(
        ForeignKey("inv_products.id", ondelete="RESTRICT"),
        nullable=False,
    )
    unit_code: Mapped[str] = mapped_column(
        ForeignKey("inventory_units.code", ondelete="RESTRICT"),
        nullable=False,
    )
    factor_to_base: Mapped[Decimal] = mapped_column(
        Numeric(24, 12), nullable=False,
        default=Decimal("1"), server_default="1",
    )
    is_base: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=func.now(), nullable=False
    )

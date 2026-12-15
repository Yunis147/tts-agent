"""Synthetic retail tables used by the setup command and MySQL tests."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
)

metadata = MetaData()
table_options = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}

customers = Table(
    "customers",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(120), nullable=False),
    Column("city", String(80)),
    Column("status", String(16), nullable=False),
    CheckConstraint("status IN ('active', 'inactive')", name="ck_customers_status"),
    **table_options,
)

products = Table(
    "products",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(120), nullable=False),
    Column("category", String(80), nullable=False),
    Column("price", Numeric(12, 2), nullable=False),
    CheckConstraint("price >= 0", name="ck_products_price"),
    **table_options,
)

orders = Table(
    "orders",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("customer_id", ForeignKey("customers.id"), nullable=False),
    Column("order_date", Date, nullable=False),
    Column("total_amount", Numeric(12, 2), nullable=False),
    CheckConstraint("total_amount >= 0", name="ck_orders_total"),
    **table_options,
)

order_items = Table(
    "order_items",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("order_id", ForeignKey("orders.id"), nullable=False),
    Column("product_id", ForeignKey("products.id"), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price", Numeric(12, 2), nullable=False),
    CheckConstraint("quantity > 0", name="ck_order_items_quantity"),
    CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price"),
    **table_options,
)

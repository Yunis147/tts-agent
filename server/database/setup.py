"""Create and seed the dedicated synthetic development schema."""

from datetime import date
from decimal import Decimal

from pydantic import ValidationError
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from server.config.settings import SetupSettings
from server.database.connection import mysql_engine
from server.database.schema import customers, metadata, order_items, orders, products


def setup_engine(settings: SetupSettings) -> Engine:
    return mysql_engine(
        host=settings.host,
        port=settings.port,
        database=settings.database,
        user=settings.user,
        password=settings.password.get_secret_value(),
        connect_timeout=settings.connect_timeout,
        read_timeout=settings.read_timeout,
        write_timeout=settings.write_timeout,
    )


def seed_retail(engine: Engine) -> None:
    customer_rows = [
        {"id": 1, "name": "Asha", "city": "Hyderabad", "status": "active"},
        {"id": 2, "name": "Dev", "city": "Pune", "status": "active"},
        {"id": 3, "name": "Asha", "city": None, "status": "active"},
        {"id": 4, "name": "Mira", "city": "Hyderabad", "status": "inactive"},
        {"id": 5, "name": "Kabir", "city": "Pune", "status": "active"},
    ]
    product_rows = [
        {"id": 1, "name": "Desk Lamp", "category": "Electronics", "price": Decimal("3000.00")},
        {"id": 2, "name": "Keyboard", "category": "Electronics", "price": Decimal("2500.00")},
        {"id": 3, "name": "Notebook Set", "category": "Stationery", "price": Decimal("500.00")},
        {"id": 4, "name": "Pen Set", "category": "Stationery", "price": Decimal("500.00")},
    ]
    order_rows = [
        {"id": 1, "customer_id": 1, "order_date": date(2026, 11, 1), "total_amount": Decimal("3000.00")},
        {"id": 2, "customer_id": 1, "order_date": date(2026, 11, 30), "total_amount": Decimal("2500.00")},
        {"id": 3, "customer_id": 2, "order_date": date(2026, 11, 15), "total_amount": Decimal("5000.00")},
        {"id": 4, "customer_id": 2, "order_date": date(2026, 12, 1), "total_amount": Decimal("500.00")},
        {"id": 5, "customer_id": 4, "order_date": date(2026, 11, 15), "total_amount": Decimal("6000.00")},
        {"id": 6, "customer_id": 5, "order_date": date(2026, 10, 31), "total_amount": Decimal("6000.00")},
    ]
    item_rows = [
        {"id": 1, "order_id": 1, "product_id": 1, "quantity": 1, "unit_price": Decimal("3000.00")},
        {"id": 2, "order_id": 2, "product_id": 2, "quantity": 1, "unit_price": Decimal("2500.00")},
        {"id": 3, "order_id": 3, "product_id": 2, "quantity": 2, "unit_price": Decimal("2500.00")},
        {"id": 4, "order_id": 4, "product_id": 3, "quantity": 1, "unit_price": Decimal("500.00")},
        {"id": 5, "order_id": 5, "product_id": 1, "quantity": 2, "unit_price": Decimal("3000.00")},
        {"id": 6, "order_id": 6, "product_id": 1, "quantity": 2, "unit_price": Decimal("3000.00")},
    ]

    metadata.create_all(engine)
    with engine.begin() as connection:
        for table, rows in (
            (customers, customer_rows),
            (products, product_rows),
            (orders, order_rows),
            (order_items, item_rows),
        ):
            # A rerun fills missing fixture rows and preserves existing rows.
            statement = insert(table).on_duplicate_key_update(id=table.c.id)
            connection.execute(statement, rows)


def main() -> int:
    try:
        settings = SetupSettings.from_env()
    except ValidationError as error:
        print(error)
        return 1

    engine = setup_engine(settings)
    try:
        seed_retail(engine)
    except SQLAlchemyError as error:
        print(f"Database setup failed ({type(error).__name__}). Check the setup account, schema, and server.")
        return 1
    finally:
        engine.dispose()
    print("Synthetic retail schema and seed data are ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

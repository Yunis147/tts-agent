import os
from pathlib import Path
import secrets
import subprocess
import sys
from decimal import Decimal

import mysql.connector
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from server.config.settings import ReaderSettings, SetupSettings
from server.core.intent_session import IntentSession
from server.core.query_builder import compile_query
from server.core.query_validation import validate_query
from server.core.schema_context import SchemaCache
from server.database.connection import reader_engine
from server.database.discovery import discover_schema
from server.database.executor import ReadOnlyExecutor
from server.database.schema import metadata
from server.database.setup import seed_retail, setup_engine
from server.llm.mock import MockProvider
from server.models.intent import IntentResponse, QueryPlan

pytestmark = pytest.mark.mysql


@pytest.fixture(scope="module")
def mysql_fixture(tmp_path_factory):
    try:
        port = int(os.environ["TTS_AGENT_TEST_MYSQL_PORT"])
        root_user = os.environ["TTS_AGENT_TEST_MYSQL_ADMIN"]
        root_password = os.environ["TTS_AGENT_TEST_MYSQL_PASSWORD"]
    except KeyError as error:
        pytest.fail(f"Set {error.args[0]} for an explicitly selected disposable MySQL server")

    suffix = secrets.token_hex(6)
    schema = f"tts_agent_test_{suffix}"
    private_schema = f"tts_agent_test_{suffix}_private"
    grant_schema = schema.replace("_", r"\_")
    reader = f"sf_reader_{suffix}"
    setup = f"sf_setup_{suffix}"
    reader_password = secrets.token_urlsafe(24)
    setup_password = secrets.token_urlsafe(24)
    root = mysql.connector.connect(
        host="127.0.0.1",
        port=port,
        user=root_user,
        password=root_password,
        autocommit=True,
        connection_timeout=5,
        read_timeout=10,
        write_timeout=10,
    )
    cursor = root.cursor()
    cleanup = []
    try:
        cursor.execute(f"CREATE DATABASE `{schema}`")
        cleanup.append(f"DROP DATABASE `{schema}`")
        cursor.execute(f"CREATE DATABASE `{private_schema}`")
        cleanup.append(f"DROP DATABASE `{private_schema}`")
        cursor.execute(f"CREATE TABLE `{private_schema}`.`private_fixture` (id INT PRIMARY KEY)")
        for user, password in ((setup, setup_password), (reader, reader_password)):
            cursor.execute(f"CREATE USER '{user}'@'localhost' IDENTIFIED BY %s", (password,))
            cleanup.append(f"DROP USER '{user}'@'localhost'")
        cursor.execute(
            f"GRANT SELECT, INSERT, UPDATE, CREATE, REFERENCES ON `{grant_schema}`.* TO '{setup}'@'localhost'"
        )
        db = {"DB_HOST": "127.0.0.1", "DB_PORT": port, "DB_NAME": schema}
        with_setup = setup_engine(
            SetupSettings(**db, DB_ADMIN_USER=setup, DB_ADMIN_PASSWORD=setup_password)
        )
        try:
            seeded = subprocess.run(
                [sys.executable, "-I", "-m", "server.database.setup"],
                cwd=tmp_path_factory.mktemp("mysql-setup"),
                env={
                    **os.environ,
                    **{key: str(value) for key, value in db.items()},
                    "DB_ADMIN_USER": setup,
                    "DB_ADMIN_PASSWORD": setup_password,
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert seeded.returncode == 0, seeded.stdout + seeded.stderr
            cursor.execute(
                f"CREATE TABLE `{schema}`.`external_link` (id INT PRIMARY KEY, "
                f"FOREIGN KEY (id) REFERENCES `{private_schema}`.`private_fixture` (id))"
            )
            cleanup.append(f"DROP TABLE `{schema}`.`external_link`")
            cursor.execute(f"GRANT SELECT ON `{grant_schema}`.* TO '{reader}'@'localhost'")
            reader_settings = ReaderSettings(**db, DB_USER=reader, DB_PASSWORD=reader_password)
            with_reader = reader_engine(reader_settings)
            try:
                yield with_setup, with_reader, reader_settings, private_schema
            finally:
                with_reader.dispose()
        finally:
            with_setup.dispose()
    finally:
        try:
            for statement in reversed(cleanup):
                cursor.execute(statement)
        finally:
            cursor.close()
            root.close()


def test_seed_is_repeatable_and_fixture_supports_spending_question(mysql_fixture):
    setup, reader, _, _ = mysql_fixture
    seed_retail(setup)
    seed_retail(setup)
    with reader.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM customers")) == 5
        assert connection.scalar(text("SELECT COUNT(*) FROM orders")) == 6
        assert connection.scalar(text("SELECT COUNT(*) FROM order_items")) == 6
        assert connection.scalar(text("SELECT COUNT(*) FROM products")) == 4
        assert connection.scalar(text("SELECT COUNT(*) FROM customers WHERE city IS NULL")) == 1
        result = connection.execute(text("""
            SELECT customers.id, SUM(orders.total_amount) AS spending
            FROM customers JOIN orders ON orders.customer_id = customers.id
            WHERE customers.status = 'active' AND orders.order_date >= '2026-11-01'
              AND orders.order_date < '2026-12-01'
            GROUP BY customers.id
            HAVING SUM(orders.total_amount) > 5000
        """)).all()
        assert result == [(1, Decimal("5500.00"))]


def test_innodb_foreign_keys_and_check_constraints(mysql_fixture):
    setup, _, _, _ = mysql_fixture
    with setup.connect() as connection:
        results = dict(connection.execute(text("""
            SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = DATABASE()
        """)).all())
        assert all(results[table] == "InnoDB" for table in metadata.tables)
        with pytest.raises(IntegrityError) as error:
            connection.execute(text("""
                INSERT INTO orders (id, customer_id, order_date, total_amount)
                VALUES (99, 9999, '2026-11-01', 10.00)
            """))
        assert error.value.orig.errno == 1452
        with pytest.raises(DBAPIError) as error:
            connection.execute(text("""
                INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
                VALUES (99, 1, 1, 0, 10.00)
            """))
        assert error.value.orig.errno == 3819


def test_reader_identity_and_connection_cleanup(mysql_fixture):
    _, reader, settings, _ = mysql_fixture
    with reader.connect() as connection:
        assert connection.scalar(text("SELECT CURRENT_USER()")).split("@", 1)[0] == settings.user
        connection_id = connection.scalar(text("SELECT CONNECTION_ID()"))
    assert connection.closed
    with reader.connect() as another_connection:
        assert another_connection.scalar(text("SELECT CONNECTION_ID()")) != connection_id


@pytest.mark.parametrize("statement", [
    "UPDATE customers SET name = 'denied' WHERE id = -1",
    "INSERT INTO customers (id, name, status) SELECT -1, 'denied', 'active' WHERE 1 = 0",
    "DELETE FROM customers WHERE id = -1",
    "CREATE TABLE denied_ddl_fixture (id INT PRIMARY KEY)",
])
def test_mysql_itself_rejects_ungranted_operations(mysql_fixture, statement):
    _, reader, _, _ = mysql_fixture
    with reader.connect() as connection, pytest.raises(DBAPIError) as error:
        connection.execute(text(statement))
    assert error.value.orig.errno == 1142


def test_reader_cannot_select_from_a_different_schema(mysql_fixture):
    _, reader, _, private_schema = mysql_fixture
    with reader.connect() as connection, pytest.raises(DBAPIError) as error:
        connection.execute(text(f"SELECT id FROM `{private_schema}`.`private_fixture`"))
    assert error.value.orig.errno in {1044, 1142}


def test_reader_discovers_tables_columns_keys_and_only_its_own_schema(mysql_fixture):
    _, _, settings, _ = mysql_fixture
    snapshot = discover_schema(settings)
    tables = {table.name: table for table in snapshot.tables}
    assert set(metadata.tables) | {"external_link"} <= tables.keys()
    assert "private_fixture" not in tables
    columns = {column.name: column for column in tables["orders"].columns}
    assert columns["order_date"].data_type == "date"
    assert not columns["order_date"].nullable
    assert any(key.kind == "primary" and key.columns == ("id",) for key in tables["orders"].keys)
    by_name = {edge.name: edge for edge in snapshot.relationships}
    edge = by_name["customer_orders"]
    assert (edge.source, edge.source_columns) == ("orders", ("customer_id",))
    assert (edge.target, edge.target_columns) == ("customers", ("id",))
    assert set(by_name) == {"customer_orders", "order_line_items", "product_line_items"}


def test_schema_wide_reader_sees_new_tables_on_cache_refresh(mysql_fixture):
    setup, reader, settings, _ = mysql_fixture
    cache = SchemaCache(lambda: discover_schema(settings))
    before = cache.get()
    assert "future_table" not in {table.name for table in before.tables}
    with setup.begin() as connection:
        connection.execute(text("CREATE TABLE future_table (id INT PRIMARY KEY)"))
    assert cache.get() is before
    assert "future_table" in {table.name for table in cache.get(refresh=True).tables}
    with reader.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM future_table")) == 0


def test_phase_c_session_grounds_a_mock_plan_in_real_reader_metadata(mysql_fixture):
    _, _, settings, _ = mysql_fixture
    plan = QueryPlan.model_validate_json('''{
        "operation":"select", "entities":{"base":"customers"},
        "metrics":[{"alias":"customer_count", "function":"count"}]
    }''')
    session = IntentSession(
        MockProvider([IntentResponse(status="plan", plan=plan)]),
        SchemaCache(lambda: discover_schema(settings)),
    )
    assert session.submit("Show recent orders").intent.status == "clarification"
    session.cancel_pending()
    assert session.submit("How many customers are there?").intent.plan == plan


def _select_using_compiled_payload(settings, plan_json):
    plan = QueryPlan.model_validate_json(plan_json)
    schema = discover_schema(settings)
    payload = compile_query(plan, schema)
    report = validate_query(payload, plan, schema)
    assert report.status == "approved", report.issues
    checked = report.approved_payload
    assert checked is payload
    # Prepared cursors need an unbuffered connection, separate from SQLAlchemy's metadata connections.
    with mysql.connector.connect(
        host=settings.host, port=settings.port, database=settings.database,
        user=settings.user, password=settings.password.get_secret_value(),
        connection_timeout=settings.connect_timeout, read_timeout=settings.read_timeout,
        write_timeout=settings.write_timeout, allow_local_infile=False, buffered=False, use_pure=True,
    ) as connection:
        with connection.cursor(prepared=True) as cursor:
            cursor.execute(checked.sql, checked.parameters)
            return cursor.fetchall()


def test_phase_d_architecture_plan_returns_only_the_qualified_customer(mysql_fixture):
    _, _, settings, _ = mysql_fixture
    architecture = Path(__file__).resolve().parents[1] / "docs" / "architecture.md"
    example = architecture.read_text(encoding="utf-8").split("```json", 1)[1].split("```", 1)[0]
    assert _select_using_compiled_payload(settings, example) == [(1, "Asha", Decimal("5500.00"))]


def test_phase_d_left_join_keeps_customers_without_orders(mysql_fixture):
    _, _, settings, _ = mysql_fixture
    result = _select_using_compiled_payload(settings, '''{
        "operation":"select", "entities":{"base":"customers","related":["orders"]},
        "projections":["customers.id"], "joins":[{"type":"left","relationship":"customer_orders"}],
        "metrics":[{"alias":"order_count","function":"count","field":"orders.id"}],
        "group_by":["customers.id"], "order_by":[{"field":"customers.id","direction":"asc"}]
    }''')
    assert result == [(1, 2), (2, 2), (3, 0), (4, 1), (5, 1)]


def test_phase_d_mysql_aggregates_and_distinct_are_executable(mysql_fixture):
    _, _, settings, _ = mysql_fixture
    result = _select_using_compiled_payload(settings, '''{
        "operation":"select", "entities":{"base":"orders"},
        "filters":[{"field":"orders.id","op":"in","value":[1,2]}],
        "metrics":[
            {"alias":"total","function":"sum","field":"orders.total_amount"},
            {"alias":"average","function":"avg","field":"orders.total_amount"},
            {"alias":"lowest","function":"min","field":"orders.total_amount"},
            {"alias":"highest","function":"max","field":"orders.total_amount"}
        ]
    }''')
    assert result == [(Decimal("5500.00"), Decimal("2750.00"), Decimal("2500.00"), Decimal("3000.00"))]
    assert _select_using_compiled_payload(settings, '''{
        "operation":"select", "entities":{"base":"customers"},
        "metrics":[{"alias":"known_cities","function":"count","field":"customers.city","distinct":true}]
    }''') == [(2,)]


def test_phase_d_preview_prints_the_plan_sql_and_bindings(mysql_fixture, tmp_path):
    _, _, settings, _ = mysql_fixture
    demo = subprocess.run(
        [sys.executable, "-I", "-m", "server.preview_sql"],
        cwd=tmp_path,
        env={
            **os.environ, "DB_HOST": settings.host, "DB_PORT": str(settings.port),
            "DB_NAME": settings.database, "DB_USER": settings.user,
            "DB_PASSWORD": settings.password.get_secret_value(),
            "LLM_PROVIDER": "mock", "MAX_RESULT_ROWS": "100", "V2_WRITES_ENABLED": "false",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert demo.returncode == 0, demo.stdout + demo.stderr
    assert demo.stdout.count("Compilation passed.") == 2
    assert "Input plan:" in demo.stdout
    assert "SELECT count(*) AS `customer_count`" in demo.stdout
    assert "HAVING sum(`orders`.`total_amount`) > ?" in demo.stdout
    assert 'Bound values, in placeholder order: ["active", "2026-11-01", "2026-12-01", "5000", 10]' in demo.stdout
    assert "Bound value types: str, date, date, Decimal, int" in demo.stdout
    print(demo.stdout, end="")


def test_phase_e_preview_prints_one_approval_and_two_rejections(mysql_fixture, tmp_path):
    _, _, settings, _ = mysql_fixture
    demo = subprocess.run(
        [sys.executable, "-I", "-m", "server.preview_validation"],
        cwd=tmp_path,
        env={
            **os.environ, "DB_HOST": settings.host, "DB_PORT": str(settings.port),
            "DB_NAME": settings.database, "DB_USER": settings.user,
            "DB_PASSWORD": settings.password.get_secret_value(),
            "LLM_PROVIDER": "mock", "MAX_RESULT_ROWS": "100", "V2_WRITES_ENABLED": "false",
        },
        capture_output=True, text=True, timeout=30,
    )
    assert demo.returncode == 0, demo.stdout + demo.stderr
    assert demo.stdout.count("Decision: APPROVED") == 1
    assert demo.stdout.count("Decision: REJECTED") == 2
    assert "semantics [bindings_mismatch]" in demo.stdout
    assert "security [unsupported_syntax]" in demo.stdout
    assert "No query was executed." in demo.stdout


@pytest.mark.parametrize(("projection", "expected_columns", "expected_rows", "reached"), [
    ('"metrics":[{"alias":"n","function":"count"}]', ("n",), ((5,),), False),
    ('"projections":["customers.id"],"filters":[{"field":"customers.id","op":"is_null"}]', ("id",), (), False),
    ('"projections":["customers.id"],"order_by":[{"field":"customers.id","direction":"asc"}],"limit":2', ("id",), ((1,), (2,)), True),
])
def test_phase_f_executor_runs_validated_queries_and_reports_row_limits(
    mysql_fixture, projection, expected_columns, expected_rows, reached,
):
    _, _, settings, _ = mysql_fixture
    plan = QueryPlan.model_validate_json('{"operation":"select","entities":{"base":"customers"},' + projection + '}')
    schema = discover_schema(settings)
    payload = compile_query(plan, schema)
    report = validate_query(payload, plan, schema)
    outcome = ReadOnlyExecutor(settings, timeout_ms=1000).execute(report)
    assert outcome.payload is payload
    assert (outcome.columns, outcome.rows, outcome.limit_reached) == (expected_columns, expected_rows, reached)
    assert outcome.elapsed_ms >= 0


def test_phase_f_preview_prints_real_rows_empty_result_and_corrected_query(mysql_fixture, tmp_path):
    _, _, settings, _ = mysql_fixture
    demo = subprocess.run(
        [sys.executable, "-I", "-m", "server.preview_execution"],
        cwd=tmp_path,
        env={
            **os.environ, "DB_HOST": settings.host, "DB_PORT": str(settings.port),
            "DB_NAME": settings.database, "DB_USER": settings.user,
            "DB_PASSWORD": settings.password.get_secret_value(),
            "LLM_PROVIDER": "mock", "MAX_RESULT_ROWS": "100", "V2_WRITES_ENABLED": "false",
            "MAX_CORRECTIONS": "3", "MAX_LLM_CALLS_PER_TURN": "5",
        },
        capture_output=True, text=True, timeout=30,
    )
    assert demo.returncode == 0, demo.stdout + demo.stderr
    assert "customer_count\n5\n" in demo.stdout
    assert "Status: success (empty)" in demo.stdout
    assert "Model calls: 2 | Corrections: 1" in demo.stdout
    assert "id | order_count\n1 | 2\n2 | 2\n3 | 0\n4 | 1\n5 | 1\n" in demo.stdout
    assert "All three execution checks passed." in demo.stdout

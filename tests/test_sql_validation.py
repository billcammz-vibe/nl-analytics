"""Tests for the safety-critical SQL validator.

Every rule described in the README "Safety" section has a corresponding test
here. These are pure unit tests: they exercise
``validate_and_prepare_sql`` directly and need no database, no network and no
API key — only ``sqlglot``.

The validator treats both the model's generated SQL and any user-edited SQL as
untrusted input, so the cases below deliberately include injection attempts
(multi-statement smuggling, comment smuggling, file-reading functions,
unknown-table references, and non-SELECT statements hidden inside CTEs).
"""

import pytest

from core.sql_validation import validate_and_prepare_sql

ALLOWED = ["sample_sales", "customers"]
MAX_ROWS = 1000


def validate(sql, allowed=ALLOWED, max_rows=MAX_ROWS):
    return validate_and_prepare_sql(sql, allowed, max_rows)


# --------------------------------------------------------------------------- #
# Valid queries
# --------------------------------------------------------------------------- #

def test_simple_select_is_valid():
    result = validate("SELECT region, revenue FROM sample_sales")
    assert result.is_valid
    assert result.error is None
    assert result.sql is not None


def test_select_star_is_valid():
    assert validate("SELECT * FROM sample_sales").is_valid


def test_trailing_semicolon_is_tolerated():
    assert validate("SELECT * FROM sample_sales;").is_valid


def test_table_allowlist_is_case_insensitive():
    assert validate("SELECT * FROM SAMPLE_SALES").is_valid
    assert validate("SELECT * FROM Sample_Sales").is_valid


def test_join_across_two_allowed_tables_is_valid():
    sql = "SELECT * FROM sample_sales s JOIN customers c ON s.customer_id = c.id"
    assert validate(sql).is_valid


# --------------------------------------------------------------------------- #
# CTEs and UNIONs (previously a false-positive rejection — regression test)
# --------------------------------------------------------------------------- #

def test_cte_reference_is_allowed():
    """A WITH clause introduces query-local names that must not be checked
    against the table allowlist. Regression test for a bug where any CTE
    reference was rejected as an 'unknown table'."""
    sql = (
        "WITH by_region AS ("
        "  SELECT region, SUM(revenue) AS total FROM sample_sales GROUP BY region"
        ") SELECT * FROM by_region ORDER BY total DESC"
    )
    result = validate(sql)
    assert result.is_valid, result.error


def test_multiple_ctes_are_allowed():
    sql = (
        "WITH a AS (SELECT * FROM sample_sales), "
        "b AS (SELECT * FROM customers) "
        "SELECT * FROM a JOIN b ON a.customer_id = b.id"
    )
    assert validate(sql).is_valid


def test_union_is_valid_and_limited_as_a_whole():
    result = validate(
        "SELECT region FROM sample_sales UNION SELECT region FROM customers"
    )
    assert result.is_valid
    # The whole union is wrapped so a single LIMIT governs the total row count.
    assert "LIMIT 1000" in result.sql.upper()


# --------------------------------------------------------------------------- #
# Row-limit enforcement
# --------------------------------------------------------------------------- #

def test_missing_limit_is_injected():
    result = validate("SELECT * FROM sample_sales")
    assert "LIMIT 1000" in result.sql.upper()


def test_limit_under_max_is_preserved():
    result = validate("SELECT * FROM sample_sales LIMIT 10")
    assert "LIMIT 10" in result.sql.upper()
    assert "1000" not in result.sql


def test_oversized_limit_is_clamped():
    result = validate("SELECT * FROM sample_sales LIMIT 999999")
    assert result.is_valid
    assert "LIMIT 1000" in result.sql.upper()
    assert "999999" not in result.sql


# --------------------------------------------------------------------------- #
# Empty input
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("sql", ["", "   ", "\n\t", ";"])
def test_empty_input_is_rejected(sql):
    result = validate(sql)
    assert not result.is_valid


# --------------------------------------------------------------------------- #
# Multi-statement smuggling
# --------------------------------------------------------------------------- #

def test_multi_statement_is_rejected():
    result = validate("SELECT 1 FROM sample_sales; DROP TABLE sample_sales")
    assert not result.is_valid
    assert "single" in result.error.lower()


def test_semicolon_between_statements_is_rejected_even_without_ddl():
    assert not validate("SELECT 1; SELECT 2").is_valid


# --------------------------------------------------------------------------- #
# Non-SELECT statement types (rejected at the root)
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE sample_sales",
        "DELETE FROM sample_sales",
        "UPDATE sample_sales SET revenue = 0",
        "INSERT INTO sample_sales VALUES (1)",
        "ALTER TABLE sample_sales ADD COLUMN x INT",
        "CREATE TABLE evil (id INT)",
        "TRUNCATE sample_sales",
        "ATTACH 'other.db'",
        "PRAGMA database_list",
        "SET memory_limit = '1GB'",
        "COPY sample_sales TO 'out.csv'",
    ],
)
def test_non_select_statements_are_rejected(sql):
    assert not validate(sql).is_valid


# --------------------------------------------------------------------------- #
# Comment smuggling (rejected outright, not stripped)
# --------------------------------------------------------------------------- #

def test_line_comment_is_rejected():
    result = validate("SELECT * FROM sample_sales -- all of it")
    assert not result.is_valid
    assert "comment" in result.error.lower()


def test_block_comment_is_rejected():
    result = validate("SELECT * FROM sample_sales /* sneaky */")
    assert not result.is_valid
    assert "comment" in result.error.lower()


# --------------------------------------------------------------------------- #
# File-reading / extension-loading table functions
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT * FROM read_parquet('s3://bucket/x.parquet')",
        "SELECT * FROM read_json_auto('/tmp/x.json')",
        "SELECT * FROM postgres_scan('host', 'db', 'tbl')",
        "SELECT * FROM sqlite_scan('x.db', 'tbl')",
    ],
)
def test_file_reading_functions_are_rejected(sql):
    assert not validate(sql).is_valid


def test_file_function_smuggled_inside_cte_is_rejected():
    sql = "WITH r AS (SELECT * FROM read_parquet('x.parquet')) SELECT * FROM r"
    assert not validate(sql).is_valid


# --------------------------------------------------------------------------- #
# Table allowlist
# --------------------------------------------------------------------------- #

def test_unknown_table_is_rejected():
    result = validate("SELECT * FROM orders")
    assert not result.is_valid
    assert "orders" in result.error.lower()


def test_unknown_table_in_subquery_is_rejected():
    sql = "SELECT * FROM sample_sales WHERE region IN (SELECT region FROM secret)"
    result = validate(sql)
    assert not result.is_valid
    assert "secret" in result.error.lower()


def test_unknown_table_hidden_in_cte_is_rejected():
    sql = "WITH r AS (SELECT * FROM secret_table) SELECT * FROM r"
    result = validate(sql)
    assert not result.is_valid
    assert "secret_table" in result.error.lower()

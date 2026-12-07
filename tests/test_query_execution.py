"""Tests for the runtime execution guarantees.

These back the first safety claim in the README: the warehouse is opened
read-only, so even a validator bug cannot turn into a mutation. They use a
throwaway DuckDB file in a temp directory — no network or API key needed.
"""

import duckdb
import pytest

from core.query_execution import (
    QueryExecutionError,
    execute_query,
)


@pytest.fixture()
def readonly_conn(tmp_path):
    """Build a tiny warehouse, then hand back a read-only connection to it."""
    db_path = str(tmp_path / "warehouse.duckdb")

    writer = duckdb.connect(db_path)  # read-write, used only to seed data
    writer.execute("CREATE TABLE sample_sales (region VARCHAR, revenue DOUBLE)")
    writer.execute(
        "INSERT INTO sample_sales VALUES ('North', 100.0), ('South', 250.0)"
    )
    writer.close()

    conn = duckdb.connect(db_path, read_only=True)
    yield conn
    conn.close()


def test_select_runs_and_returns_rows(readonly_conn):
    result = execute_query(readonly_conn, "SELECT * FROM sample_sales", timeout_seconds=10)
    assert len(result.dataframe) == 2
    assert set(result.dataframe["region"]) == {"North", "South"}
    assert result.elapsed_seconds >= 0


def test_aggregate_query_executes(readonly_conn):
    result = execute_query(
        readonly_conn,
        "SELECT SUM(revenue) AS total FROM sample_sales",
        timeout_seconds=10,
    )
    assert result.dataframe["total"].iloc[0] == 350.0


def test_write_on_readonly_connection_is_refused_by_the_engine(readonly_conn):
    """The engine itself refuses writes on a read-only connection, so a
    mutation can never slip past even if validation were bypassed."""
    with pytest.raises(Exception):
        readonly_conn.execute("CREATE TABLE evil (id INT)")


def test_runtime_error_is_wrapped(readonly_conn):
    """A query that parses but fails at run time surfaces as a typed
    QueryExecutionError rather than a raw duckdb exception."""
    with pytest.raises(QueryExecutionError):
        execute_query(
            readonly_conn,
            "SELECT nonexistent_column FROM sample_sales",
            timeout_seconds=10,
        )

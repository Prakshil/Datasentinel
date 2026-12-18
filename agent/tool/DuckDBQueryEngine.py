"""
DuckDB Query Engine for AutoGen Agents

This module provides a local, credential-free SQL backend for Datasentinel.
It implements the same public interface as ``SnowflakeQueryEngine`` so the
existing AutoGen tool factories and agents can use it without changes.

Environment Variables:
- DUCKDB_PATH: Path to the local DuckDB file (default: ./data/datasentinel.duckdb)
- DUCKDB_BOOTSTRAP_SAMPLE: Set to false to skip creating sample RIDEBOOKING data

The sample data is deterministic and includes the same kinds of quality issues
the prompts already describe (literal 'null' text, duplicate IDs, and
conflicting status flags), so the full workflow can run without a cloud account.
"""

import logging
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List

import duckdb
import pandas as pd
from dotenv import load_dotenv

from agent.tool.SampleRideBookingData import sample_ridebooking_rows

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: Dict[Path, threading.RLock] = {}


def _get_path_lock(db_path: Path) -> threading.RLock:
    """Return a process-wide reentrant lock for a file-backed DuckDB path."""
    resolved = db_path.resolve()
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[resolved] = lock
        return lock


class DuckDBQueryEngine:
    """Execute SQL against a local DuckDB database.

    The class mirrors ``SnowflakeQueryEngine.execute_query``, ``get_table_info``,
    ``list_tables`` and ``test_connection`` so it can be swapped in through
    ``QueryEngineFactory``.
    """

    SAMPLE_TABLE = "RIDEBOOKING"

    def __init__(self, db_path: str | None = None):
        """Initialize the engine and bootstrap sample data when needed."""
        load_dotenv()

        raw_path = db_path if db_path is not None else os.getenv("DUCKDB_PATH")
        configured_path = raw_path.strip() if isinstance(raw_path, str) else ""
        self._memory = configured_path == ":memory:"
        self._memory_connection = None
        if self._memory:
            self.db_path = Path(":memory:")
            self._lock = threading.RLock()
            self._memory_connection = duckdb.connect(":memory:")
        else:
            self.db_path = (
                Path(configured_path).expanduser()
                if configured_path
                else Path("data") / "datasentinel.duckdb"
            )
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._lock = _get_path_lock(self.db_path)

        log_level = os.environ.get("LOG_LEVEL", "ERROR").upper()
        numeric_level = getattr(logging, log_level, logging.ERROR)
        logging.basicConfig(level=numeric_level)
        self.logger = logging.getLogger(__name__)

        bootstrap = os.getenv("DUCKDB_BOOTSTRAP_SAMPLE", "true").strip().lower()
        if bootstrap not in {"0", "false", "no", "off"}:
            self._ensure_sample_data()

    # ------------------------------------------------------------------
    # Connection helpers
    # ------------------------------------------------------------------
    def _connect(self):
        """Open a DuckDB connection to the configured database."""
        target = ":memory:" if self._memory else str(self.db_path)
        return duckdb.connect(target)

    @contextmanager
    def _get_connection(self):
        """Yield a serialized connection and close file-backed connections afterward."""
        with self._lock:
            if self._memory:
                if self._memory_connection is None:
                    self._memory_connection = duckdb.connect(":memory:")
                yield self._memory_connection
                return

            connection = None
            try:
                connection = self._connect()
                yield connection
            finally:
                if connection is not None:
                    connection.close()

    def close(self) -> None:
        """Close the persistent in-memory DuckDB connection if open (idempotent)."""
        with self._lock:
            if self._memory_connection is not None:
                self._memory_connection.close()
                self._memory_connection = None

    # ------------------------------------------------------------------
    # Sample data
    # ------------------------------------------------------------------
    def _ensure_sample_data(self) -> None:
        """Create and populate RIDEBOOKING once, keeping later runs idempotent."""
        with self._get_connection() as connection:
            exists = connection.execute(
                """
                SELECT COUNT(*)
                FROM information_schema.tables
                WHERE UPPER(table_schema) = 'MAIN'
                  AND UPPER(table_name) = ?
                """,
                [self.SAMPLE_TABLE],
            ).fetchone()[0]

            if not exists:
                connection.execute(
                    f'''
                    CREATE TABLE IF NOT EXISTS "{self.SAMPLE_TABLE}" (
                        "DATE" DATE,
                        "TIME" TIME,
                        "BOOKING_ID" VARCHAR,
                        "Booking Status" VARCHAR,
                        "CUSTOMER_ID" VARCHAR,
                        "VEHICLE_TYPE" VARCHAR,
                        "PICKUP_LOCATION" VARCHAR,
                        "DROP_LOCATION" VARCHAR,
                        "AVG_VTAT" DOUBLE,
                        "AVG_CTAT" DOUBLE,
                        "CANCELLED_RIDES_BY_CUSTOMER" VARCHAR,
                        "REASON_FOR_CANCELLING_BY_CUSTOMER" VARCHAR,
                        "CANCELLED_RIDES_BY_DRIVER" VARCHAR,
                        "DRIVER_CANCELLATION_REASON" VARCHAR,
                        "INCOMPLETE_RIDES" VARCHAR,
                        "INCOMPLETE_RIDES_REASON" VARCHAR,
                        "BOOKING_VALUE" VARCHAR,
                        "RIDE_DISTANCE" VARCHAR,
                        "DRIVER_RATINGS" DOUBLE,
                        "CUSTOMER_RATING" DOUBLE,
                        "PAYMENT_METHOD" VARCHAR
                    )
                    '''
                )

            row_count = connection.execute(
                f'SELECT COUNT(*) FROM "{self.SAMPLE_TABLE}"'
            ).fetchone()[0]
            if row_count:
                return

            rows = sample_ridebooking_rows()
            connection.executemany(
                f'INSERT INTO "{self.SAMPLE_TABLE}" VALUES ({", ".join(["?"] * 21)})',
                rows,
            )
            self.logger.info("Seeded %s sample rows into %s", len(rows), self.SAMPLE_TABLE)

    # ------------------------------------------------------------------
    # Public tool interface
    # ------------------------------------------------------------------
    def execute_query(
        self,
        query: str,
        goal: str,
        return_format: str,
    ) -> Dict[str, Any]:
        """Execute SQL and return results in the same shape as the Snowflake tool."""
        return self._execute(query, goal, return_format, None)

    def execute_remediation_dml(self, sql: str) -> Dict[str, Any]:
        """Execute an already-validated DML statement and return affected row count.

        This method is NOT exposed as an LLM tool; it is intended solely for
        the human-approved ``RemediationManager``.
        """
        try:
            with self._get_connection() as connection:
                cursor = connection.execute(sql)
                rows_affected = 0
                if cursor.description is not None:
                    row = cursor.fetchone()
                    if row and isinstance(row[0], int):
                        rows_affected = int(row[0])
                elif cursor.rowcount is not None and cursor.rowcount >= 0:
                    rows_affected = int(cursor.rowcount)
            return {"success": True, "rows_affected": rows_affected}
        except Exception as exc:  # noqa: BLE001
            self.logger.error("DuckDB remediation DML failed: %s", exc)
            return {"success": False, "rows_affected": 0, "error": str(exc)}

    def _execute(
        self,
        query: str,
        goal: str,
        return_format: str,
        params: List[Any] | None,
    ) -> Dict[str, Any]:
        """Internal executor that supports bound parameters for metadata queries."""
        try:
            self.logger.info("Executing DuckDB query: %s", query)
            with self._get_connection() as connection:
                cursor = connection.execute(query, params or [])
                if cursor.description is not None:
                    rows = cursor.fetchall()
                    columns = [description[0] for description in cursor.description]
                    df = pd.DataFrame(rows, columns=columns)
                else:
                    rows = []
                    columns = []
                    df = pd.DataFrame()

            fmt = (return_format or "dict").lower()
            data: Any
            if fmt == "dataframe":
                data = df
            elif fmt == "list":
                data = rows
            else:
                data = df.to_dict("records") if not df.empty else []

            return {
                "success": True,
                "data": data,
                "query": query,
                "goal": goal,
                "row_count": len(rows),
                "columns": columns,
                "data_frame": df,
                "return_format": return_format,
            }
        except Exception as exc:  # noqa: BLE001 - tool returns errors as data
            self.logger.error("DuckDB query failed: %s", exc)
            return {
                "success": False,
                "error": str(exc),
                "query": query,
                "goal": goal,
                "row_count": 0,
                "columns": [],
                "data": None,
                "return_format": return_format,
            }

    def get_table_info(
        self,
        table_name: str,
        schema: str,
        database: str,
    ) -> Dict[str, Any]:
        """Return column metadata for one table."""
        try:
            query = """
                SELECT
                    column_name AS COLUMN_NAME,
                    data_type AS DATA_TYPE,
                    is_nullable AS IS_NULLABLE,
                    column_default AS COLUMN_DEFAULT,
                    ordinal_position AS ORDINAL_POSITION,
                    COLUMN_COMMENT AS COMMENT
                FROM information_schema.columns
                WHERE UPPER(table_name) = ?
            """
            params: List[Any] = [table_name.upper()]
            if schema:
                query += " AND UPPER(table_schema) = ?"
                params.append(schema.upper())
            if database:
                query += " AND UPPER(table_catalog) = ?"
                params.append(database.upper())
            query += " ORDER BY ordinal_position"

            result = self._execute(query, f"Get table information for {table_name}", "dict", params)
            if not result["success"]:
                return result

            return {
                "success": True,
                "table_name": table_name,
                "schema": schema,
                "database": database,
                "columns": result["data"],
                "column_count": result["row_count"],
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "success": False,
                "error": f"Failed to get table info: {exc}",
                "table_name": table_name,
            }

    def list_tables(self, schema: str, database: str) -> Dict[str, Any]:
        """List base tables in the local database."""
        try:
            query = """
                SELECT
                    table_catalog AS DATABASE_NAME,
                    table_schema AS SCHEMA_NAME,
                    table_name AS TABLE_NAME,
                    table_type AS TABLE_TYPE,
                    NULL AS ROW_COUNT,
                    NULL AS BYTES,
                    TABLE_COMMENT AS COMMENT
                FROM information_schema.tables
                WHERE UPPER(table_type) = 'BASE TABLE'
            """
            params: List[Any] = []
            if schema:
                query += " AND UPPER(table_schema) = ?"
                params.append(schema.upper())
            if database:
                query += " AND UPPER(table_catalog) = ?"
                params.append(database.upper())
            query += " ORDER BY table_schema, table_name"

            result = self._execute(query, "List local tables", "dict", params)
            if not result["success"]:
                return result

            return {
                "success": True,
                "tables": result["data"],
                "table_count": result["row_count"],
                "schema": schema,
                "database": database,
            }
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"Failed to list tables: {exc}"}

    def test_connection(self) -> Dict[str, Any]:
        """Return a simple connection check result."""
        result = self.execute_query(
            "SELECT version() AS version, current_database() AS database, current_schema() AS schema",
            "Test DuckDB connection",
            "dict",
        )
        if not result["success"]:
            return result
        return {
            "success": True,
            "message": "Connection successful",
            "details": result["data"][0] if result["data"] else {},
        }

"""
PostgreSQL Query Engine for AutoGen Agents

Implements the same public interface as ``SnowflakeQueryEngine`` and
``DuckDBQueryEngine`` so it can be selected through ``QueryEngineFactory``.

Connection settings (env or .env):
- POSTGRES_DSN or DATABASE_URL: full libpq connection URI
  OR the discrete variables below:
- POSTGRES_HOST (default localhost)
- POSTGRES_PORT (default 5432)
- POSTGRES_DB (required when no DSN)
- POSTGRES_USER (required when no DSN)
- POSTGRES_PASSWORD (required when no DSN)
- POSTGRES_SCHEMA (default public)
- POSTGRES_BOOTSTRAP_SAMPLE (default true; set false to manage data yourself)
"""

import logging
import os
import re
from contextlib import contextmanager
from typing import Any, Dict, List
from urllib.parse import quote_plus

import pandas as pd
import psycopg
from dotenv import load_dotenv
from psycopg import sql

from agent.tool.SampleRideBookingData import COLUMNS, TABLE_NAME, sample_ridebooking_rows

_SCHEMA_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_RESERVED_SCHEMAS = {"pg_catalog", "information_schema"}


class PostgresQueryEngine:
    """Execute SQL against PostgreSQL using psycopg 3."""

    def __init__(self, dsn: str | None = None, schema: str | None = None):
        """Initialize the engine and optionally bootstrap the sample table."""
        load_dotenv()

        self.dsn = dsn or self._load_dsn()
        raw_schema = schema or os.getenv("POSTGRES_SCHEMA") or "public"
        self.schema = self._validate_schema(raw_schema)
        self._connection = None

        log_level = os.environ.get("LOG_LEVEL", "ERROR").upper()
        numeric_level = getattr(logging, log_level, logging.ERROR)
        logging.basicConfig(level=numeric_level)
        self.logger = logging.getLogger(__name__)

        bootstrap = os.getenv("POSTGRES_BOOTSTRAP_SAMPLE", "true").strip().lower()
        if bootstrap not in {"0", "false", "no", "off"}:
            self._ensure_sample_data()

    # ------------------------------------------------------------------
    # Connection helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_schema(raw_schema: str) -> str:
        """Validate POSTGRES_SCHEMA as a safe, non-reserved PostgreSQL identifier."""
        cleaned = raw_schema.strip()
        if not cleaned:
            raise ValueError("POSTGRES_SCHEMA cannot be empty")
        if len(cleaned) > 63:
            raise ValueError("POSTGRES_SCHEMA cannot exceed 63 characters")
        if not _SCHEMA_IDENTIFIER_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid POSTGRES_SCHEMA: unsafe characters in {raw_schema!r}"
            )
        lowered = cleaned.lower()
        if lowered in _RESERVED_SCHEMAS or lowered.startswith("pg_"):
            raise ValueError(
                f"Invalid POSTGRES_SCHEMA: reserved schema {cleaned!r}"
            )
        return cleaned

    def close(self) -> None:
        """Close any held connection state; safe to call multiple times."""
        conn = getattr(self, "_connection", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._connection = None

    @staticmethod
    def _load_dsn() -> str:
        """Build a DSN from POSTGRES_DSN/DATABASE_URL or discrete env vars."""
        dsn = os.getenv("POSTGRES_DSN") or os.getenv("DATABASE_URL")
        if dsn:
            return dsn

        required = {
            "POSTGRES_DB": os.getenv("POSTGRES_DB"),
            "POSTGRES_USER": os.getenv("POSTGRES_USER"),
            "POSTGRES_PASSWORD": os.getenv("POSTGRES_PASSWORD"),
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(
                "PostgreSQL is not configured. Set POSTGRES_DSN or all of: "
                + ", ".join(missing)
            )

        user = required["POSTGRES_USER"] or ""
        password = required["POSTGRES_PASSWORD"] or ""
        dbname = required["POSTGRES_DB"] or ""
        host = os.getenv("POSTGRES_HOST", "localhost")
        port = os.getenv("POSTGRES_PORT", "5432")
        return (
            f"postgresql://{quote_plus(user)}:"
            f"{quote_plus(password)}@{host}:{port}/"
            f"{quote_plus(dbname)}"
        )

    def _connect(self):
        """Open a raw psycopg connection to the configured database."""
        return psycopg.connect(self.dsn)

    @contextmanager
    def _get_connection(self, apply_search_path: bool = True):
        """Yield a connection, optionally with the configured search_path set."""
        connection = None
        try:
            connection = self._connect()
            if apply_search_path:
                with connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL("SET search_path TO {}").format(
                            sql.Identifier(self.schema)
                        )
                    )
                connection.commit()
            yield connection
        except Exception:
            if connection is not None:
                try:
                    connection.rollback()
                except Exception as rb_exc:  # noqa: BLE001
                    self.logger.warning("Rollback failed: %s", rb_exc)
            raise
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception as close_exc:  # noqa: BLE001
                    self.logger.warning("Error closing connection: %s", close_exc)

    # ------------------------------------------------------------------
    # Sample data
    # ------------------------------------------------------------------
    def _ensure_sample_data(self) -> None:
        """Create and populate RIDEBOOKING once, keeping reruns idempotent."""
        table = sql.SQL("{}.{}").format(
            sql.Identifier(self.schema), sql.Identifier(TABLE_NAME)
        )

        # Create the target schema before setting it as the search_path.
        with self._get_connection(apply_search_path=False) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                        sql.Identifier(self.schema)
                    )
                )
            connection.commit()

        with self._get_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM information_schema.tables
                        WHERE table_schema = %s AND table_name = %s
                    )
                    """,
                    (self.schema, TABLE_NAME),
                )
                exists = cursor.fetchone()[0]

                if not exists:
                    cursor.execute(
                        sql.SQL(
                            """
                            CREATE TABLE IF NOT EXISTS {table} (
                                "DATE" DATE,
                                "TIME" TIME,
                                "BOOKING_ID" VARCHAR,
                                "Booking Status" VARCHAR,
                                "CUSTOMER_ID" VARCHAR,
                                "VEHICLE_TYPE" VARCHAR,
                                "PICKUP_LOCATION" VARCHAR,
                                "DROP_LOCATION" VARCHAR,
                                "AVG_VTAT" NUMERIC(10,2),
                                "AVG_CTAT" NUMERIC(10,2),
                                "CANCELLED_RIDES_BY_CUSTOMER" VARCHAR,
                                "REASON_FOR_CANCELLING_BY_CUSTOMER" VARCHAR,
                                "CANCELLED_RIDES_BY_DRIVER" VARCHAR,
                                "DRIVER_CANCELLATION_REASON" VARCHAR,
                                "INCOMPLETE_RIDES" VARCHAR,
                                "INCOMPLETE_RIDES_REASON" VARCHAR,
                                "BOOKING_VALUE" VARCHAR,
                                "RIDE_DISTANCE" VARCHAR,
                                "DRIVER_RATINGS" NUMERIC(3,2),
                                "CUSTOMER_RATING" NUMERIC(3,2),
                                "PAYMENT_METHOD" VARCHAR
                            )
                            """
                        ).format(table=table)
                    )

                cursor.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(table))
                if cursor.fetchone()[0]:
                    connection.commit()
                    return

                insert_sql = sql.SQL("INSERT INTO {table} VALUES ({values})").format(
                    table=table,
                    values=sql.SQL(", ").join(sql.Placeholder() for _ in COLUMNS),
                )
                rows = sample_ridebooking_rows()
                cursor.executemany(insert_sql, rows)
            connection.commit()
            self.logger.info("Seeded %s sample rows into %s", len(rows), TABLE_NAME)

    # ------------------------------------------------------------------
    # Public tool interface
    # ------------------------------------------------------------------
    def execute_query(
        self,
        query: str,
        goal: str,
        return_format: str,
    ) -> Dict[str, Any]:
        """Execute SQL and return results in the same shape as other backends."""
        return self._execute(query, goal, return_format, None)

    def _execute(
        self,
        query: str,
        goal: str,
        return_format: str,
        params: List[Any] | None,
    ) -> Dict[str, Any]:
        """Internal executor supporting bound parameters for metadata queries."""
        try:
            self.logger.info("Executing PostgreSQL query: %s", query)
            with self._get_connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(query, tuple(params) if params else None)
                    if cursor.description is not None:
                        rows = cursor.fetchall()
                        columns = [item.name for item in cursor.description]
                        df = pd.DataFrame(rows, columns=columns)
                    else:
                        rows = []
                        columns = []
                        df = pd.DataFrame()
                connection.commit()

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
            self.logger.error("PostgreSQL query failed: %s", exc)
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
            effective_schema = schema.strip() if schema and schema.strip() else self.schema
            query = """
                SELECT
                    c.column_name AS "COLUMN_NAME",
                    c.data_type AS "DATA_TYPE",
                    c.is_nullable AS "IS_NULLABLE",
                    c.column_default AS "COLUMN_DEFAULT",
                    c.ordinal_position AS "ORDINAL_POSITION",
                    pg_catalog.col_description(
                        (pg_catalog.quote_ident(c.table_schema) || '.'
                         || pg_catalog.quote_ident(c.table_name))::regclass,
                        c.ordinal_position
                    ) AS "COMMENT"
                FROM information_schema.columns c
                WHERE UPPER(c.table_name) = UPPER(%s)
                  AND UPPER(c.table_schema) = UPPER(%s)
            """
            params: List[Any] = [table_name, effective_schema]
            if database:
                query += " AND UPPER(c.table_catalog) = UPPER(%s)"
                params.append(database)
            query += " ORDER BY c.ordinal_position"

            result = self._execute(
                query, f"Get table information for {table_name}", "dict", params
            )
            if not result["success"]:
                return result

            return {
                "success": True,
                "table_name": table_name,
                "schema": effective_schema,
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
        """List base tables, excluding PostgreSQL system schemas."""
        try:
            effective_schema = schema.strip() if schema and schema.strip() else self.schema
            query = """
                SELECT
                    t.table_catalog AS "DATABASE_NAME",
                    t.table_schema AS "SCHEMA_NAME",
                    t.table_name AS "TABLE_NAME",
                    t.table_type AS "TABLE_TYPE",
                    NULL::bigint AS "ROW_COUNT",
                    NULL::bigint AS "BYTES",
                    pg_catalog.obj_description(
                        (pg_catalog.quote_ident(t.table_schema) || '.'
                         || pg_catalog.quote_ident(t.table_name))::regclass
                    ) AS "COMMENT"
                FROM information_schema.tables t
                WHERE t.table_type = 'BASE TABLE'
                  AND t.table_schema NOT IN ('pg_catalog', 'information_schema')
                  AND UPPER(t.table_schema) = UPPER(%s)
            """
            params: List[Any] = [effective_schema]
            if database:
                query += " AND UPPER(t.table_catalog) = UPPER(%s)"
                params.append(database)
            query += " ORDER BY t.table_schema, t.table_name"

            result = self._execute(query, "List PostgreSQL tables", "dict", params)
            if not result["success"]:
                return result

            return {
                "success": True,
                "tables": result["data"],
                "table_count": result["row_count"],
                "schema": effective_schema,
                "database": database,
            }
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"Failed to list tables: {exc}"}

    def test_connection(self) -> Dict[str, Any]:
        """Return a simple connection check result."""
        result = self._execute(
            """
            SELECT
                version() AS version,
                current_database() AS database,
                current_schema() AS schema,
                current_user AS username
            """,
            "Test PostgreSQL connection",
            "dict",
            None,
        )
        if not result["success"]:
            return result
        return {
            "success": True,
            "message": "Connection successful",
            "details": result["data"][0] if result["data"] else {},
        }

"""Live SQL schema introspection with static metadata/schema.json enrichment."""

import json
import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "metadata" / "schema.json"


def load_static_schema(schema_path: Optional[str | Path] = None) -> dict[str, Any]:
    """Load optional static schema annotations from ``metadata/schema.json``."""
    path = Path(schema_path) if schema_path is not None else DEFAULT_SCHEMA_PATH
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        logger.debug("Static schema file not found at %s", path)
        return {}
    except json.JSONDecodeError:
        logger.warning("Invalid JSON in schema file %s", path)
        return {}


def _table_entry_name(entry: dict[str, Any]) -> str:
    return str(entry.get("TABLE_NAME") or entry.get("table_name") or "").strip()


def _table_entry_schema(entry: dict[str, Any]) -> str:
    return str(entry.get("SCHEMA_NAME") or entry.get("schema_name") or "").strip()


def _choose_table(
    tables: list[dict[str, Any]],
    target_table: Optional[str],
    static_table: str,
) -> tuple[str, str]:
    """Select the target table and its schema from discovered tables."""
    if target_table:
        for entry in tables:
            name = _table_entry_name(entry)
            if name.upper() == target_table.strip().upper():
                return name, _table_entry_schema(entry)
        return target_table.strip(), ""

    if static_table:
        for entry in tables:
            name = _table_entry_name(entry)
            if name.upper() == static_table.strip().upper():
                return name, _table_entry_schema(entry)

    first = tables[0]
    return _table_entry_name(first), _table_entry_schema(first)


def _normalize_live_columns(
    live_columns: list[Any],
    static_cols: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert raw query-engine column metadata into canonical schema dicts."""
    merged_columns: list[dict[str, Any]] = []
    for col in live_columns:
        col_name = str(col.get("COLUMN_NAME") or col.get("name") or "")
        col_type = str(col.get("DATA_TYPE") or col.get("type") or "")
        merged_col: dict[str, Any] = {"name": col_name, "type": col_type}
        if col.get("IS_NULLABLE") is not None:
            merged_col["nullable"] = col.get("IS_NULLABLE")

        static_meta = static_cols.get(col_name) or next(
            (
                meta
                for key, meta in static_cols.items()
                if key.upper() == col_name.upper()
            ),
            None,
        )
        if static_meta:
            for field in ("description", "unit", "scale", "note"):
                if field in static_meta:
                    merged_col[field] = static_meta[field]
        elif col.get("COMMENT"):
            merged_col["description"] = col["COMMENT"]

        merged_columns.append(merged_col)
    return merged_columns


def load_effective_schema(
    query_engine: Any = None,
    schema_path: Optional[str | Path] = None,
    target_table: Optional[str] = None,
    introspect: bool = True,
    include_all_tables: bool = False,
    max_tables: int = 10,
) -> dict[str, Any]:
    """Discover live table metadata from ``query_engine`` and merge optional static notes.

    Falls back to ``metadata/schema.json`` when database introspection is
    disabled, unavailable, or returns no tables. When ``include_all_tables``
    is True, discovers up to ``max_tables`` tables into ``schema["tables"]``.
    """
    static_schema = load_static_schema(schema_path)
    static_table = str(static_schema.get("table_name") or "").strip()

    if introspect and query_engine is not None and hasattr(query_engine, "list_tables"):
        try:
            tables_res = query_engine.list_tables("", "")
        except Exception as exc:  # noqa: BLE001 - graceful fallback
            logger.warning("Schema introspection list_tables failed: %s", exc)
            tables_res = {"success": False}

        tables = tables_res.get("tables") if tables_res.get("success") else None
        if isinstance(tables, list) and tables:
            available_tables = [
                name for name in (_table_entry_name(entry) for entry in tables) if name
            ]
            chosen_table, chosen_schema = _choose_table(tables, target_table, static_table)
            if chosen_table and hasattr(query_engine, "get_table_info"):
                try:
                    info_res = query_engine.get_table_info(chosen_table, chosen_schema, "")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Schema introspection get_table_info failed: %s", exc)
                    info_res = {"success": False}

                live_columns = info_res.get("columns") if info_res.get("success") else None
                if isinstance(live_columns, list) and live_columns:
                    matches_static = bool(
                        static_table and chosen_table.upper() == static_table.upper()
                    )
                    static_cols = (
                        {
                            str(col.get("name", "")): col
                            for col in static_schema.get("columns", [])
                            if isinstance(col, dict)
                        }
                        if matches_static
                        else {}
                    )
                    merged_columns = _normalize_live_columns(live_columns, static_cols)

                    result: dict[str, Any] = {
                        "table_name": chosen_table,
                        "columns": merged_columns,
                        "available_tables": available_tables,
                        "schema_source": "live_introspection",
                    }
                    if chosen_schema:
                        result["schema_name"] = chosen_schema
                    if matches_static:
                        for extra in ("description", "data_quality_notes", "common_queries"):
                            if extra in static_schema:
                                result[extra] = static_schema[extra]

                    if include_all_tables:
                        cap = max(1, int(max_tables))
                        table_entries: list[dict[str, Any]] = [
                            {
                                "table_name": chosen_table,
                                "schema_name": chosen_schema,
                                "columns": merged_columns,
                            }
                        ]
                        for entry in tables:
                            if len(table_entries) >= cap:
                                break
                            extra_name = _table_entry_name(entry)
                            extra_schema = _table_entry_schema(entry)
                            if not extra_name or extra_name.upper() == chosen_table.upper():
                                continue
                            try:
                                extra_info = query_engine.get_table_info(
                                    extra_name, extra_schema, ""
                                )
                            except Exception as exc:  # noqa: BLE001
                                logger.warning(
                                    "Multi-table introspection failed for %s: %s", extra_name, exc
                                )
                                continue
                            extra_cols = (
                                extra_info.get("columns") if extra_info.get("success") else None
                            )
                            if isinstance(extra_cols, list) and extra_cols:
                                extra_static = (
                                    {
                                        str(col.get("name", "")): col
                                        for col in static_schema.get("columns", [])
                                        if isinstance(col, dict)
                                    }
                                    if static_table and extra_name.upper() == static_table.upper()
                                    else {}
                                )
                                table_entries.append(
                                    {
                                        "table_name": extra_name,
                                        "schema_name": extra_schema,
                                        "columns": _normalize_live_columns(extra_cols, extra_static),
                                    }
                                )
                        result["tables"] = table_entries

                    return result

    fallback = dict(static_schema)
    if fallback:
        fallback.setdefault("schema_source", "static_json")
    return fallback

"""CSV and Parquet dataset ingestion helpers for local DuckDB sessions."""

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Any, Optional

import duckdb
import pandas as pd

from agent.tool.DuckDBQueryEngine import _get_path_lock

_NON_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")
_SUPPORTED_SUFFIXES = {".csv", ".parquet"}


def compute_upload_signature(
    filename: str,
    file_bytes: bytes,
    table_name: Optional[str] = None,
) -> str:
    """Compute a deterministic signature for deduplicating Streamlit reruns."""
    digest = hashlib.sha256(file_bytes).hexdigest()
    return f"{filename}:{table_name or ''}:{digest}"


def sanitize_table_name(raw_name: str) -> str:
    """Normalize an uploaded filename or table string into a safe SQL identifier."""
    raw = str(raw_name or "").strip()
    stem = Path(raw).stem if "." in raw else raw
    cleaned = _NON_IDENT_RE.sub("_", stem).strip("_")
    if not cleaned:
        return "uploaded_data"
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned[:63]


def load_uploaded_file_to_duckdb(
    file_bytes: bytes,
    filename: str,
    db_path: str | Path,
    table_name: Optional[str] = None,
) -> dict[str, Any]:
    """Load CSV or Parquet bytes into a DuckDB table and return table metadata."""
    suffix = Path(str(filename or "")).suffix.lower()
    if suffix not in _SUPPORTED_SUFFIXES:
        raise ValueError(
            f"Unsupported dataset format {suffix!r}. Upload a .csv or .parquet file."
        )
    if not file_bytes:
        raise ValueError("Uploaded file is empty.")

    buffer = io.BytesIO(file_bytes)
    if suffix == ".csv":
        df = pd.read_csv(buffer)
    else:
        df = pd.read_parquet(buffer)

    if df.empty or len(df.columns) == 0:
        raise ValueError("Uploaded dataset contains no rows or columns.")

    safe_table = sanitize_table_name(table_name or filename)
    target_path = Path(db_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    with _get_path_lock(target_path):
        conn = duckdb.connect(str(target_path))
        try:
            conn.register("uploaded_df", df)
            conn.execute(
                f'CREATE OR REPLACE TABLE "{safe_table}" AS SELECT * FROM uploaded_df'
            )
        finally:
            try:
                conn.unregister("uploaded_df")
            except Exception:  # noqa: BLE001
                pass
            conn.close()

    return {
        "success": True,
        "db_path": str(target_path),
        "table_name": safe_table,
        "row_count": int(len(df)),
        "columns": [str(col) for col in df.columns],
    }

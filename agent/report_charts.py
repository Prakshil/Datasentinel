"""Deterministic dataset quality metrics and matplotlib PNG charts for DataSentinel reports."""

from __future__ import annotations

import base64
import io
import logging
import re
from typing import Any, Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

logger = logging.getLogger(__name__)

SENTINEL_STRINGS = {
    "null",
    "none",
    "nan",
    "n/a",
    "na",
    "error",
    "unknown",
    "nil",
    "missing",
    "-",
    "--",
}
_SAFE_TABLE_RE = re.compile(r"^[A-Za-z0-9_.\-$ ]+$")


def _fig_to_data_uri(fig: Any) -> str:
    """Render a matplotlib Figure to a base64 PNG data URI and close it."""
    buf = io.BytesIO()
    try:
        fig.savefig(buf, format="png", dpi=130, bbox_inches="tight", facecolor="white")
        encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    finally:
        plt.close(fig)


def _quote_table_identifier(table_name: str) -> str:
    cleaned = str(table_name or "").strip()
    if not cleaned or not _SAFE_TABLE_RE.fullmatch(cleaned):
        raise ValueError(f"Unsafe table identifier for metrics collection: {table_name!r}")
    parts = [part.strip() for part in cleaned.split(".") if part.strip()]
    return ".".join(f'"{part}"' for part in parts)


def _looks_date_column(col_name: str, non_empty: pd.Series) -> bool:
    lower_name = col_name.lower()
    if any(tok in lower_name for tok in ("date", "time", "timestamp", "created", "updated")):
        return True
    sample = non_empty.astype(str).head(25)
    if sample.empty:
        return False
    date_like = sample.str.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}").sum()
    return bool(date_like >= max(3, len(sample) // 3))


def collect_dataset_metrics(
    query_engine: Any,
    schema: Optional[dict[str, Any]] = None,
    max_rows: int = 50_000,
) -> Optional[dict[str, Any]]:
    """Query a bounded sample of the active table and compute per-column quality metrics."""
    if query_engine is None or not hasattr(query_engine, "execute_query"):
        return None

    table_name = str((schema or {}).get("table_name") or "").strip()
    if not table_name and hasattr(query_engine, "list_tables"):
        try:
            listed = query_engine.list_tables("", "")
            tables = listed.get("tables") if listed.get("success") else None
            if isinstance(tables, list) and tables:
                first = tables[0]
                if isinstance(first, dict):
                    table_name = str(first.get("TABLE_NAME") or first.get("table_name") or "").strip()
                else:
                    table_name = str(first).strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed listing tables for metrics: %s", exc)
            return None

    if not table_name:
        return None

    try:
        quoted = _quote_table_identifier(table_name)
        cap = max(1, int(max_rows))
        res = query_engine.execute_query(
            f"SELECT * FROM {quoted} LIMIT {cap}",
            f"Collect visual data quality metrics for {table_name}",
            "dataframe",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Metrics query failed for %s: %s", table_name, exc)
        return None

    if not res.get("success"):
        return None

    df = res.get("data_frame")
    if df is None:
        raw_data = res.get("data")
        df = raw_data if isinstance(raw_data, pd.DataFrame) else pd.DataFrame(raw_data or [])

    if not isinstance(df, pd.DataFrame):
        return None

    total_rows = int(len(df))
    duplicate_rows = int(df.duplicated().sum()) if total_rows > 0 else 0

    columns_summary: list[dict[str, Any]] = []
    numeric_series: dict[str, list[float]] = {}
    categorical_top: dict[str, list[tuple[str, int]]] = {}

    for col in df.columns:
        col_name = str(col)
        series = df[col]
        is_null = series.isna()
        null_count = int(is_null.sum())

        non_null = series[~is_null]
        as_text = non_null.astype(str).str.strip()
        is_empty = as_text == ""
        empty_count = int(is_empty.sum())

        non_empty = as_text[~is_empty]
        lowered = non_empty.str.lower()
        is_sentinel = lowered.isin(SENTINEL_STRINGS)
        anomaly_count = int(is_sentinel.sum())

        clean_series = non_empty[~is_sentinel]
        valid_count = int(len(clean_series))
        distinct_count = int(clean_series.nunique()) if valid_count > 0 else 0

        non_numeric_count = 0
        invalid_date_count = 0
        inferred_kind = "text"

        if pd.api.types.is_numeric_dtype(series):
            inferred_kind = "numeric"
            clean_nums = pd.to_numeric(non_null, errors="coerce").dropna()
            if len(clean_nums) >= 2 and len(numeric_series) < 4:
                numeric_series[col_name] = [float(v) for v in clean_nums.tolist()]
        elif valid_count > 0:
            parsed_nums = pd.to_numeric(clean_series, errors="coerce")
            num_ratio = float(parsed_nums.notna().sum()) / float(valid_count)
            if num_ratio >= 0.35:
                inferred_kind = "numeric"
                non_numeric_count = int(parsed_nums.isna().sum()) + anomaly_count
                valid_nums = parsed_nums.dropna()
                if len(valid_nums) >= 2 and len(numeric_series) < 4:
                    numeric_series[col_name] = [float(v) for v in valid_nums.tolist()]
            elif _looks_date_column(col_name, clean_series):
                inferred_kind = "date"
                parsed_dates = pd.to_datetime(clean_series, errors="coerce", format="mixed")
                invalid_date_count = int(parsed_dates.isna().sum()) + anomaly_count

        if inferred_kind == "text" and total_rows > 0:
            # Capture top frequencies including sentinel strings for visibility.
            labeled = series.fillna("(SQL NULL)").astype(str).str.strip().replace({"": "(EMPTY)"})
            distinct_all = int(labeled.nunique())
            if 2 <= distinct_all <= 25 and len(categorical_top) < 4:
                vc = labeled.value_counts().head(8)
                categorical_top[col_name] = [(str(k), int(v)) for k, v in vc.items()]

        denom = max(total_rows, 1)
        anomaly_samples = non_empty[is_sentinel].value_counts().head(3)
        sample_anomalies = [f"{k} ({v})" for k, v in anomaly_samples.items()]

        columns_summary.append(
            {
                "name": col_name,
                "dtype": str(series.dtype),
                "inferred_kind": inferred_kind,
                "total_rows": total_rows,
                "null_count": null_count,
                "empty_count": empty_count,
                "anomaly_count": anomaly_count,
                "valid_count": valid_count,
                "valid_pct": round((valid_count / denom) * 100.0, 1),
                "null_pct": round((null_count / denom) * 100.0, 1),
                "empty_pct": round((empty_count / denom) * 100.0, 1),
                "anomaly_pct": round((anomaly_count / denom) * 100.0, 1),
                "distinct_count": distinct_count,
                "non_numeric_count": non_numeric_count,
                "invalid_date_count": invalid_date_count,
                "sample_anomalies": sample_anomalies,
            }
        )

    return {
        "table_name": table_name,
        "row_count": total_rows,
        "column_count": int(len(df.columns)),
        "duplicate_rows": duplicate_rows,
        "columns": columns_summary,
        "numeric_series": numeric_series,
        "categorical_top": categorical_top,
    }


def _render_completeness_chart(columns: list[dict[str, Any]]) -> str:
    names = [str(c["name"])[:24] for c in columns][::-1]
    valid_vals = [float(c["valid_pct"]) for c in columns][::-1]
    missing_vals = [float(c["null_pct"]) + float(c["empty_pct"]) for c in columns][::-1]
    anomaly_vals = [float(c["anomaly_pct"]) for c in columns][::-1]

    height = max(3.0, 0.45 * len(names) + 1.4)
    fig, ax = plt.subplots(figsize=(9.5, height))
    y = list(range(len(names)))

    ax.barh(y, valid_vals, color="#2e7d32", label="Valid %")
    ax.barh(y, missing_vals, left=valid_vals, color="#f9a825", label="SQL NULL / Empty %")
    left2 = [v + m for v, m in zip(valid_vals, missing_vals, strict=True)]
    ax.barh(
        y,
        anomaly_vals,
        left=left2,
        color="#c62828",
        label="Anomaly ('null'/ERROR/UNKNOWN) %",
    )

    for idx, pct in enumerate(valid_vals):
        ax.text(min(pct + 1.5, 101.0), idx, f"{pct:.1f}% valid", va="center", fontsize=8.5, color="#1f2937")

    ax.set_yticks(y)
    ax.set_yticklabels(names, fontsize=9)
    ax.set_xlim(0, 114)
    ax.set_xlabel("Percentage of Rows (%)")
    ax.set_title("Column Health Breakdown (Valid vs Missing vs Sentinel Anomalies)", fontsize=11, fontweight="bold")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.14), ncol=3, frameon=False, fontsize=8.5)
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    fig.tight_layout()
    return _fig_to_data_uri(fig)


def _render_issues_summary_chart(analysis: Any, quality_score: Optional[float]) -> str:
    issues = []
    if isinstance(analysis, dict):
        issues = list(analysis.get("issues") or [])
    elif analysis is not None:
        issues = list(getattr(analysis, "issues", []) or [])

    sev_order = ["Critical", "High", "Medium", "Low"]
    sev_colors = ["#b71c1c", "#e65100", "#f9a825", "#1976d2"]
    sev_counts = {s: 0 for s in sev_order}
    for issue in issues:
        raw_sev = (
            issue.get("severity")
            if isinstance(issue, dict)
            else getattr(issue, "severity", "")
        )
        matched = next((s for s in sev_order if s.lower() == str(raw_sev).strip().lower()), None)
        if matched:
            sev_counts[matched] += 1

    fig, (ax_score, ax_sev) = plt.subplots(1, 2, figsize=(9.5, 3.2), gridspec_kw={"width_ratios": [1, 1.5]})

    score_val = float(quality_score) if quality_score is not None else 100.0
    score_color = "#2e7d32" if score_val >= 80 else ("#f9a825" if score_val >= 60 else "#c62828")
    ax_score.barh([0], [score_val], color=score_color, height=0.45)
    ax_score.barh([0], [max(0.0, 100.0 - score_val)], left=[score_val], color="#e5e7eb", height=0.45)
    ax_score.set_xlim(0, 100)
    ax_score.set_yticks([])
    ax_score.set_xlabel("Score (0 - 100)")
    ax_score.set_title(f"Overall Data Quality Score: {score_val:.1f}/100", fontsize=10.5, fontweight="bold")
    ax_score.text(min(max(score_val, 8.0), 92.0), 0, f"{score_val:.1f}", ha="center", va="center", color="white", fontweight="bold", fontsize=12)

    counts = [sev_counts[s] for s in sev_order]
    bars = ax_sev.bar(sev_order, counts, color=sev_colors, width=0.55)
    for bar, cnt in zip(bars, counts, strict=True):
        ax_sev.text(bar.get_x() + bar.get_width() / 2.0, cnt + 0.08, str(cnt), ha="center", va="bottom", fontsize=9)
    ax_sev.set_ylim(0, max(counts or [0]) + 1.2)
    ax_sev.set_ylabel("Issue Count")
    ax_sev.set_title("Identified Issues by Severity", fontsize=10.5, fontweight="bold")
    ax_sev.grid(axis="y", linestyle="--", alpha=0.35)

    fig.tight_layout()
    return _fig_to_data_uri(fig)


def _render_numeric_chart(numeric_series: dict[str, list[float]]) -> str:
    items = list(numeric_series.items())[:4]
    cols = min(2, len(items))
    rows = (len(items) + cols - 1) // cols
    fig, axes = plt.subplots(rows, cols, figsize=(9.5, 3.0 * rows), squeeze=False)

    for idx, (col_name, values) in enumerate(items):
        ax = axes[idx // cols][idx % cols]
        s = pd.Series(values, dtype=float)
        ax.hist(s, bins=min(20, max(5, s.nunique())), color="#1565c0", edgecolor="white", alpha=0.9)
        ax.axvline(float(s.mean()), color="#c62828", linestyle="--", linewidth=1.2, label=f"Mean {s.mean():.2f}")
        ax.axvline(float(s.median()), color="#2e7d32", linestyle=":", linewidth=1.4, label=f"Med {s.median():.2f}")
        ax.set_title(f"{col_name} (n={len(s)})", fontsize=9.5, fontweight="bold")
        ax.legend(fontsize=7.5, frameon=False)
        ax.grid(axis="y", linestyle="--", alpha=0.3)

    for empty_idx in range(len(items), rows * cols):
        axes[empty_idx // cols][empty_idx % cols].axis("off")

    fig.suptitle("Numeric Distributions (Parsed Valid Values)", fontsize=11, fontweight="bold", y=1.02)
    fig.tight_layout()
    return _fig_to_data_uri(fig)


def _render_categorical_chart(categorical_top: dict[str, list[tuple[str, int]]]) -> str:
    items = list(categorical_top.items())[:4]
    cols = min(2, len(items))
    rows = (len(items) + cols - 1) // cols
    fig, axes = plt.subplots(rows, cols, figsize=(9.5, 3.1 * rows), squeeze=False)

    for idx, (col_name, pairs) in enumerate(items):
        ax = axes[idx // cols][idx % cols]
        labels = [p[0][:22] for p in pairs][::-1]
        counts = [p[1] for p in pairs][::-1]
        colors = [
            "#c62828"
            if (p[0].lower() in SENTINEL_STRINGS or p[0] in {"(SQL NULL)", "(EMPTY)"})
            else "#1f77b4"
            for p in pairs
        ][::-1]
        ax.barh(range(len(labels)), counts, color=colors)
        ax.set_yticks(range(len(labels)))
        ax.set_yticklabels(labels, fontsize=8)
        ax.set_title(f"{col_name} — Top Values", fontsize=9.5, fontweight="bold")
        ax.grid(axis="x", linestyle="--", alpha=0.3)

    for empty_idx in range(len(items), rows * cols):
        axes[empty_idx // cols][empty_idx % cols].axis("off")

    fig.suptitle("Categorical Value Frequencies (Red = Missing / Sentinel Strings)", fontsize=11, fontweight="bold", y=1.02)
    fig.tight_layout()
    return _fig_to_data_uri(fig)


def generate_report_charts(
    dataset_metrics: Optional[dict[str, Any]],
    analysis: Any = None,
    quality_score: Optional[float] = None,
) -> dict[str, str]:
    """Generate base64-encoded PNG chart URIs from dataset metrics and findings."""
    charts: dict[str, str] = {}

    if analysis is not None or quality_score is not None:
        try:
            charts["issues_summary"] = _render_issues_summary_chart(analysis, quality_score)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed generating issues summary chart: %s", exc)

    if not dataset_metrics:
        return charts

    columns = list(dataset_metrics.get("columns") or [])
    if columns:
        try:
            charts["completeness"] = _render_completeness_chart(columns)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed generating completeness chart: %s", exc)

    numeric_series = dict(dataset_metrics.get("numeric_series") or {})
    if numeric_series:
        try:
            charts["numeric_distributions"] = _render_numeric_chart(numeric_series)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed generating numeric distributions chart: %s", exc)

    categorical_top = dict(dataset_metrics.get("categorical_top") or {})
    if categorical_top:
        try:
            charts["categorical_breakdown"] = _render_categorical_chart(categorical_top)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed generating categorical chart: %s", exc)

    return charts

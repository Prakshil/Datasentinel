"""Rich HTML dashboard builder and enricher for DataSentinel executive reports."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any, Optional

from agent.html_sanitizer import sanitize_report_html

_CHART_TITLES = {
    "issues_summary": "Quality Score & Issue Severity Breakdown",
    "completeness": "Column-by-Column Completeness & Sentinel Anomalies",
    "numeric_distributions": "Numeric Value Distributions (Parsed Values)",
    "categorical_breakdown": "Categorical Frequencies & Dirty String Detection",
}

_DASHBOARD_CSS = """
<style>
#datasentinel-analytics { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #1f2937; margin-top: 28px; }
#datasentinel-analytics h2 { color: #0f172a; border-bottom: 2px solid #cbd5e1; padding-bottom: 6px; margin-top: 26px; }
.ds-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin: 16px 0; }
.ds-kpi { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px 14px; }
.ds-kpi-label { font-size: 12px; color: #64748b; text-transform: uppercase; letter-spacing: 0.04em; }
.ds-kpi-val { font-size: 22px; font-weight: 700; color: #0f172a; margin-top: 4px; }
.ds-table { border-collapse: collapse; width: 100%; font-size: 13.5px; margin: 12px 0; }
.ds-table th, .ds-table td { border: 1px solid #e2e8f0; padding: 8px 10px; text-align: left; }
.ds-table th { background: #f1f5f9; font-weight: 600; color: #334155; }
.ds-chart-card { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px; margin: 14px 0; }
.ds-chart-card img { max-width: 100%; height: auto; display: block; margin: 6px auto 0; }
.ds-badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; color: white; }
.ds-badge-critical { background: #b71c1c; }
.ds-badge-high { background: #e65100; }
.ds-badge-medium { background: #d97706; }
.ds-badge-low { background: #1976d2; }
.ds-sql-pre { background: #0f172a; color: #e2e8f0; padding: 10px; border-radius: 6px; overflow-x: auto; font-size: 12px; white-space: pre-wrap; }
</style>
""".strip()


def _badge_class(severity: str) -> str:
    norm = str(severity or "").strip().lower()
    if norm in {"critical", "high", "medium", "low"}:
        return f"ds-badge ds-badge-{norm}"
    return "ds-badge ds-badge-medium"


def build_visual_dashboard_section(
    *,
    goal: str,
    metrics: Optional[dict[str, Any]] = None,
    charts: Optional[dict[str, str]] = None,
    analysis: Any = None,
    quality_score: Optional[float] = None,
    investigation_results: Optional[list[Any]] = None,
    profiling_results: Optional[list[Any]] = None,
    profiling_links: Optional[list[str]] = None,
) -> str:
    """Build an executive visual HTML analytics section with KPIs, tables, and graphs."""
    parts: list[str] = [_DASHBOARD_CSS, '<section id="datasentinel-analytics">']

    total_queries = (
        sum(len(getattr(r, "tasks_executed", []) or []) for r in (investigation_results or []))
    )
    total_profiles = (
        sum(len(getattr(r, "tasks_executed", []) or []) for r in (profiling_results or []))
    )
    table_label = escape(str((metrics or {}).get("table_name") or "Target Dataset"))
    row_count = (metrics or {}).get("row_count", "N/A")
    col_count = (metrics or {}).get("column_count", "N/A")
    dup_count = (metrics or {}).get("duplicate_rows", "N/A")
    score_display = f"{float(quality_score):.1f}/100" if quality_score is not None else "N/A"

    parts.append(f"<h2>Quantified Data Quality Dashboard — {table_label}</h2>")
    parts.append(f"<p><strong>Goal:</strong> {escape(goal)}</p>")
    parts.append(
        '<div class="ds-kpi-grid">'
        f'<div class="ds-kpi"><div class="ds-kpi-label">Quality Score</div><div class="ds-kpi-val">{escape(score_display)}</div></div>'
        f'<div class="ds-kpi"><div class="ds-kpi-label">Rows Audited</div><div class="ds-kpi-val">{escape(str(row_count))}</div></div>'
        f'<div class="ds-kpi"><div class="ds-kpi-label">Columns</div><div class="ds-kpi-val">{escape(str(col_count))}</div></div>'
        f'<div class="ds-kpi"><div class="ds-kpi-label">Duplicate Rows</div><div class="ds-kpi-val">{escape(str(dup_count))}</div></div>'
        f'<div class="ds-kpi"><div class="ds-kpi-label">SQL Checks Run</div><div class="ds-kpi-val">{total_queries}</div></div>'
        f'<div class="ds-kpi"><div class="ds-kpi-label">Profiles Built</div><div class="ds-kpi-val">{total_profiles}</div></div>'
        "</div>"
    )

    if charts:
        parts.append("<h2>Visual Analytics &amp; Graphs</h2>")
        for key in ("issues_summary", "completeness", "numeric_distributions", "categorical_breakdown"):
            uri = charts.get(key)
            if not uri:
                continue
            title = escape(_CHART_TITLES.get(key, key.replace("_", " ").title()))
            parts.append(
                f'<div class="ds-chart-card"><h3>{title}</h3>'
                f'<img src="{escape(uri, quote=True)}" alt="{title}" /></div>'
            )

    columns = list((metrics or {}).get("columns") or [])
    if columns:
        parts.append("<h2>Column-by-Column Quality Breakdown</h2>")
        parts.append(
            '<table class="ds-table"><thead><tr>'
            "<th>Column</th><th>Storage Type</th><th>Inferred</th><th>Valid %</th>"
            "<th>SQL NULL</th><th>Empty ''</th><th>Sentinel Anomalies</th>"
            "<th>Cast/Date Errors</th><th>Distinct</th><th>Sample Dirty Values</th>"
            "</tr></thead><tbody>"
        )
        for col in columns:
            parse_err = int(col.get("non_numeric_count") or 0) + int(col.get("invalid_date_count") or 0)
            samples = ", ".join(str(s) for s in (col.get("sample_anomalies") or [])) or "-"
            parts.append(
                "<tr>"
                f"<td><strong>{escape(str(col['name']))}</strong></td>"
                f"<td>{escape(str(col.get('dtype', '')))}</td>"
                f"<td>{escape(str(col.get('inferred_kind', '')))}</td>"
                f"<td>{escape(str(col.get('valid_pct', 0)))}%</td>"
                f"<td>{int(col.get('null_count', 0))}</td>"
                f"<td>{int(col.get('empty_count', 0))}</td>"
                f"<td>{int(col.get('anomaly_count', 0))}</td>"
                f"<td>{parse_err}</td>"
                f"<td>{int(col.get('distinct_count', 0))}</td>"
                f"<td>{escape(samples)}</td>"
                "</tr>"
            )
        parts.append("</tbody></table>")

    issues = list(getattr(analysis, "issues", []) or []) if analysis is not None else []
    if issues:
        parts.append("<h2>Identified Issues &amp; Evidence</h2>")
        parts.append(
            '<table class="ds-table"><thead><tr>'
            "<th>Severity</th><th>Issue Type</th><th>Evidence Description</th><th>SQL Query</th>"
            "</tr></thead><tbody>"
        )
        for issue in issues:
            sev = str(getattr(issue, "severity", "Medium"))
            parts.append(
                "<tr>"
                f'<td><span class="{_badge_class(sev)}">{escape(sev)}</span></td>'
                f"<td>{escape(str(getattr(issue, 'type', '')))}</td>"
                f"<td>{escape(str(getattr(issue, 'evidence_description', '')))}</td>"
                f'<td><code class="ds-sql-pre">{escape(str(getattr(issue, "evidence_query", "")))}</code></td>'
                "</tr>"
            )
        parts.append("</tbody></table>")

    recs = list(getattr(analysis, "recommendations", []) or []) if analysis is not None else []
    if recs:
        parts.append("<h2>Prioritized Remediation Steps</h2><ol>")
        for rec in recs:
            parts.append(f"<li>{escape(str(rec))}</li>")
        parts.append("</ol>")

    if investigation_results:
        executed_items = [
            ex
            for rep in investigation_results
            for ex in (getattr(rep, "tasks_executed", []) or [])
        ]
        if executed_items:
            parts.append("<h2>Executed SQL Investigations &amp; Results</h2>")
            for idx, ex in enumerate(executed_items, 1):
                parts.append(
                    f"<h3>{idx}. {escape(str(getattr(ex, 'investigation_goal', '')))} "
                    f"(rows: {int(getattr(ex, 'row_count', 0))})</h3>"
                    f"<p>{escape(str(getattr(ex, 'summary', '')))}</p>"
                    f'<pre class="ds-sql-pre">{escape(str(getattr(ex, "sql_query", "")))}</pre>'
                )
                sample = str(getattr(ex, "sample_data", "") or "").strip()
                if sample:
                    parts.append(f'<pre class="ds-sql-pre">{escape(sample[:2000])}</pre>')

    links = list(profiling_links or [])
    if links:
        parts.append("<h2>Interactive Statistical Profiling Reports</h2><ul>")
        for href in links:
            clean_name = Path(href).name
            parts.append(f'<li><a href="./{escape(clean_name, quote=True)}">{escape(clean_name)}</a></li>')
        parts.append("</ul>")

    parts.append("</section>")
    return "\n".join(parts)


def enrich_report_html(
    base_html: str,
    *,
    goal: str,
    metrics: Optional[dict[str, Any]] = None,
    charts: Optional[dict[str, str]] = None,
    analysis: Any = None,
    quality_score: Optional[float] = None,
    investigation_results: Optional[list[Any]] = None,
    profiling_results: Optional[list[Any]] = None,
    profiling_links: Optional[list[str]] = None,
) -> str:
    """Inject visual analytics, column stats, and PNG graphs into an HTML report."""
    section_html = build_visual_dashboard_section(
        goal=goal,
        metrics=metrics,
        charts=charts,
        analysis=analysis,
        quality_score=quality_score,
        investigation_results=investigation_results,
        profiling_results=profiling_results,
        profiling_links=profiling_links,
    )

    raw = str(base_html or "").strip()
    if not raw:
        combined = (
            "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"UTF-8\">"
            f"<title>DataSentinel Report — {escape(goal[:60])}</title></head>"
            f"<body>{section_html}</body></html>"
        )
    else:
        lower = raw.lower()
        body_close = lower.rfind("</body>")
        if body_close != -1:
            combined = raw[:body_close] + "\n" + section_html + "\n" + raw[body_close:]
        else:
            combined = raw + "\n" + section_html

    return sanitize_report_html(combined)

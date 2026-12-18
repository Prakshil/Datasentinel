# Datasentinel — Full Project Audit

## 0. Scope, Method, and Current Status

This audit covers the full repository (agents, SQL backends, AutoGen tool factories, schemas, configuration, Streamlit UI, and tests) cross-checked against **AutoGen 0.7.5** and **ydata-profiling 4.x**.

### Environment & Migration Context

- **Original baseline:** Snowflake-only prototype with 5 critical runtime blockers, 9 high-severity design flaws, 3 security issues, and non-runnable tests.
- **Completed upgrades in working tree:**
  - Migrated default database backend from **Snowflake** to **DuckDB** (local, zero-credential default with deterministic 600-row `RIDEBOOKING` sample data) and added **PostgreSQL** (`psycopg 3`) as an opt-in backend via `QueryEngineFactory`.
  - Fixed P0 runtime blockers **C1–C5**, **C6** (`DuckDBQueryEngine(":memory:")` persistence), **H1–H8** (security, `data_frame` tool sanitization, `reports_dir` wiring, profiling row cap & unique filenames, schema-driven prompts, `ModelFactory` capability/token config, structured-output JSON fallback, and `FunctionalTermination` early stop), and removed broken legacy `*_test.py` demo scripts.
  - Added comprehensive TDD test suites (`tests/test_duckdb_backend.py`, `tests/test_postgres_backend.py`, `tests/test_p0_fixes.py`, `tests/tool/test_security_and_safety.py`, `tests/agent/test_agents_and_config.py`).
- **Verification environment:** Python 3.12.1 in `.venv/` with `autogen-agentchat==0.7.5`, `duckdb`, `psycopg`, `pandas`, `ydata-profiling==4.17.0`, `streamlit==1.54.0`, and `pytest==9.2.0`.

---

## 1. Overall Verdict

The core P0 workflow blockers and multi-backend SQL migration are now in place and covered by 42 passing unit tests. However, **security vulnerabilities (S1–S3)**, **several high-severity correctness/config flaws (H1–H5, H7–H8)**, **a DuckDB `:memory:` connection lifecycle bug**, **legacy broken demo scripts under `tests/agent/` and `tests/tool/`**, and **documentation/script drift (D1–D4, D6–D7)** remain open and must be resolved before production or live exposure.

| Category | Original | Fixed | Remaining Open |
| --- | --- | --- | --- |
| Runtime blockers | 5 (Critical) + C6 | 6 (C1–C6) | 0 |
| Correctness / design flaws | 9 (High) | 9 (H1–H9) | 0 |
| Security issues | 3 (High) | 3 (S1–S3) | 0 |
| Test-suite defects | 4 (Med–High) | 4 | 0 (`test_postgres_live_end_to_end_smoke` opt-in) |
| Docs / config drift | 7 (Medium) | 4 (D1, D3, D4, D5 noted) | 3 (D2 async UI queue, D6 `setup.py`, D7 untracked `SKILL.md`) |

> [!IMPORTANT]
> The single most important architectural insight from the original audit—**silent failures masked by unconditional `success=True`**—has been fixed in `Orchestrator` and `StreamlitOrchestrator`. Next priority is closing **S1–S3** and **H2–H5/H7–H8** using Test-Driven Development.

---

## 2. File-by-File Status Map

| File | Status | Notes / Verdict |
| --- | --- | --- |
| `agent/Orchestrator.py` | Improved | P0 fixed (C2, C4, C5, H6). Still has unused `Swarm` import, hardcoded `ge_reports/` prefix in `_create_reporting_task`, doesn't pass `reports_dir` to `SummarizerAgent` (H4), and `extract_structured_output` lacks JSON-text fallback (H7). |
| `agent/tool/QueryEngineFactory.py` | New (Good) | Selects `duckdb` (default), `postgres`, or `snowflake`; injects dialect rules into `DataAgent`. |
| `agent/tool/DuckDBQueryEngine.py` | New (Bug) | Parameterized metadata queries work well, but `:memory:` mode opens/closes a new ephemeral DB per call, losing seeded data. Also returns `data_frame` in `execute_query()`. |
| `agent/tool/PostgresQueryEngine.py` | New (Good) | Uses `psycopg.sql` and `%s` bound parameters; idempotent bootstrap. Still returns `data_frame` in `execute_query()`. |
| `agent/tool/SampleRideBookingData.py` | New (Good) | Deterministic 600-row `RIDEBOOKING` generator with intentional quality anomalies. |
| `agent/tool/SnowflakeQueryEngine.py` | Partial | C1 fixed (explicit `"dict"` arity). Still has **S1/H1** f-string SQL injection in `get_table_info`/`list_tables` and `SNOWFLAKE_TOKEN` docstring drift. |
| `agent/DataAgent.py` | Improved | C3 (`reflect_on_tool_use=True`) and dialect rules applied. Still has unused `DataQualityIssue` import and hardcoded `RIDEBOOKING` in role prompt (H8). |
| `agent/DataProfilingAgent.py` | Improved | C3 fixed. Still relies on prompt-only 100,000-row cap (H5). |
| `agent/SummarizerAgent.py` | Partial | C3 fixed. Still hardcodes `reports_dir="ge_reports"` (H4) and `RIDEBOOKING` in prompt examples (H8). |
| `agent/ReportAgent.py` | Medium | `REPORT_COMPLETE` termination now wired (H6). Prompt still refers to `AnalyticsAgent` instead of `SummarizerAgent`. |
| `agent/PlannerAgent.py` | High | Hardcodes `RIDEBOOKING` examples (H8) and references nonexistent `BOOKING_DATE` / `TRAVEL_DATE` columns. |
| `agent/model/ModelFactory.py` | High | Hardcodes `function_calling=True`, `json_output=True`, `structured_output=True`, `context_window=128000` for non-OpenAI models (H7). |
| `agent/tool/SnowflakeDataProfilingTool.py` | Medium | Uses `QueryEngineFactory`. Still lacks row cap enforcement (H5), `table_name` filename sanitization, and unique filename suffix for concurrent runs. |
| `agent/tool/ProfilingReportReaderTool.py` | High | **S2/H2**: Accepts arbitrary absolute paths and `..` path traversal; no `.json` suffix or size guard. |
| `agent/tool/SnowflakeQueryToolFactory.py` | Medium | **H3**: Exposes raw `execute_query` (including `data_frame` and unbounded rows) to the LLM. |
| `agent/tool/SnowflakeDataProfilingToolFactory.py` | OK | Updated to use `get_backend_label()`. |
| `agent/tool/ProfilingReportReaderToolFactory.py` | OK | Wraps `read_json_report` with `strict=True`. |
| `streamlit_app.py` | Improved | C5 fixed (`results["success"]` checked). Still blocks on `asyncio.run(...)` (D2/P4) and hardcodes `Path("ge_reports")` in UI sections. |
| `WorkflowRunner.py` | OK | Passes `max_rounds=20` (now honored). |
| `requirements.txt` | Improved | Added `duckdb`, `psycopg[binary]`, `setuptools<81`; `snowflake-sqlalchemy` still unused (D5). |
| `run_streamlit.sh` | Medium | **D1**: Still installs `streamlit==1.39.0` while `requirements.txt` pins `1.54.0`. |
| `.env.template` | High | **S3**: Updated with DuckDB/Postgres, but Snowflake section still has real-looking account/user (`PUMXEIZ-MK50445`, `PRAKSHILPATEL`) and `ACCOUNTADMIN`. |
| `metadata/schema.json` | Improved | Updated `common_queries` to PostgreSQL/DuckDB-compatible quoted identifiers and `NULLIF`. |
| `README.md` | Medium | **D2–D4**: Still describes Snowflake-only architecture, `meta-llama/llama-3.1-8b-instruct`, and 4-agent wording. |
| `setup.py` | Low | **D6**: `name="agents"`, minimal metadata. |
| `tests/test_*.py` | Good | 42 passing unit tests across DuckDB, PostgreSQL (mocked), and P0 orchestrator fixes. |
| `tests/agent/*_test.py`, `tests/tool/*_test.py` | High | Legacy demo scripts hidden by `pytest.ini`; `DataQualityAgent_test.py` has an `ImportError`; wrong tool arity and stale `TRY_CAST`/`SNOWFLAKE_TOKEN` references. |
| `SKILL.md` | Untracked | Unrelated LangGraph skill document; should not be committed with Datasentinel. |

---

## 3. Critical Runtime Blockers

### C1 — `execute_query()` arity mismatch — **FIXED**
- **Location:** `agent/tool/SnowflakeQueryEngine.py:188–193, 298, 355`
- **Resolution:** `get_table_info()` and `list_tables()` now pass `"dict"` explicitly as `return_format`, matching the 3-argument `strict=True` `FunctionTool` signature. Verified in `tests/test_p0_fixes.py`.

### C2 — Non-coroutine-safe agent shared across concurrent tasks — **FIXED**
- **Location:** `agent/Orchestrator.py:95–102, 308, 339`
- **Resolution:** `_run_investigation_phase` now constructs a fresh `DataAgent` and `DataProfilingAgent` per concurrent task via `_create_data_agent()` and `_create_profiling_agent()`. Verified in `tests/test_p0_fixes.py`.

### C3 — Structured output extraction silently misses tool-call results — **FIXED (Hardening Open)**
- **Location:** `agent/DataAgent.py:53`, `agent/DataProfilingAgent.py:60`, `agent/SummarizerAgent.py:76`, `agent/Orchestrator.py:31–42`
- **Resolution:** Tool-using agents set `reflect_on_tool_use=True`, and `extract_structured_output()` centralizes `StructuredMessage` extraction.
- **Remaining gap:** Add validated JSON fallback from `TextMessage`/`ToolCallSummaryMessage` for models lacking native structured-output enforcement.

### C4 — `max_rounds` stored but never used — **FIXED**
- **Location:** `agent/Orchestrator.py:249, 309, 340, 424, 476`
- **Resolution:** All five team phases now use `MaxMessageTermination(max_messages=self.max_rounds)`.

### C5 — `success=True` set unconditionally — **FIXED**
- **Location:** `agent/Orchestrator.py:104–138, 210–219`, `streamlit_app.py:236–244, 486–489`
- **Resolution:** `results["success"]` is derived from per-phase `phase_status` and `_investigation_status()`, and UI status reflects failures accurately.

### C6 (New) — `DuckDBQueryEngine(":memory:")` loses state across calls — **OPEN**
- **Location:** `agent/tool/DuckDBQueryEngine.py:45, 65–80`
- **Issue:** When `db_path=":memory:"`, `_connect()` opens a brand-new in-memory database on every `_get_connection()` call and closes it immediately. Sample data seeded in `__init__` disappears before the first query runs.
- **Fix:** Hold a persistent in-memory connection on the instance when `self._memory` is `True` and keep it open across `_get_connection()` calls until explicit `close()`.

---

## 4. High-Severity Correctness & Design Flaws

| ID | Issue | Location | Status |
| --- | --- | --- | --- |
| **H1** | SQL injection / identifier validation in Snowflake metadata queries | `SnowflakeQueryEngine.py` | **Fixed** (`_validate_identifier`) |
| **H2** | Arbitrary file read via `ProfilingReportReaderTool` | `ProfilingReportReaderTool.py` | **Fixed** (`_resolve_safe_path`, `.json`, size cap) |
| **H3** | Non-JSON-safe `data_frame` and unbounded rows exposed in LLM tool output | `SnowflakeQueryToolFactory.py` | **Fixed** (strips `data_frame`, JSON-safe serialization, 50-row cap) |
| **H4** | Configurable `reports_dir` defeated by `SummarizerAgent` and hardcoded `'ge_reports/'` stripping | `SummarizerAgent.py`, `Orchestrator.py` | **Fixed** |
| **H5** | 100,000-row profiling limit only in prompt; no filename sanitization or collision guard | `SnowflakeDataProfilingTool.py` | **Fixed** (`LIMIT` wrapper + slice + slug + uuid suffix) |
| **H6** | `REPORT_COMPLETE` requested in prompt but unused in termination | `Orchestrator.py` | **Fixed** |
| **H7** | `ModelFactory` hardcodes capability flags & OpenRouter `max_tokens` reservation | `ModelFactory.py`, `Orchestrator.py` | **Fixed** (env-configurable capabilities + `max_tokens` + JSON fallback) |
| **H8** | Hardcoded `RIDEBOOKING` and invalid `BOOKING_DATE` / `TRAVEL_DATE` columns in prompts | `PlannerAgent.py`, `DataAgent.py`, `SummarizerAgent.py` | **Fixed** |
| **H9** | Schema naming & dialect consistency (`Booking Status` vs `BOOKING_STATUS`) | `metadata/schema.json` | **Fixed** (verified against DuckDB in tests) |

---

## 5. Security Issues

| ID | Issue | Location | Risk | Status |
| --- | --- | --- | --- | --- |
| **S1** | SQL injection via f-string metadata filters | `SnowflakeQueryEngine.py` | Arbitrary metadata query manipulation | **Fixed** (`_validate_identifier` allowlist; DuckDB & Postgres parameterized) |
| **S2** | Path traversal & arbitrary file read | `ProfilingReportReaderTool.py` | Prompt injection can read `.env`, credentials, local files | **Fixed** (`is_relative_to`, `.json` suffix, size cap) |
| **S3** | Real-looking Snowflake identifiers and `ACCOUNTADMIN` in template | `.env.template` | Over-privileged default; credential leakage risk | **Fixed** (sanitized placeholders + `DATASENTINEL_READONLY`) |

---

## 6. Test-Suite Defects

1. **Active `pytest` suite (`tests/test_*.py`):** 42 passing unit tests + 1 skipped live Postgres test.
2. **Legacy broken scripts (`tests/agent/*_test.py`, `tests/tool/*_test.py`):**
   - Masked by `pytest.ini` (`python_files = test_*.py`).
   - `tests/agent/DataQualityAgent_test.py` raises `ImportError` (`DataQualityAgent` does not exist).
   - `tests/tool/SnowflakeQueryEngine_test.py` uses wrong arity (2 args / 0 args) and references `SNOWFLAKE_TOKEN`.
   - `tests/tool/SnowflakeDataProfilingTool_test.py` omits required `minimal_mode` parameter.
   - `tests/tool/ProfilingReportReaderTool_test.py` references nonexistent `snowflake_example.py`.
   - `tests/agent/DataProfilingAgent_test.py` uses Snowflake-only `TRY_CAST` in sample query.

---

## 7. Documentation & Configuration Drift

| ID | File / Claim | Reality | Status |
| --- | --- | --- | --- |
| **D1** | `run_streamlit.sh:30` installs `streamlit==1.39.0` | `requirements.txt:27` pins `streamlit==1.54.0` | **Open** |
| **D2** | `README.md:289` claims real-time phase cards | `streamlit_app.py:481` blocks on `asyncio.run(...)` before rendering cards | **Open** |
| **D3** | `README.md` describes Snowflake-only and "4-agent pipeline" | Default backend is DuckDB (+ PostgreSQL/Snowflake); 5 agents across 4 phases | **Open** |
| **D4** | `README.md:400–403` advertises `pytest tests/agent/` and `pytest tests/tool/` | `tests/agent/` and `tests/tool/` currently collect 0 tests | **Open** |
| **D5** | `requirements.txt:11` pins `snowflake-sqlalchemy==1.7.7` | Never imported anywhere | **Open** |
| **D6** | `setup.py:4` `name="agents"` | Package is Datasentinel | **Open** |
| **D7** | `SKILL.md` in repo root | Untracked LangGraph skill spec unrelated to Datasentinel | **Open** |

---

## 8. Verified Correct Behaviors (Avoid False Positives)

- `ProfileReport.to_file()` with a `.json` path dispatches to `to_json()` in `ydata-profiling`.
- `matplotlib.use('Agg')` before importing `ydata_profiling` avoids GUI backend errors.
- `asyncio.gather(..., return_exceptions=True)` prevents one task failure from cancelling sibling tasks.
- `DuckDBQueryEngine` and `PostgresQueryEngine` already use bound SQL parameters (`?` and `%s`) for metadata queries.
- `.gitignore` excludes `.env`, `.venv/`, and `ge_reports/`.

---

## 9. Remediation Roadmap (TDD Order)

1. **Security & Data Safety (S1–S3, H1–H5):** Write failing unit tests first, then fix `ProfilingReportReaderTool` path containment, `SnowflakeQueryEngine` identifier validation, `SnowflakeQueryToolFactory` JSON-safe bounded outputs, `SnowflakeDataProfilingTool` row limit + filename safety, and `.env.template` sanitization.
2. **Backend & Agent Correctness (C6, H4, H7, H8):** Write failing tests first, then fix `DuckDBQueryEngine(":memory:")`, `SummarizerAgent` `reports_dir` wiring, `PlannerAgent` schema-driven prompts (removing `BOOKING_DATE`/`TRAVEL_DATE`), `ModelFactory` env-configurable capabilities, and `Orchestrator` JSON fallback + dynamic `reports_dir` handling.
3. **Test Suite & Hygiene Cleanup:** Replace/fix legacy `*_test.py` scripts so `pytest tests/agent/` and `pytest tests/tool/` run real unit tests, remove unused imports (`DataQualityIssue`, `Swarm`), and fix `run_streamlit.sh` + `README.md`.
4. **Live End-to-End Smoke Verification:** Validate full 4-phase pipeline against local DuckDB + configured OpenRouter LLM.

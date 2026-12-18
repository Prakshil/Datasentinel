# Datasentinel — Full Project Audit

## 0. Scope, Method, and Current Status

This audit covers the full repository (agents, SQL backends, AutoGen tool factories, schemas, configuration, Streamlit UI, packaging, and tests) cross-checked against **AutoGen 0.7.5** and **ydata-profiling 4.x**.

### Environment & Migration Context

- **Original baseline:** Snowflake-only prototype with 5 critical runtime blockers, 9 high-severity design flaws, 3 security issues, and non-runnable tests.
- **Completed upgrades in working tree:**
  - Migrated default database backend from **Snowflake** to **DuckDB** (local, zero-credential default with deterministic 600-row `RIDEBOOKING` sample data) and added **PostgreSQL** (`psycopg 3`) as an opt-in backend via `QueryEngineFactory`.
  - Fixed P0 runtime blockers **C1–C5**, **C6** (`DuckDBQueryEngine(":memory:")` persistence), **H1–H9** (security, `data_frame` tool sanitization, `reports_dir` wiring, profiling row cap & unique filenames, schema-driven prompts, `ModelFactory` capability/token config, structured-output JSON fallback, and `FunctionalTermination` early stop), and removed broken legacy demo scripts.
  - Resolved packaging and documentation drift **D1, D3, D4, D5, D6** (`run_streamlit.sh`, `README.md`, runnable `tests/agent/` and `tests/tool/` suites, `requirements.txt`, `setup.py`, and `.gitignore`).
  - Added TDD test suites (`tests/test_duckdb_backend.py`, `tests/test_postgres_backend.py`, `tests/test_p0_fixes.py`, `tests/test_e2e_workflow.py`, `tests/test_packaging_hygiene.py`, `tests/tool/test_security_and_safety.py`, `tests/agent/test_agents_and_config.py`).
- **Verification environment:** Python 3.12.1 in `.venv/` with `autogen-agentchat==0.7.5`, `duckdb`, `psycopg`, `pandas`, `ydata-profiling==4.17.0`, `streamlit==1.54.0`, and `pytest==9.2.0`.

---

## 1. Overall Verdict

All critical runtime blockers (**C1–C6**), high-severity correctness/design flaws (**H1–H9**), security vulnerabilities (**S1–S3**), test-suite defects, packaging/CLI drift (**D1–D6**), and Phases 2–5 platform upgrades (config/schema introspection, CI/linting/typechecking, observability/resilience, async Streamlit UI, multi-table checks, DuckDB quality history, alerting, scheduled monitoring, and guarded remediation) are complete and covered by automated unit, security, and E2E tests (`155 passed, 1 skipped` opt-in live Postgres smoke test).

| Category | Original | Fixed | Remaining Open |
| --- | --- | --- | --- |
| Runtime blockers | 5 (Critical) + C6 | 6 (C1–C6) | 0 |
| Correctness / design flaws | 9 (High) | 9 (H1–H9) | 0 |
| Security issues | 3 (High) | 3 (S1–S3) | 0 |
| Test-suite defects | 4 (Med–High) | 4 | 0 (`test_postgres_live_end_to_end_smoke` opt-in) |
| Docs / config drift | 7 (Medium) | 6 (D1–D6) | 1 (D7 untracked workspace note) |

> [!IMPORTANT]
> The single most important architectural insight from the original audit—**silent failures masked by unconditional `success=True`**—is fixed in `Orchestrator` and `StreamlitOrchestrator`, and all security (**S1–S3**), backend concurrency/lifecycle (**C6**), 4-phase E2E workflow recovery, CI gates, observability, resilience, multi-table history, alerting, and guarded remediation are verified by `pytest`, `ruff`, and `mypy`.

---

## 2. File-by-File Status Map

| File | Status | Notes / Verdict |
| --- | --- | --- |
| `agent/Orchestrator.py` | Fixed | C2, C4, C5, H4, H6, H7 fixed (`reports_dir` wired to `SummarizerAgent` and reporting task; `extract_structured_output` JSON fallback; `FunctionalTermination` on `REPORT_COMPLETE`). |
| `agent/tool/QueryEngineFactory.py` | Good | Selects `duckdb` (default), `postgres`, or `snowflake`; injects dialect rules into `DataAgent`. |
| `agent/tool/DuckDBQueryEngine.py` | Fixed | C6 fixed: `:memory:` mode retains a persistent connection until `close()`. Parameterized metadata queries. |
| `agent/tool/PostgresQueryEngine.py` | Good | Uses `psycopg.sql` and `%s` bound parameters; idempotent bootstrap. |
| `agent/tool/SampleRideBookingData.py` | Good | Deterministic 600-row `RIDEBOOKING` generator with intentional quality anomalies. |
| `agent/tool/SnowflakeQueryEngine.py` | Fixed | C1 & S1/H1 fixed (`_validate_identifier` allowlist and explicit `"dict"` arity). |
| `agent/DataAgent.py` | Fixed | C3 (`reflect_on_tool_use=True`), dialect rules, and schema-driven prompts (H8) applied. |
| `agent/DataProfilingAgent.py` | Fixed | C3 fixed; delegates row cap and safe filenames to `SnowflakeDataProfilingTool` (H5). |
| `agent/SummarizerAgent.py` | Fixed | C3, H4 (`reports_dir` configurable), and H8 (schema-driven prompts) fixed. |
| `agent/ReportAgent.py` | Good | `REPORT_COMPLETE` termination wired (H6). |
| `agent/PlannerAgent.py` | Fixed | H8 fixed: schema-driven prompts without nonexistent `BOOKING_DATE`/`TRAVEL_DATE` columns. |
| `agent/model/ModelFactory.py` | Fixed | H7 fixed: env-configurable capability flags and OpenRouter `max_tokens`. |
| `agent/tool/SnowflakeDataProfilingTool.py` | Fixed | H5 fixed: `LIMIT` row-cap wrapper, dataframe slice, sanitized `table_name` slug, and unique filename suffix. |
| `agent/tool/ProfilingReportReaderTool.py` | Fixed | S2/H2 fixed: `_resolve_safe_path` containment, `.json` suffix check, and byte-size cap. |
| `agent/tool/SnowflakeQueryToolFactory.py` | Fixed | H3 fixed: strips `data_frame`, JSON-safe serialization, and 50-row cap. |
| `agent/tool/SnowflakeDataProfilingToolFactory.py` | OK | Updated to use `get_backend_label()`. |
| `agent/tool/ProfilingReportReaderToolFactory.py` | OK | Wraps `read_json_report` with `strict=True`. |
| `streamlit_app.py` | Fixed | C5 and D2 fixed (`WorkflowRunnerThread` + queue progress streaming, Cancel, Historical Trends, and Guarded Remediation panel). |
| `WorkflowRunner.py` | Improved | Supports CLI flags (`--backend`, `--target-table`, `--once`, `--schedule-interval-seconds`, `--max-iterations`, `--alert`, `--quiet`, `--json-output`). |
| `requirements.txt` | Fixed | D5 fixed: added `duckdb`, `psycopg[binary]`, `setuptools<81`; removed unused `snowflake-sqlalchemy`. |
| `run_streamlit.sh` | Fixed | D1 fixed: delegates dependency installation to `pip install -r requirements.txt`. |
| `.env.template` | Fixed | S3 fixed: sanitized Snowflake placeholders and `DATASENTINEL_READONLY` default role. |
| `metadata/schema.json` | Fixed | H9 fixed: PostgreSQL/DuckDB-compatible quoted identifiers and `NULLIF`; verified in tests. |
| `README.md` | Improved | D3 & D4 fixed (DuckDB/PostgreSQL/Snowflake, 5 agents, runnable `pytest` paths). D2 UI phrasing remains open. |
| `setup.py` | Fixed | D6 fixed: `name="datasentinel"`, `version="2.1.0"`, `description`, `python_requires=">=3.10"`, `install_requires`. |
| `.gitignore` | Fixed | Excludes `.env`, `.venv/`, `ge_reports/`, `agents.egg-info`, and `datasentinel.egg-info/`. |
| `tests/` suites | Good | All active `test_*.py` suites (`tests/test_*.py`, `tests/test_e2e_workflow.py`, `tests/agent/test_agents_and_config.py`, `tests/tool/test_security_and_safety.py`, `tests/test_packaging_hygiene.py`) run cleanly under `pytest`. |
| `SKILL.md` | Untracked (D7) | Unrelated LangGraph skill document; kept untracked and excluded from commits. |

---

## 3. Critical Runtime Blockers

### C1 — `execute_query()` arity mismatch — **FIXED**
- **Location:** `agent/tool/SnowflakeQueryEngine.py`
- **Resolution:** `get_table_info()` and `list_tables()` pass `"dict"` explicitly as `return_format`, matching the 3-argument `strict=True` `FunctionTool` signature. Verified in `tests/test_p0_fixes.py`.

### C2 — Non-coroutine-safe agent shared across concurrent tasks — **FIXED**
- **Location:** `agent/Orchestrator.py`
- **Resolution:** `_run_investigation_phase` constructs a fresh `DataAgent` and `DataProfilingAgent` per concurrent task via `_create_data_agent()` and `_create_profiling_agent()`. Verified in `tests/test_p0_fixes.py`.

### C3 — Structured output extraction silently misses tool-call results — **FIXED**
- **Location:** `agent/DataAgent.py`, `agent/DataProfilingAgent.py`, `agent/SummarizerAgent.py`, `agent/Orchestrator.py`
- **Resolution:** Tool-using agents set `reflect_on_tool_use=True`, and `extract_structured_output()` centralizes `StructuredMessage` extraction with validated JSON fallback from `TextMessage`/`ToolCallSummaryMessage` (verified in `tests/agent/test_agents_and_config.py`).

### C4 — `max_rounds` stored but never used — **FIXED**
- **Location:** `agent/Orchestrator.py`
- **Resolution:** All five team phases use `MaxMessageTermination(max_messages=self.max_rounds)`.

### C5 — `success=True` set unconditionally — **FIXED**
- **Location:** `agent/Orchestrator.py`, `streamlit_app.py`
- **Resolution:** `results["success"]` is derived from per-phase `phase_status` and `_investigation_status()`, and UI status reflects failures accurately.

### C6 — `DuckDBQueryEngine(":memory:")` loses state across calls — **FIXED**
- **Location:** `agent/tool/DuckDBQueryEngine.py`
- **Resolution:** When `db_path=":memory:"`, `self._memory_connection` holds a persistent in-memory DuckDB connection across `_get_connection()` calls until explicit `close()`. Verified in `tests/agent/test_agents_and_config.py`.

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

## 6. Test-Suite Status

All legacy broken demo scripts under `tests/agent/` and `tests/tool/` have been removed and replaced with runnable `pytest` test modules matching `pytest.ini` (`python_files = test_*.py`):

1. `tests/test_duckdb_backend.py` — DuckDB bootstrapping, concurrency locking, custom tables, queries, factory routing, and profiling integration.
2. `tests/test_postgres_backend.py` — PostgreSQL DSN parsing, schema validation, rollback/close guards, query execution (mocked) + opt-in live smoke test (`POSTGRES_INTEGRATION=1`).
3. `tests/test_p0_fixes.py` — P0 orchestrator, tool arity, concurrency, termination, and status checks.
4. `tests/test_e2e_workflow.py` — Full 4-phase E2E `Orchestrator`/`WorkflowRunner` tests against real DuckDB + `ydata-profiling` and Phase 4 HTML/JSON recovery.
5. `tests/test_packaging_hygiene.py` — Packaging metadata (`setup.py`), dependency hygiene (`requirements.txt`), `.gitignore`, and `audit.md` consistency.
6. `tests/agent/test_agents_and_config.py` — DuckDB `:memory:` lifecycle, schema alignment, `reports_dir`, schema-driven prompts, `ModelFactory`, JSON fallback, and `run_streamlit.sh`.
7. `tests/tool/test_security_and_safety.py` — Path containment, SQL identifier validation, tool output sanitization, profiling row caps, and `.env.template` hygiene.
8. `tests/test_cli_and_ci.py` & `tests/test_snowflake_mock_paths.py` — CLI flags, exit codes, ruff/mypy/CI YAML checks, secret-scan guard, and mocked Snowflake adapter paths.
9. `tests/test_observability_and_resilience.py`, `tests/test_orchestrator_events_and_cancel.py`, & `tests/test_streamlit_async_ui.py` — JSON logging, contextvars isolation, jittered retries, progress callbacks, cancellation, per-run bundles, artifact pruning, and async Streamlit UI runner.
10. `tests/test_multi_table_checks.py`, `tests/test_history_and_trends.py`, `tests/test_alerts_and_scheduler.py`, & `tests/test_remediation.py` — Multi-table introspection, DuckDB quality score/trends, webhook/SMTP alerting, scheduled loop CLI flags, and human-approved remediation guardrails.

---

## 7. Documentation & Configuration Drift

| ID | File / Claim | Reality | Status |
| --- | --- | --- | --- |
| **D1** | `run_streamlit.sh:30` installs `streamlit==1.39.0` | `run_streamlit.sh:30` now runs `pip install -r requirements.txt` (`streamlit==1.54.0`) | **Fixed** |
| **D2** | `README.md:296` claims real-time phase cards | `streamlit_app.py` now streams live progress events via `WorkflowRunnerThread` + queue draining (with sync fallback for patched tests) | **Fixed** |
| **D3** | `README.md` describes Snowflake-only and "4-agent pipeline" | Updated for DuckDB default (+ PostgreSQL/Snowflake) and 5 agents across 4 phases | **Fixed** |
| **D4** | `README.md:400–411` advertises `pytest tests/agent/` and `pytest tests/tool/` | `tests/agent/test_agents_and_config.py` and `tests/tool/test_security_and_safety.py` now execute under `pytest` | **Fixed** |
| **D5** | `requirements.txt:11` pins unused `snowflake-sqlalchemy==1.7.7` | Removed unused `snowflake-sqlalchemy==1.7.7` from `requirements.txt` | **Fixed** |
| **D6** | `setup.py:4` `name="agents"`, minimal metadata | Updated to `name="datasentinel"`, `version="2.1.0"`, `description`, `python_requires=">=3.10"`, `install_requires` | **Fixed** |
| **D7** | `SKILL.md` in repo root | Untracked LangGraph skill spec unrelated to Datasentinel; kept untracked and excluded from commits | **Open** (intentionally untracked) |

---

## 8. Verified Correct Behaviors (Avoid False Positives)

- `ProfileReport.to_file()` with a `.json` path dispatches to `to_json()` in `ydata-profiling`.
- `matplotlib.use('Agg')` before importing `ydata_profiling` avoids GUI backend errors.
- `asyncio.gather(..., return_exceptions=True)` prevents one task failure from cancelling sibling tasks.
- `DuckDBQueryEngine` and `PostgresQueryEngine` already use bound SQL parameters (`?` and `%s`) for metadata queries.
- `.gitignore` excludes `.env`, `.venv/`, `ge_reports/`, `data/`, `agents.egg-info`, and `datasentinel.egg-info/`.

---

## 9. Remediation Roadmap & Remaining Work

1. **Completed — Security & Data Safety (S1–S3, H1–H5):** Verified via `tests/tool/test_security_and_safety.py`.
2. **Completed — Backend & Agent Correctness (C1–C6, H4, H6–H9):** Verified via `tests/test_p0_fixes.py`, `tests/test_duckdb_backend.py`, `tests/test_postgres_backend.py`, and `tests/agent/test_agents_and_config.py`.
3. **Completed — Packaging, Test Suite & Hygiene Cleanup (D1, D3–D6):** Legacy demo scripts removed; `setup.py`, `requirements.txt`, `.gitignore`, `run_streamlit.sh`, `README.md`, and `audit.md` synced and verified via `tests/test_packaging_hygiene.py`.
4. **Completed — E2E Workflow & Concurrency Hardening:** Full 4-phase `Orchestrator`/`WorkflowRunner` E2E flow, Phase 4 report recovery, and DuckDB/PostgreSQL/Snowflake concurrency & error-handling guards verified via `tests/test_e2e_workflow.py`, `tests/test_duckdb_backend.py`, and `tests/test_postgres_backend.py`.
5. **Completed — Phase 2 Architecture, Config & Schema Introspection:** Centralized `Settings` (`agent/config.py`), live `INFORMATION_SCHEMA` introspection with static annotation merge (`agent/schema.py`), dependency injection across `Orchestrator`/agents/tool factories, versioned `agent/prompts/` templates, and HTML report XSS sanitization (`agent/html_sanitizer.py`), verified via `tests/test_phase2_architecture.py`.
6. **Completed — Phase 3 Tooling, CI & CLI Gates:** Added `pyproject.toml` (`ruff`, `mypy`, `pytest`), `requirements-dev.txt`, `requirements.lock`, `.github/workflows/ci.yml`, `WorkflowRunner.py` CLI flags (`--backend`, `--target-table`, `--quiet`, `--json-output`), and mocked Snowflake tests.
7. **Completed — Phase 4 Observability, Resilience, Run Bundles & Async UI:** Added `agent/observability.py` (JSON logging, `contextvars`, `prune_old_runs`), `agent/resilience.py` (timeouts, jittered retries, cooperative cancellation), per-run `<reports_dir>/runs/<run_id>/` bundles, background `WorkflowRunnerThread` + queue UI, and hardened non-root `Dockerfile`.
8. **Completed — Phase 5 Multi-Table, Quality History, Alerts, Scheduler & Guarded Remediation:** Added multi-table `load_effective_schema` + relational prompts, DuckDB `QualityHistoryStore` (`agent/history.py`) + UI trends, Slack/webhook + SMTP `AlertDispatcher` (`agent/alerts.py`), `ScheduledMonitor` (`agent/scheduler.py`) with CLI `--once`/`--schedule-interval-seconds`/`--alert`, and `RemediationManager` (`agent/remediation.py`) with disabled-by-default guardrails, confirmation tokens, DDL blocks, and audit logging.
6. **Remaining — Workspace & UX Polish (D2, D7) and CI/Observability (P3–P5):** Keep `SKILL.md` (**D7**) untracked; optionally replace blocking `asyncio.run(...)` in `streamlit_app.py` with incremental progress updates (**D2**) and add GitHub Actions CI + structured logging (`run_id`).

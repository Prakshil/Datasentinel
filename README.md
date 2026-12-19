# 🛡️ DataSentinel — Multi-Agent Data Quality Analysis Platform

> **Automatically detect, profile, and report data quality issues across DuckDB, PostgreSQL, or Snowflake using a coordinated team of 5 AI agents.**

---

## 🌍 The Real-World Problem This Solves

### The Scenario: A Ride-Hailing Company's Data Nightmare

Imagine you're a **data engineer or analytics lead at a ride-hailing company** — similar to Uber or Ola. Your company processes hundreds of thousands of ride bookings every day. These bookings feed into:

- 📊 **Business dashboards** that the leadership team checks every morning
- 💰 **Revenue calculations** for driver payouts and financial reporting
- 📉 **Cancellation analytics** that operations teams use to improve driver efficiency
- 🤖 **Machine learning models** that predict demand and set pricing

One day, a suspicious pattern surfaces: the **average booking value drops by 18%** overnight, even though ride volume hasn't changed. The finance team is panicking. Is it a pricing bug? Is something wrong with the data?

After hours of manual investigation, someone discovers the root causes:

1. **~12% of `BOOKING_VALUE` records contain the literal string `"null"` instead of a proper SQL `NULL`** — causing aggregate functions to silently exclude them or treat them incorrectly.
2. **Duplicate `BOOKING_ID` entries exist** from a batch-import script that ran twice.
3. **Some `RIDE_DISTANCE` values are zero or negative** — flagged bookings where GPS tracking failed.
4. **Cancellations are being logged with inconsistent status strings** — `"Cancelled by Customer"` vs `"Cancelled By Customer"` — causing double-counting in dashboards.

These issues had been silently corrupting the data for **weeks** before they were caught.

### Why Traditional Approaches Fail

- **Manual SQL audits** are time-consuming and require deep schema knowledge.
- **Static data quality rules** (like Great Expectations) need to be configured per-column, per-table — a massive setup burden.
- **One-size-fits-all profiling tools** generate reports but don't interpret the results or tell you *what to fix first*.
- **No automated link exists** between "running a quality check" → "understanding what it found" → "generating a clear report for stakeholders."

### DataSentinel's Answer

**DataSentinel** automates the entire data quality investigation lifecycle using a **multi-agent AI system** built on Microsoft AutoGen. You describe your concern in plain English — e.g., _"Check for data quality issues in the RIDEBOOKING table"_ — and five coordinated AI agents handle everything:

| Step | Agent | What It Does |
|------|-------|--------------|
| 1 | **PlannerAgent** | Inspects live DB schema (via `INFORMATION_SCHEMA` + optional `metadata/schema.json`) and creates SQL + profiling tasks |
| 2 | **DataAgent** | Executes targeted SQL queries on DuckDB, PostgreSQL, or Snowflake to find nulls, duplicates, anomalies, or cross-table orphan keys |
| 3 | **DataProfilingAgent** | Runs `ydata-profiling` on bounded query results to generate statistical distributions |
| 4 | **SummarizerAgent** | Correlates all findings, classifies issues by severity, scores quality (0–100), and writes recommendations |
| 5 | **ReportAgent** | Produces a sanitized, browser-viewable HTML report with tabs and KPI metrics |

The result: **in minutes instead of hours**, you get a complete, structured data quality audit — ready to share with your team.

---

## ✨ Features

- **🧠 Goal-Driven Analysis** — Describe data quality concerns in natural language; agents determine the SQL to run.
- **🔎 Live Schema Introspection & Multi-Table Support** — Automatically discovers columns from DuckDB/PostgreSQL/Snowflake (`SCHEMA_INTROSPECTION=true`) and optionally scans multiple tables (`MULTI_TABLE_ENABLED=true`) for cross-table referential integrity checks.
- **⚡ Parallel Execution** — Query tasks and profiling tasks run concurrently via `asyncio.gather` for maximum speed.
- **📊 Statistical Profiling** — Full `ydata-profiling` reports with histograms, correlation matrices, and missing value heatmaps.
- **🔍 Structured Findings & Quality Scoring** — Classifies issues by severity (`Critical`, `High`, `Medium`, `Low`), computes a 0–100 quality score, and persists run trends in DuckDB (`agent/history.py`).
- **📄 Sanitized HTML Reports & Per-Run Bundles** — Generates XSS-sanitized HTML reports plus per-run bundles under `ge_reports/runs/<run_id>/`.
- **🌐 Live Async Streamlit UI** — Background thread execution with real-time phase cards, cooperative **Cancel**, historical **Quality Trends**, and a **Guarded Remediation** preview/approval panel.
- **🔔 Alerting & Scheduled Monitoring** — CLI `--once`, `--schedule-interval-seconds`, and `--alert` flags with Slack/webhook and TLS SMTP notifications (`agent/alerts.py`, `agent/scheduler.py`).
- **🛡️ Guarded SQL Remediation** — Preview affected rows safely with `SELECT`; DML execution is disabled by default (`ALLOW_REMEDIATION_EXECUTION=false`), requires `approved_by` + `confirmation_token`, blocks `DROP`/`TRUNCATE`/`ALTER`, and records an audit trail.
- **🩺 Observability & Resilience** — Structured JSON or text logging with `contextvars` (`run_id`/`phase`), per-attempt LLM timeouts, jittered exponential-backoff retries, and run artifact retention pruning.
- **🔌 Flexible LLM & SQL Backends** — Works with OpenAI, OpenRouter, or local Ollama (`ModelFactory`), and connects to **DuckDB** (default, auto-seeded `RIDEBOOKING`), **PostgreSQL**, or **Snowflake**.

---

## 🏗️ System Architecture

```
┌──────────────────────────────────────────────────────┐
│                  Streamlit Web UI                     │
│        (streamlit_app.py + real-time logging)         │
└─────────────────────┬────────────────────────────────┘
                      │ User Goal (natural language)
                      ▼
┌──────────────────────────────────────────────────────┐
│                   Orchestrator                        │
│           (agent/Orchestrator.py)                     │
│  Coordinates 4 sequential phases with asyncio         │
└─────┬───────────┬──────────────┬────────────┬────────┘
      │           │              │            │
      ▼           ▼              ▼            ▼
 Phase 1      Phase 2         Phase 3     Phase 4
 Planning   Investigation   Summarizing  Reporting
    │        (parallel)         │            │
    ▼           │  │            ▼            ▼
PlannerAgent   ▼  ▼      SummarizerAgent ReportAgent
            DataAgent  DataProfilingAgent
               │              │
               ▼              ▼
        SnowflakeQuery   ydata-profiling
          (SQL tools)   (HTML + JSON report)
               │              │
               └──────┬───────┘
                      ▼
               metadata/schema.json
               (table schema + quality notes)
```

### Agent Roles Deep Dive

#### 🗓️ PlannerAgent (`agent/PlannerAgent.py`)
- Reads `metadata/schema.json` to understand the available tables and columns.
- Given a natural-language goal, creates a structured `DataQualityPlan` with:
  - `query_tasks[]` — specific investigation goals for the DataAgent (e.g., "Find all records where BOOKING_VALUE is null or the string 'null'")
  - `profiling_tasks[]` — profiling goals for the DataProfilingAgent (e.g., "Profile BOOKING_VALUE distribution")
  - `execution_sequence[]` — logical order of operations
  - `success_criteria[]` — measurable conditions indicating the analysis is complete

#### 🔍 DataAgent (`agent/DataAgent.py`)
- Equipped with three SQL tools: `execute_query`, `get_table_info`, `list_tables`.
- Receives a query goal and generates **one focused SQL query** per goal using dialect rules from `QueryEngineFactory`.
- Applies safe query practices (e.g., `TRY_CAST` on DuckDB/Snowflake or `CAST(NULLIF(...))` on PostgreSQL).
- Returns a `DataAgentReport` with the SQL used, row counts, bounded sample data, and a plain-English summary.

#### 📈 DataProfilingAgent (`agent/DataProfilingAgent.py`)
- Uses the `profile_data` tool which runs `ydata-profiling` on query results from the configured backend (capped at 100,000 rows by default).
- Generates both an **HTML interactive report** (histograms, correlation heatmaps) and a **JSON report** (machine-readable statistics).
- Reports are saved to `ge_reports/` and linked from the final HTML output.

#### 🧩 SummarizerAgent (`agent/SummarizerAgent.py`)
- Receives all `DataAgentReport`s and `DataProfilingReport`s.
- Can call `read_profiling_report` tool to inspect JSON profiling outputs.
- Produces a `DataQualityAgentReport` with:
  - A one-paragraph executive summary
  - A list of typed, severity-scored `DataQualityIssue` objects
  - Prioritized remediation `recommendations`
  - Any `required_followup_queries` for deeper investigation

#### 📄 ReportAgent (`agent/ReportAgent.py`)
- Synthesizes everything into a single, formatted **HTML report**.
- Uses semantic HTML5 (`<header>`, `<section>`, `<nav>`, `<table>`) with inline CSS.
- Includes tab navigation to toggle between the summary report and the detailed `ydata-profiling` HTML file.
- Outputs a `ReportResponse` with the full HTML string and internal reasoning notes.

---

## 📁 Project Structure

```
Datasentinel/
├── streamlit_app.py         # 🌐 Live async Streamlit UI, Trends & Guarded Remediation
├── WorkflowRunner.py        # 🖥️ CLI & scheduled monitoring runner
├── pyproject.toml           # ⚙️ Ruff, Mypy, and Pytest tooling configuration
├── requirements.txt         # 📦 Runtime Python dependencies
├── requirements-dev.txt     # 🛠️ Dev dependencies (pytest, ruff, mypy, pip-audit)
├── requirements.lock        # 🔒 Locked dependency snapshot
├── Dockerfile               # 🐳 Non-root container image definition
├── .dockerignore            # 🐳 Docker build exclusions
├── .env                     # 🔐 Your credentials (not committed)
├── .env.template            # 📋 Documented environment variable template
├── run_streamlit.sh         # 🚀 Shell launcher script
├── setup.py                 # 🔧 Package setup (name="datasentinel")
├── audit.md                 # 📋 Full codebase audit & remediation tracker
├── .github/workflows/ci.yml # 🤖 GitHub Actions CI (lint, mypy, pytest, security)
│
├── agent/                   # 🤖 Multi-agent pipeline & core services
│   ├── Orchestrator.py      # Master coordinator (4 sequential/parallel phases)
│   ├── config.py            # Centralized Pydantic Settings
│   ├── schema.py            # Live INFORMATION_SCHEMA + static schema merge
│   ├── observability.py     # JSON/text logging, contextvars, run pruning
│   ├── resilience.py        # Timeouts, jittered retries, cancellation
│   ├── history.py           # Quality scoring & DuckDB run/remediation history
│   ├── alerts.py            # Slack/webhook & SMTP alerting
│   ├── scheduler.py         # ScheduledMonitor (one-shot & interval loop)
│   ├── remediation.py       # Guarded human-approved SQL remediation manager
│   ├── upload_loader.py     # CSV & Parquet -> DuckDB ingestion helper
│   ├── html_sanitizer.py    # XSS sanitization for generated HTML reports
│   ├── PlannerAgent.py      # Creates SQL & profiling plans
│   ├── DataAgent.py         # Executes SQL investigations
│   ├── DataProfilingAgent.py# Runs ydata-profiling on query results
│   ├── SummarizerAgent.py   # Synthesizes findings and severity-scored issues
│   ├── ReportAgent.py       # Generates HTML executive report
│   ├── prompts/             # Versioned schema-aware system prompt builders
│   ├── model/
│   │   └── ModelFactory.py  # OpenAI / OpenRouter / Ollama LLM factory
│   └── tool/
│       ├── QueryEngineFactory.py            # Backend router (duckdb/postgres/snowflake)
│       ├── DuckDBQueryEngine.py             # Local DuckDB connector + sample bootstrap
│       ├── PostgresQueryEngine.py           # PostgreSQL psycopg 3 connector
│       ├── SnowflakeQueryEngine.py          # Snowflake connector
│       ├── SampleRideBookingData.py         # Deterministic 600-row sample dataset
│       ├── SnowflakeQueryToolFactory.py     # AutoGen SQL tools + JSON sanitization
│       ├── SnowflakeDataProfilingTool.py    # Bounded ydata-profiling generator
│       ├── SnowflakeDataProfilingToolFactory.py
│       ├── ProfilingReportReaderTool.py     # Safe contained JSON report reader
│       └── ProfilingReportReaderToolFactory.py
│
├── metadata/
│   └── schema.json          # ❗Optional table metadata + domain quality notes
│
├── ge_reports/              # 📊 Runtime report output directory (gitignored)
│   ├── runs/<run_id>/       # Per-run workflow_results.json + data_quality_report.html
│   └── *.html / *.json      # Executive, profiling, and workflow artifacts
│
└── tests/                   # 🧪 Comprehensive unit, security & E2E pytest suites
    ├── agent/               # Agent, config, prompt & ModelFactory tests
    ├── tool/                # Path containment, SQL injection & safety tests
    └── test_*.py            # Backend, P0, E2E, observability, multi-table, alerts & remediation tests
```

---

## ⚙️ Setup & Installation

### Prerequisites

| Requirement | Version |
|-------------|---------|
| Python | 3.10+ |
| SQL Backend | DuckDB (default, zero config), PostgreSQL, or Snowflake |
| LLM API access | OpenAI / OpenRouter / Ollama |

### Step 1: Clone the Repository

```bash
git clone https://github.com/your-username/DataSentinel.git
cd DataSentinel-main
```

### Step 2: Create a Virtual Environment

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS/Linux
source .venv/bin/activate
```

### Step 3: Install Dependencies

```bash
# Runtime dependencies
pip install -r requirements.txt

# Optional: developer & CI tooling (pytest, ruff, mypy, pip-audit)
pip install -r requirements-dev.txt
```

> **Note:** The first installation may take a few minutes since `ydata-profiling` and `autogen` bring in large transitive dependencies (NumPy, SciPy, Matplotlib, etc.).

### Step 4: Configure Environment Variables

Copy the template and fill in your credentials:

```bash
cp .env.template .env
```

Open `.env` and configure:

```dotenv
# ── LLM Provider ──────────────────────────────────────────
# Option A: OpenAI (default)
OPENAI_API_KEY=sk-...
OPENAI_MODEL=gpt-4o-mini

# Option B: OpenRouter (access Claude, Llama, Gemini, etc.)
OPENAI_API_KEY=sk-or-...
OPENAI_BASE_URL=https://openrouter.ai/api/v1
OPENAI_MODEL=meta-llama/llama-3.1-8b-instruct

# Option C: Ollama (local, free, runs on your machine)
OPENAI_API_KEY=anything
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_MODEL=llama3

# ── Database Backend (duckdb by default) ─────────────────
DB_BACKEND=duckdb
DUCKDB_PATH=./data/datasentinel.duckdb

# Option B: PostgreSQL
# DB_BACKEND=postgres
# POSTGRES_DSN=postgresql://datasentinel:datasentinel@localhost:5432/datasentinel

# Option C: Snowflake (optional)
# DB_BACKEND=snowflake
# SNOWFLAKE_ACCOUNT=your-account-id
# SNOWFLAKE_USER=your_username
# SNOWFLAKE_PASSWORD=your_password
# SNOWFLAKE_WAREHOUSE=COMPUTE_WH
# SNOWFLAKE_DATABASE=your_database
# SNOWFLAKE_SCHEMA=PUBLIC
# SNOWFLAKE_ROLE=DATASENTINEL_READONLY
```

### Step 5: Configure Your Schema

Edit `metadata/schema.json` to match **your** Snowflake table. The schema tells every agent which columns exist, their data types, and any known quality quirks:

```json
{
  "table_name": "YOUR_TABLE_NAME",
  "description": "Brief description of the table",
  "columns": [
    { "name": "ID", "type": "VARCHAR", "description": "Unique row identifier" },
    { "name": "AMOUNT", "type": "DECIMAL", "description": "Transaction amount",
      "note": "May contain string 'null' — use TRY_CAST for numeric ops" }
  ],
  "data_quality_notes": [
    "Known issue: AMOUNT sometimes stores the string 'null' instead of SQL NULL"
  ]
}
```

---

## 🚀 Running DataSentinel

### Option A: Streamlit Web UI (Recommended)

```bash
streamlit run streamlit_app.py
```

Open your browser at `http://localhost:8501`. You'll see:

1. **Sidebar self-service configuration:** Upload a **CSV/Parquet** file straight into DuckDB, choose a SQL backend (`duckdb`, `postgres`, `snowflake`), enter an optional DSN/`TARGET_TABLE`, toggle multi-table checks, supply your own OpenRouter/OpenAI/Ollama API key + model for the session, and enable Slack/email alerts.
2. **Goal input & controls:** Enter a plain-English data quality goal, click **`🚀 Run Analysis`**, or click **`🛑 Cancel Analysis`** mid-run.
3. **Live phase cards & logs:** Streams Planning → Investigation → Analysis → Reporting progress without freezing the UI.
4. **Summary, Run History & Extras:** Download or view saved HTML reports inline (`🗂️ Run History & Report Viewer`), inspect `📈 Historical Quality Trends`, trigger **`⏱️ Scheduled Monitor & Alerts`**, and preview/apply **`🛠️ Guarded SQL Remediation`** (when enabled).

**Example goals to try:**
- `"Check for missing values, duplicates, and anomalous booking amounts in the RIDEBOOKING table"`
- `"Analyze cancellation patterns and identify data inconsistencies in booking status fields"`
- `"Profile the BOOKING_VALUE and RIDE_DISTANCE columns to understand their statistical distributions"`

### Option B: Command Line & Scheduled Monitoring

```bash
# Basic single run (uses DuckDB by default)
python WorkflowRunner.py --goal "Check RIDEBOOKING quality" --backend duckdb --target-table RIDEBOOKING

# Machine-readable JSON summary without verbose AutoGen console logs
python WorkflowRunner.py --quiet --json-output

# One-shot monitoring cycle with Slack/webhook/email alerting (when configured)
python WorkflowRunner.py --once --alert --quiet

# Recurring monitor every 15 minutes (900s), optionally capped via --max-iterations
python WorkflowRunner.py --schedule-interval-seconds 900 --alert --quiet
```

### Option C: Docker

```bash
docker build -t datasentinel:latest .
docker run --rm -p 8501:8501 --env-file .env datasentinel:latest
```

---

## 📊 Example Output

### What the PlannerAgent Creates (Phase 1)

```json
{
  "goal": "Identify data quality issues in RIDEBOOKING table",
  "query_tasks": [
    { "goal": "Check for null or string 'null' values in BOOKING_VALUE" },
    { "goal": "Find duplicate BOOKING_ID entries" },
    { "goal": "Detect negative or zero RIDE_DISTANCE records" },
    { "goal": "Identify inconsistent Booking Status values (case/spelling)" }
  ],
  "profiling_tasks": [
    { "goal": "Profile BOOKING_VALUE distribution to detect outliers" }
  ],
  "execution_sequence": ["query_1", "query_2", "query_3", "query_4", "profile_1"],
  "success_criteria": [
    "All null/invalid BOOKING_VALUE records are quantified",
    "Duplicate BOOKING_ID count is determined",
    "Anomalous distances are identified with percentage impact"
  ]
}
```

### What the SummarizerAgent Produces (Phase 3)

```json
{
  "summary": "The RIDEBOOKING dataset contains 103,456 records with significant data quality concerns. Approximately 12.3% of BOOKING_VALUE entries store the literal string 'null' instead of SQL NULL, directly impacting revenue aggregations. 847 duplicate BOOKING_ID records were found from a double-import event on 2024-11-07. Negative RIDE_DISTANCE values affect 0.4% of records, all corresponding to GPS-failed trips.",
  "issues": [
    {
      "type": "Missing Values (String-Encoded)",
      "severity": "Critical",
      "evidence_query": "SELECT COUNT(*) FROM RIDEBOOKING WHERE BOOKING_VALUE = 'null'",
      "evidence_description": "12,725 records (12.3%) have BOOKING_VALUE stored as the string 'null', silently excluded from SUM/AVG aggregations."
    },
    {
      "type": "Duplicate Primary Keys",
      "severity": "High",
      "evidence_query": "SELECT BOOKING_ID, COUNT(*) FROM RIDEBOOKING GROUP BY BOOKING_ID HAVING COUNT(*) > 1",
      "evidence_description": "847 BOOKING_IDs appear more than once, inflating ride counts and revenue by approximately 0.8%."
    },
    {
      "type": "Invalid Numeric Range",
      "severity": "Medium",
      "evidence_query": "SELECT COUNT(*) FROM RIDEBOOKING WHERE TRY_CAST(RIDE_DISTANCE AS DECIMAL) <= 0",
      "evidence_description": "414 records have a RIDE_DISTANCE of zero or negative, linked to GPS tracking failures."
    }
  ],
  "recommendations": [
    "1. [Critical] Run UPDATE to convert string 'null' → SQL NULL in BOOKING_VALUE and RIDE_DISTANCE.",
    "2. [High] Deduplicate RIDEBOOKING by BOOKING_ID, keeping the record with the latest timestamp.",
    "3. [Medium] Flag GPS-failed rides (RIDE_DISTANCE ≤ 0) with an INCOMPLETE_RIDES = 'Yes' marker.",
    "4. [Low] Standardize Booking Status values with a TRIM + UPPER normalization pass."
  ],
  "analysis_complete": true
}
```

### Generated Reports

| File | Description |
|------|-------------|
| `ge_reports/data_quality_report_*.html` | Main summary report with tabs, KPIs, and issue list |
| `ge_reports/RIDEBOOKING_profile_*.html` | Interactive ydata-profiling report (histograms, correlations) |
| `ge_reports/RIDEBOOKING_profile_*.json` | Machine-readable profiling statistics |
| `ge_reports/workflow_results_*.json` | Full structured output from all 4 phases |

---

## 🔧 LLM Compatibility

DataSentinel's `ModelFactory` supports any **OpenAI-compatible API**. The factory auto-detects whether a model is a native OpenAI model (by checking the name prefix) and provides the correct `ModelInfo` metadata for third-party models.

| Provider | `OPENAI_BASE_URL` | Example Model |
|----------|-------------------|---------------|
| **OpenAI** (default) | *(not needed)* | `gpt-4o-mini`, `gpt-4o` |
| **OpenRouter** | `https://openrouter.ai/api/v1` | `meta-llama/llama-3.1-8b-instruct` |
| **Ollama** (local) | `http://localhost:11434/v1` | `llama3`, `mistral` |
| **Azure OpenAI** | Your Azure endpoint | `gpt-4` |

> **Tip:** `openai/gpt-5-mini` or `z-ai/glm-5.3:free` on OpenRouter (or `gpt-4o-mini` on OpenAI) support tool calling and structured output reliably. For models without native structured output, set `MODEL_SUPPORTS_STRUCTURED_OUTPUT=false`.

---

## 🧪 Running Tests & Quality Checks

The entire automated test suite runs **locally with zero cloud credentials or external databases** (using local DuckDB databases, deterministic fake LLM clients, and mocked HTTP/SMTP/Snowflake transports).

### 1. Run Full Test Suite, Linter & Type-Checker

```bash
# Full automated pytest suite (runs offline cleanly)
.venv/Scripts/python.exe -m pytest -v          # Windows
# python -m pytest -v                           # macOS/Linux

# Linter & static type checks
.venv/Scripts/ruff.exe check .
.venv/Scripts/mypy.exe agent WorkflowRunner.py
```

### 2. Run Targeted Feature Suites

```bash
# Database backends & security guardrails
python -m pytest tests/test_duckdb_backend.py tests/test_postgres_backend.py tests/test_snowflake_mock_paths.py tests/tool/test_security_and_safety.py -v

# Core orchestrator fixes & 4-phase end-to-end workflow
python -m pytest tests/test_p0_fixes.py tests/test_e2e_workflow.py tests/test_phase2_architecture.py -v

# Observability, retries, async Streamlit UI & CLI
python -m pytest tests/test_observability_and_resilience.py tests/test_orchestrator_events_and_cancel.py tests/test_streamlit_async_ui.py tests/test_cli_and_ci.py -v

# Multi-table checks, DuckDB quality history, alerting & guarded remediation
python -m pytest tests/test_multi_table_checks.py tests/test_history_and_trends.py tests/test_alerts_and_scheduler.py tests/test_remediation.py -v
```

### 3. Optional Live Integration & End-to-End Smoke Tests

- **Live LLM Smoke Test (OpenRouter / OpenAI / Ollama):** With `.env` configured, run:
  ```bash
  python WorkflowRunner.py --backend duckdb --goal "Check missing values and duplicates in RIDEBOOKING" --json-output
  ```
  Then inspect generated reports in `ge_reports/runs/<run_id>/`.
- **Live PostgreSQL Integration Test (opt-in):** Starts skipped by default unless `POSTGRES_INTEGRATION=1` and a PostgreSQL `POSTGRES_DSN` are set:
  ```bash
  POSTGRES_INTEGRATION=1 POSTGRES_DSN="postgresql://user:pass@localhost:5432/datasentinel" python -m pytest tests/test_postgres_backend.py -v
  ```

---

## 🔐 Security & Privacy

- **Credentials** are loaded exclusively from `.env` and never hardcoded. The `.env` file is in `.gitignore`.
- **Agents are instructed** via system prompts to never output credentials, API keys, or PII in any query result or report.
- **Data sampling** in reports is limited — agents use `LIMIT` clauses and return only row counts + non-sensitive summaries.
- **SQL backend isolation** — DuckDB runs locally with no credentials; PostgreSQL and Snowflake support dedicated read-only roles.

---

## 🗺️ Roadmap

- [x] **Multi-backend support** — Default local **DuckDB**, opt-in **PostgreSQL**, and **Snowflake**
- [x] **Multiple tables** in a single analysis run (`MULTI_TABLE_ENABLED=true`, cross-table referential integrity checks)
- [x] **Scheduling** — `--once` and `--schedule-interval-seconds` scheduled monitoring loop (`agent/scheduler.py`)
- [x] **Slack/webhook & email notifications** when Critical issues, score drops, or failures occur (`agent/alerts.py`)
- [x] **Historical trending** — 0–100 quality score calculation, DuckDB persistence (`agent/history.py`), and Streamlit trend view
- [x] **Guarded remediation mode** — Preview impact with read-only `SELECT` and execute approved DML only when explicitly enabled (`ALLOW_REMEDIATION_EXECUTION=true`, `approved_by`, `confirmation_token`, DDL blocked)
- [ ] Support for **BigQuery** and **Databricks** in addition to DuckDB, PostgreSQL, and Snowflake

---

## 🤝 Contributing

Contributions are welcome! Please:

1. Fork the repository
2. Create a feature branch: `git checkout -b feature/my-feature`
3. Commit your changes: `git commit -m 'Add my feature'`
4. Push to the branch: `git push origin feature/my-feature`
5. Open a Pull Request

---

## 📄 License

This project is licensed under the MIT License.

---

## 🙏 Acknowledgements

- [**Microsoft AutoGen**](https://github.com/microsoft/autogen) — Multi-agent framework powering agent coordination
- [**ydata-profiling**](https://github.com/ydataai/ydata-profiling) — Statistical profiling and HTML report generation
- [**DuckDB**](https://duckdb.org/) & [**psycopg**](https://www.psycopg.org/) — Local and PostgreSQL SQL backends
- [**Snowflake Python Connector**](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector) — Optional Snowflake integration
- [**Streamlit**](https://streamlit.io/) — Web UI framework
- [**Pydantic**](https://docs.pydantic.dev/) — Structured output validation for agent responses

---

<div align="center">
  <strong>DataSentinel v2.1</strong> &nbsp;·&nbsp; Built with AutoGen &amp; ydata-profiling &nbsp;·&nbsp; DuckDB · PostgreSQL · Snowflake
</div>

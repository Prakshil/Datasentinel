"""TDD tests for Phase 3: WorkflowRunner CLI, CI config, dev tooling, secret hygiene, and warning-free tools."""

import importlib
import subprocess
import warnings
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_workflow_runner_cli_parse_args_and_exit_codes(mocker, tmp_path):
    runner = importlib.import_module("WorkflowRunner")

    parsed = runner.parse_args(
        [
            "--goal",
            "Check nulls",
            "--reports-dir",
            str(tmp_path),
            "--max-rounds",
            "12",
            "--backend",
            "duckdb",
            "--target-table",
            "ORDERS",
            "--quiet",
            "--json-output",
        ]
    )
    assert parsed.goal == "Check nulls"
    assert parsed.reports_dir == str(tmp_path)
    assert parsed.max_rounds == 12
    assert parsed.backend == "duckdb"
    assert parsed.target_table == "ORDERS"
    assert parsed.quiet is True
    assert parsed.json_output is True

    run_mock = mocker.patch.object(
        runner,
        "run_data_quality_analysis",
        new_callable=mocker.AsyncMock,
        side_effect=[
            {"goal": "g", "success": True, "phase_status": {"planning": "success"}, "report": "<html/>"},
            {"goal": "g", "success": False, "error": "boom", "phase_status": {"planning": "failed"}},
        ],
    )
    assert runner.cli_main(["--goal", "g", "--quiet"]) == 0
    assert runner.cli_main(["--goal", "g", "--quiet"]) == 1
    assert run_mock.call_count == 2


@pytest.mark.asyncio
async def test_run_data_quality_analysis_forwards_backend_and_target_table(mocker, tmp_path):
    runner = importlib.import_module("WorkflowRunner")
    fake_orch = mocker.MagicMock()
    fake_orch.run_analysis = mocker.AsyncMock(return_value={"goal": "g", "success": True})
    orch_cls = mocker.patch.object(runner, "Orchestrator", return_value=fake_orch)

    result = await runner.run_data_quality_analysis(
        goal="Check custom table",
        reports_dir=str(tmp_path),
        max_rounds=9,
        enable_console=False,
        backend="duckdb",
        target_table="CUSTOM_TBL",
    )

    assert result["success"] is True
    settings = orch_cls.call_args.kwargs["settings"]
    assert settings.db_backend == "duckdb"
    assert settings.target_table == "CUSTOM_TBL"
    assert settings.reports_dir == str(tmp_path)
    assert settings.max_rounds == 9


def test_pyproject_and_requirements_dev_exist_with_tooling():
    pyproject = ROOT / "pyproject.toml"
    req_dev = ROOT / "requirements-dev.txt"

    assert pyproject.is_file()
    assert req_dev.is_file()
    pyproject_text = pyproject.read_text(encoding="utf-8")
    req_dev_text = req_dev.read_text(encoding="utf-8")

    assert "[tool.ruff]" in pyproject_text
    assert "[tool.mypy]" in pyproject_text
    for pkg in ("pytest", "ruff", "mypy", "pip-audit"):
        assert pkg in req_dev_text


def test_github_ci_workflow_is_valid_yaml_with_required_jobs():
    ci_path = ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_path.is_file()

    workflow = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    jobs = workflow.get("jobs", {})
    assert {"lint-and-typecheck", "test", "postgres-integration", "security-and-packaging"} <= set(jobs)

    pg_job = jobs["postgres-integration"]
    assert "postgres" in pg_job.get("services", {})


def test_tracked_files_contain_no_leaked_secrets():
    tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
    forbidden = ("PUMXEIZ-MK50445", "PRAKSHILPATEL", "ACCOUNTADMIN", "sk-or-v1-", "sk-proj-")
    offenders = []
    for rel in tracked:
        if rel in {"audit.md", "tests/tool/test_security_and_safety.py", "tests/test_cli_and_ci.py"}:
            continue
        content = (ROOT / rel).read_text(encoding="utf-8", errors="ignore")
        for needle in forbidden:
            if needle in content:
                offenders.append((rel, needle))

    assert offenders == []


def test_query_tool_factory_emits_no_pydantic_schema_shadow_warnings(mocker, tmp_path):
    factory_mod = importlib.import_module("agent.tool.SnowflakeQueryToolFactory")
    from agent.tool.DuckDBQueryEngine import DuckDBQueryEngine

    engine = DuckDBQueryEngine(db_path=str(tmp_path / "warn_check.duckdb"))
    mocker.patch.object(factory_mod, "get_query_engine", return_value=engine)
    factory = factory_mod.SnowflakeQueryToolFactory()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        t_info = factory.create_table_info_tool()
        t_list = factory.create_list_tables_tool()

    shadow_warnings = [
        str(w.message)
        for w in caught
        if "shadows an attribute in parent" in str(w.message)
    ]
    assert shadow_warnings == []
    # Tools must still invoke underlying DuckDB engine successfully.
    tables_res = t_list._func("", "")
    info_res = t_info._func("RIDEBOOKING", "main", "")
    assert tables_res["success"] is True
    assert info_res["success"] is True

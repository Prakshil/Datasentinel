"""TDD tests for security hardening and tool safety (S1-S3, H1-H3, H5)."""

import datetime
import decimal
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from agent.tool.ProfilingReportReaderTool import ProfilingReportReaderTool
from agent.tool.SnowflakeQueryEngine import SnowflakeQueryEngine


# ---------------------------------------------------------------------------
# S2 / H2: ProfilingReportReaderTool path containment, suffix, and size caps
# ---------------------------------------------------------------------------

def test_report_reader_blocks_parent_traversal(tmp_path):
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    secret = tmp_path / "secret.json"
    secret.write_text('{"api_key": "secret"}', encoding="utf-8")

    tool = ProfilingReportReaderTool(reports_dir=str(reports_dir))
    result = tool.read_json_report("../secret.json", pretty_print=False)

    assert result["success"] is False
    assert "reports directory" in result["error"].lower()


def test_report_reader_blocks_absolute_path_outside_reports_dir(tmp_path):
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"leak": true}', encoding="utf-8")

    tool = ProfilingReportReaderTool(reports_dir=str(reports_dir))
    result = tool.read_json_report(str(outside), pretty_print=False)

    assert result["success"] is False
    assert "reports directory" in result["error"].lower()


def test_report_reader_rejects_non_json_suffix(tmp_path):
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    html_file = reports_dir / "report.html"
    html_file.write_text("<html></html>", encoding="utf-8")

    tool = ProfilingReportReaderTool(reports_dir=str(reports_dir))
    result = tool.read_json_report("report.html", pretty_print=False)

    assert result["success"] is False
    assert ".json" in result["error"].lower()


def test_report_reader_enforces_size_limit(tmp_path):
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir()
    large_file = reports_dir / "huge.json"
    large_file.write_text('{"payload": "' + ("x" * 2048) + '"}', encoding="utf-8")

    tool = ProfilingReportReaderTool(reports_dir=str(reports_dir), max_bytes=512)
    result = tool.read_json_report("huge.json", pretty_print=False)

    assert result["success"] is False
    assert "size" in result["error"].lower()


def test_report_reader_allows_valid_relative_and_prefixed_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    reports_dir = Path("custom_reports")
    reports_dir.mkdir()
    valid = reports_dir / "sample.json"
    valid.write_text('{"ok": true}', encoding="utf-8")

    tool = ProfilingReportReaderTool(reports_dir="custom_reports")

    rel_result = tool.read_json_report("sample.json", pretty_print=False)
    prefixed_result = tool.read_json_report("custom_reports/sample.json", pretty_print=False)
    abs_inside_result = tool.read_json_report(str(valid.resolve()), pretty_print=False)

    assert rel_result["success"] is True
    assert json.loads(rel_result["content"]) == {"ok": True}
    assert prefixed_result["success"] is True
    assert abs_inside_result["success"] is True


# ---------------------------------------------------------------------------
# S1 / H1: SnowflakeQueryEngine rejects SQL injection in metadata identifiers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_identifier",
    [
        "RIDEBOOKING' OR '1'='1",
        "public; DROP TABLE users",
        "analytics -- comment",
        "table/*block*/",
    ],
)
def test_snowflake_metadata_rejects_sql_injection_identifiers(mocker, bad_identifier):
    engine = SnowflakeQueryEngine.__new__(SnowflakeQueryEngine)
    execute_query = mocker.patch.object(engine, "execute_query")

    info_res = engine.get_table_info(bad_identifier, "public", "analytics")
    list_res = engine.list_tables(bad_identifier, "analytics")

    assert info_res["success"] is False
    assert list_res["success"] is False
    execute_query.assert_not_called()


def test_snowflake_metadata_allows_dollar_and_space_identifiers(mocker):
    engine = SnowflakeQueryEngine.__new__(SnowflakeQueryEngine)
    execute_query = mocker.patch.object(
        engine,
        "execute_query",
        return_value={"success": True, "data": [], "row_count": 0},
    )

    info_res = engine.get_table_info("Booking Status", "LOCAL", "USER$PRAKSHILPATEL")

    assert info_res["success"] is True
    execute_query.assert_called_once()


# ---------------------------------------------------------------------------
# H3: SnowflakeQueryToolFactory exposes JSON-safe, bounded query output
# ---------------------------------------------------------------------------

def test_query_tool_strips_dataframe_serializes_types_and_truncates(mocker):
    factory_module = importlib.import_module("agent.tool.SnowflakeQueryToolFactory")
    rows = [
        {
            "BOOKING_ID": f"BK{i:03d}",
            "DATE": datetime.date(2025, 1, 1),
            "TIME": datetime.time(8, 30),
            "AMOUNT": decimal.Decimal("123.45"),
        }
        for i in range(75)
    ]
    df = pd.DataFrame(rows)
    fake_engine = SimpleNamespace(
        execute_query=mocker.MagicMock(
            return_value={
                "success": True,
                "data": rows,
                "query": "SELECT * FROM RIDEBOOKING",
                "goal": "inspect rows",
                "row_count": 75,
                "columns": ["BOOKING_ID", "DATE", "TIME", "AMOUNT"],
                "data_frame": df,
                "return_format": "dict",
            }
        )
    )
    mocker.patch.object(factory_module, "get_query_engine", return_value=fake_engine)
    mocker.patch.object(factory_module, "get_backend_label", return_value="DuckDB")

    factory = factory_module.SnowflakeQueryToolFactory(max_result_rows=50)
    tool = factory.create_query_tool()

    # Invoking the wrapped callable directly verifies strict signature & payload safety.
    output = tool._func("SELECT * FROM RIDEBOOKING", "inspect rows", "dict")

    assert "data_frame" not in output
    assert output["row_count"] == 75
    assert output["truncated"] is True
    assert output["returned_rows"] == 50
    assert len(output["data"]) == 50
    # Must serialize cleanly as strict JSON without custom encoders.
    serialized = json.dumps(output)
    assert "BK000" in serialized
    assert "123.45" in serialized


# ---------------------------------------------------------------------------
# H5: SnowflakeDataProfilingTool enforces row cap & safe unique filenames
# ---------------------------------------------------------------------------

def test_profiling_tool_enforces_max_rows_and_safe_unique_filenames(mocker, tmp_path):
    profiling_module = importlib.import_module("agent.tool.SnowflakeDataProfilingTool")

    captured_queries = []

    def fake_execute_query(query, goal, return_format):
        captured_queries.append(query)
        df = pd.DataFrame({"BOOKING_ID": [f"BK{i}" for i in range(25)]})
        return {
            "success": True,
            "data": df,
            "data_frame": df,
            "row_count": len(df),
            "columns": ["BOOKING_ID"],
        }

    fake_engine = SimpleNamespace(execute_query=fake_execute_query)
    mocker.patch.object(profiling_module, "get_query_engine", return_value=fake_engine)

    tool = profiling_module.SnowflakeDataProfilingTool(
        reports_dir=str(tmp_path / "reports"),
        max_rows=10,
    )

    first = tool.profile_data(
        query="SELECT * FROM RIDEBOOKING;",
        table_name="../../evil/table",
        goal="profile",
        generate_html=False,
        generate_json=True,
        minimal_mode=True,
    )
    second = tool.profile_data(
        query="SELECT * FROM RIDEBOOKING",
        table_name="RIDEBOOKING",
        goal="profile",
        generate_html=False,
        generate_json=True,
        minimal_mode=True,
    )

    assert first["success"] is True
    assert second["success"] is True
    assert first["row_count"] == 10
    assert "LIMIT 10" in captured_queries[0]
    assert ";" not in captured_queries[0]

    # Path traversal in table_name must not escape reports_dir.
    first_json = Path(first["report_paths"]["json"]).resolve()
    assert first_json.is_relative_to((tmp_path / "reports").resolve())
    assert first_json.exists()

    # Rapid back-to-back calls must produce distinct files.
    assert first["report_paths"]["json"] != second["report_paths"]["json"]


# ---------------------------------------------------------------------------
# S3: .env.template has no real-looking credentials or ACCOUNTADMIN
# ---------------------------------------------------------------------------

def test_env_template_has_no_hardcoded_personal_identifiers_or_accountadmin():
    root = Path(__file__).resolve().parents[2]
    content = (root / ".env.template").read_text(encoding="utf-8")

    assert "PUMXEIZ-MK50445" not in content
    assert "PRAKSHILPATEL" not in content
    assert "ACCOUNTADMIN" not in content

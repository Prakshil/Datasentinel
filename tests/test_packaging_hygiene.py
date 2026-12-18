"""TDD tests for packaging, dependency, gitignore, and audit hygiene (D1–D7)."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _extract_setup_kwargs(setup_py_path: Path) -> dict[str, ast.AST]:
    """Parse setup.py AST and return keyword arguments passed to setup(...)."""
    tree = ast.parse(setup_py_path.read_text(encoding="utf-8"), filename=str(setup_py_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            is_setup = (isinstance(func, ast.Name) and func.id == "setup") or (
                isinstance(func, ast.Attribute) and func.attr == "setup"
            )
            if is_setup:
                return {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
    raise AssertionError("setup.py does not contain a setup(...) call")


def _literal_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def test_setup_py_defines_datasentinel_package_and_metadata():
    setup_path = ROOT / "setup.py"
    kwargs = _extract_setup_kwargs(setup_path)

    name = _literal_str(kwargs.get("name"))
    version = _literal_str(kwargs.get("version"))
    description = _literal_str(kwargs.get("description"))
    python_requires = _literal_str(kwargs.get("python_requires"))

    assert name == "datasentinel"
    assert name != "agents"
    assert version and re.match(r"^\d+\.\d+\.\d+", version), f"Unexpected version: {version!r}"
    assert description and len(description.strip()) >= 10
    assert python_requires == ">=3.10"
    assert "packages" in kwargs
    assert "install_requires" in kwargs


def test_requirements_txt_excludes_unused_snowflake_sqlalchemy():
    req_lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    active_lines = [
        line.strip().lower()
        for line in req_lines
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any("snowflake-sqlalchemy" in line for line in active_lines)
    assert any(line.startswith("snowflake-connector-python") for line in active_lines)
    assert any(line.startswith("duckdb") for line in active_lines)
    assert any(line.startswith("psycopg") for line in active_lines)


def test_gitignore_includes_datasentinel_and_agents_egg_info():
    lines = [
        line.strip()
        for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "agents.egg-info" in lines
    assert "datasentinel.egg-info/" in lines


def test_audit_md_tracks_drift_resolution_and_current_test_structure():
    audit_text = (ROOT / "audit.md").read_text(encoding="utf-8")

    # D1, D3, D4, D5, D6 should be marked Fixed/Resolved in §7 Documentation & Configuration Drift
    section_7_match = re.search(
        r"## 7\. Documentation & Configuration Drift(.*?)(?:\n---\n|\n## 8\.)",
        audit_text,
        flags=re.DOTALL,
    )
    assert section_7_match, "audit.md missing §7 Documentation & Configuration Drift"
    section_7 = section_7_match.group(1)

    for item_id in ("D1", "D3", "D4", "D5", "D6"):
        row_match = re.search(rf"^\|\s*\*\*{item_id}\*\*.*$", section_7, flags=re.MULTILINE)
        assert row_match, f"Missing row for {item_id} in audit.md §7"
        row = row_match.group(0)
        assert ("**Fixed**" in row or "**Resolved**" in row) and "**Open**" not in row, (
            f"{item_id} should be marked Fixed/Resolved in §7: {row}"
        )

    # D2 and D7 remain tracked in §7, with SKILL.md kept untracked / out of commits
    for item_id in ("D2", "D7"):
        row_match = re.search(rf"^\|\s*\*\*{item_id}\*\*.*$", section_7, flags=re.MULTILINE)
        assert row_match, f"Missing row for {item_id} in audit.md §7"
    assert "SKILL.md" in audit_text

    # §6 should reflect current tests/ structure and not list deleted *_test.py files as active defects
    section_6_match = re.search(
        r"## 6\. Test-Suite.*?(.*?)(?:\n---\n|\n## 7\.)",
        audit_text,
        flags=re.DOTALL,
    )
    assert section_6_match, "audit.md missing §6"
    section_6 = section_6_match.group(1)

    deleted_legacy_files = (
        "DataQualityAgent_test.py",
        "SnowflakeQueryEngine_test.py",
        "SnowflakeDataProfilingTool_test.py",
        "ProfilingReportReaderTool_test.py",
        "DataProfilingAgent_test.py",
        "DataAgent_test.py",
        "PlannerAgent_test.py",
        "ReportAgent_test.py",
    )
    for legacy_file in deleted_legacy_files:
        assert legacy_file not in audit_text, f"Stale reference to deleted {legacy_file} in audit.md"

    assert "tests/agent/test_agents_and_config.py" in section_6
    assert "tests/tool/test_security_and_safety.py" in section_6

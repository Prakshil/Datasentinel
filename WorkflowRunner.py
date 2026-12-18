import argparse
import asyncio
import json
import sys
from typing import Any, Dict, Optional, Sequence

from agent.alerts import AlertDispatcher
from agent.config import Settings
from agent.history import QualityHistoryStore
from agent.Orchestrator import Orchestrator
from agent.scheduler import ScheduledMonitor


async def run_data_quality_analysis(
    goal: str,
    reports_dir: str = "ge_reports",
    max_rounds: int = 20,
    enable_console: bool = True,
    backend: Optional[str] = None,
    target_table: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Convenience function to run complete data quality analysis.

    Args:
        goal: Data quality goal to analyze
        reports_dir: Directory for storing reports
        max_rounds: Maximum conversation rounds per phase
        enable_console: Whether to show console output
        backend: Optional SQL backend override (duckdb, postgres, snowflake)
        target_table: Optional target table name override

    Returns:
        Dictionary with complete workflow results
    """
    overrides: Dict[str, Any] = {
        "reports_dir": reports_dir,
        "max_rounds": max_rounds,
    }
    if backend is not None:
        overrides["db_backend"] = backend
    if target_table is not None:
        overrides["target_table"] = target_table

    settings = Settings.from_env(**overrides)
    orchestrator = Orchestrator(
        settings=settings,
        enable_console_output=enable_console,
    )
    return await orchestrator.run_analysis(goal)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments for Datasentinel WorkflowRunner."""
    parser = argparse.ArgumentParser(
        description="Run Datasentinel multi-agent data quality analysis."
    )
    parser.add_argument(
        "--goal",
        default="Analyze missing values in the RIDEBOOKING table and assess data quality",
        help="Natural-language data quality analysis goal",
    )
    parser.add_argument(
        "--reports-dir",
        default="ge_reports",
        help="Directory for storing generated reports",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=20,
        help="Maximum conversation rounds per phase",
    )
    parser.add_argument(
        "--backend",
        default=None,
        choices=["duckdb", "postgres", "postgresql", "snowflake"],
        help="Optional SQL backend override",
    )
    parser.add_argument(
        "--target-table",
        default=None,
        help="Optional target table override",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Disable verbose AutoGen console streaming output",
    )
    parser.add_argument(
        "--json-output",
        action="store_true",
        help="Print summary result as JSON to stdout",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single monitoring cycle via ScheduledMonitor",
    )
    parser.add_argument(
        "--schedule-interval-seconds",
        type=float,
        default=None,
        help="Run recurring monitoring cycles separated by this interval in seconds",
    )
    parser.add_argument(
        "--max-iterations",
        type=int,
        default=None,
        help="Optional maximum number of scheduled cycles before exiting",
    )
    parser.add_argument(
        "--alert",
        action="store_true",
        help="Evaluate quality alert thresholds and dispatch Slack/webhook/email alerts",
    )
    return parser.parse_args(argv)


def cli_main(argv: Optional[Sequence[str]] = None) -> int:
    """Execute the CLI workflow and return process exit code (0 on success, 1 on failure)."""
    args = parse_args(argv)

    if args.once or args.schedule_interval_seconds is not None or args.alert:
        settings = Settings.from_env(load_env=False)
        history_store = (
            QualityHistoryStore(settings.history_db_path)
            if settings.history_enabled
            else None
        )
        monitor = ScheduledMonitor(
            runner=run_data_quality_analysis,
            dispatcher=AlertDispatcher(settings),
            history_store=history_store,
        )
        if args.schedule_interval_seconds is not None and not args.once:
            cycle_results = asyncio.run(
                monitor.run_loop(
                    goal=args.goal,
                    interval_seconds=args.schedule_interval_seconds,
                    max_iterations=args.max_iterations,
                    reports_dir=args.reports_dir,
                    max_rounds=args.max_rounds,
                    enable_console=not args.quiet,
                    backend=args.backend,
                    target_table=args.target_table,
                    send_alerts=args.alert,
                )
            )
            results = cycle_results[-1] if cycle_results else {"goal": args.goal, "success": False}
        else:
            results = asyncio.run(
                monitor.run_once(
                    goal=args.goal,
                    reports_dir=args.reports_dir,
                    max_rounds=args.max_rounds,
                    enable_console=not args.quiet,
                    backend=args.backend,
                    target_table=args.target_table,
                    send_alerts=args.alert,
                )
            )
    else:
        results = asyncio.run(
            run_data_quality_analysis(
                goal=args.goal,
                reports_dir=args.reports_dir,
                max_rounds=args.max_rounds,
                enable_console=not args.quiet,
                backend=args.backend,
                target_table=args.target_table,
            )
        )

    if args.json_output:
        summary_payload = {
            "goal": results.get("goal"),
            "success": bool(results.get("success")),
            "phase_status": results.get("phase_status"),
            "report_path": results.get("report_path"),
            "error": results.get("error"),
        }
        print(json.dumps(summary_payload, indent=2))
    elif not args.quiet:
        print("\n" + "=" * 80)
        print("WORKFLOW SUMMARY")
        print("=" * 80)
        print(f"Goal: {results['goal']}")
        print(f"Success: {results['success']}")

        if results.get("analysis"):
            analysis = results["analysis"]
            print(f"\nIssues Found: {len(analysis.issues)}")
            print(f"Recommendations: {len(analysis.recommendations)}")

        if results.get("report"):
            report_path = results.get("report_path")
            suffix = f" ({report_path})" if report_path else ""
            print(f"\nFinal Report: Generated{suffix}")

        if results.get("phase_status"):
            print(f"Phase Status: {results['phase_status']}")

        if results.get("error"):
            print(f"Error: {results['error']}")

        print("=" * 80)

    return 0 if results.get("success") else 1


if __name__ == "__main__":
    sys.exit(cli_main())

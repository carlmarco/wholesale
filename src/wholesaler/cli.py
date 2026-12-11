"""``wholesale`` command line entry point.

wholesale begin  --as-of 2026-12-01 --mode fixtures          # prints a new run_id
wholesale run    --as-of 2026-12-01 --mode fixtures          # all steps, new run
wholesale run    --run-id <uuid> --steps stage,dq_gate        # resume / single steps
wholesale report --run-id <uuid> --format md
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import date

from wholesaler.config import Mode, get_settings
from wholesaler.db import get_engine
from wholesaler.logging import configure_logging, get_logger
from wholesaler.pipeline.report import run_report, to_markdown
from wholesaler.pipeline.runs import finish_run, get_run, mark_run_running, start_run
from wholesaler.pipeline.steps import STEP_ORDER, StepContext, expand_steps, run_steps

log = get_logger(__name__)
FINAL_STEP = STEP_ORDER[-1]


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wholesale", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--log-level", default="INFO")
    p.add_argument(
        "--console-logs", action="store_true", help="human-readable logs instead of JSON"
    )
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("begin", help="create a run and print its run_id")
    b.add_argument("--as-of", type=date.fromisoformat, required=True)
    b.add_argument("--mode", type=Mode, choices=list(Mode), default=Mode.FIXTURES)

    r = sub.add_parser("run", help="run pipeline steps")
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("--as-of", type=date.fromisoformat, help="start a new run for this logical date")
    g.add_argument("--run-id", type=uuid.UUID, help="continue an existing run")
    r.add_argument("--mode", type=Mode, choices=list(Mode), default=Mode.FIXTURES)
    r.add_argument(
        "--steps",
        default="all",
        help=f"comma-separated: extract, all, or any of {', '.join(STEP_ORDER)}",
    )

    rep = sub.add_parser("report", help="print a counts-only report for a run")
    rep.add_argument("--run-id", type=uuid.UUID, required=True)
    rep.add_argument("--format", choices=["json", "md"], default="md")
    rep.add_argument("--output", help="write the report to this file instead of stdout")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    configure_logging(args.log_level, json=not args.console_logs)
    settings = get_settings()
    engine = get_engine()

    if args.command == "begin":
        run = start_run(engine, args.as_of, args.mode)
        print(run.run_id)
        return 0

    if args.command == "report":
        report = run_report(engine, args.run_id)
        rendered = (
            json.dumps(report, default=str, indent=2)
            if args.format == "json"
            else to_markdown(report)
        )
        if args.output:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(rendered + "\n")
        else:
            print(rendered)
        return 0

    steps = expand_steps([s.strip() for s in args.steps.split(",") if s.strip()])
    if args.run_id:
        run = get_run(engine, args.run_id)
        mark_run_running(engine, run.run_id)
    else:
        run = start_run(engine, args.as_of, args.mode)

    try:
        run_steps(StepContext(engine=engine, run=run, settings=settings), steps)
    except Exception as exc:
        finish_run(engine, run.run_id, error=f"{type(exc).__name__}: {exc}"[:4000])
        log.error("run_failed", run_id=str(run.run_id), error=str(exc))
        print(run.run_id)
        return 1
    if FINAL_STEP in steps:
        finish_run(engine, run.run_id)
    print(run.run_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())

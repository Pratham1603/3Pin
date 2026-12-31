from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from backend.app.config import Settings
from evals.harness import (
    EVAL_AGENTS,
    EvalError,
    load_eval_results,
    run_eval_task,
)
from evals.loader import EvalTaskError, get_task, load_tasks

DEFAULT_TASKS_DIR = Path(__file__).resolve().parent / "tasks"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evals.cli",
        description="Run 3PIN eval tasks in disposable Git repositories.",
    )
    parser.add_argument("task_id", nargs="?", help="Task id to run or compare")
    parser.add_argument("--list", action="store_true", help="List available tasks")
    parser.add_argument(
        "--compare",
        action="store_true",
        help="Compare stored results for the given task id",
    )
    parser.add_argument(
        "--agent",
        choices=sorted(EVAL_AGENTS),
        default="fake",
        help="Agent used for a new eval run (default: fake)",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Data directory; results go to <data-dir>/evals/results/",
    )
    parser.add_argument(
        "--tasks-dir",
        default=str(DEFAULT_TASKS_DIR),
        help="Directory containing task subdirectories (default: evals/tasks)",
    )
    parser.add_argument(
        "--allowed-root",
        action="append",
        default=None,
        help=(
            "Allowed workspace root for the disposable eval repo "
            "(repeatable; defaults to ALLOWED_WORKSPACE_ROOTS)"
        ),
    )
    return parser


def _print_compare(task_id: str, results) -> None:
    if not results:
        print(f"No stored results for task '{task_id}'.")
        return
    print("agent\tpassed\toutcome\tduration_ms\ttool_calls\ttokens\tcompleted_at")
    for result in results:
        tokens = result.token_usage.total_tokens if result.token_usage else "-"
        print(
            "\t".join(
                [
                    result.agent,
                    "pass" if result.passed else "fail",
                    result.outcome.value,
                    str(result.duration_ms),
                    str(result.tool_call_count),
                    str(tokens),
                    result.completed_at.isoformat(),
                ]
            )
        )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    tasks_dir = Path(args.tasks_dir).expanduser().resolve()

    try:
        if args.list:
            tasks = load_tasks(tasks_dir)
            if not tasks:
                print("No eval tasks found.")
                return 0
            for task in tasks:
                print(f"{task.id}\t{task.title}")
            return 0

        if not args.task_id:
            parser.error("Provide a task id, or use --list.")

        settings = Settings()
        data_dir = (
            Path(args.data_dir).expanduser().resolve()
            if args.data_dir
            else settings.resolved_data_dir
        )

        if args.compare:
            results = load_eval_results(data_dir, task_id=args.task_id)
            _print_compare(args.task_id, results)
            return 0

        task = get_task(tasks_dir, args.task_id)
        allowed_roots = (
            args.allowed_root
            if args.allowed_root is not None
            else settings.allowed_workspace_roots
        )
        template_dir = tasks_dir / task.id / "template"
        result = asyncio.run(
            run_eval_task(
                task,
                template_dir=template_dir,
                agent=args.agent,
                allowed_roots=allowed_roots,
                data_dir=data_dir,
            )
        )
        print(json.dumps(result.model_dump(mode="json"), indent=2))
        return 0 if result.passed else 1
    except (EvalTaskError, EvalError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

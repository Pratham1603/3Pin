import json
from pathlib import Path

from pydantic import ValidationError

from evals.models import EvalTask


class EvalTaskError(ValueError):
    """Raised when an eval task definition is missing or invalid."""


def load_task(task_dir: Path | str) -> EvalTask:
    """Load and validate one task directory containing task.json and template/."""
    directory = Path(task_dir).expanduser().resolve()
    task_file = directory / "task.json"
    template_dir = directory / "template"
    if not task_file.is_file():
        raise EvalTaskError(f"Task definition not found: {task_file}")
    if not template_dir.is_dir():
        raise EvalTaskError(f"Task template directory not found: {template_dir}")

    try:
        raw = json.loads(task_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvalTaskError(f"Could not read task definition {task_file}: {exc}") from exc

    try:
        task = EvalTask.model_validate(raw)
    except ValidationError as exc:
        raise EvalTaskError(f"Invalid task definition {task_file}: {exc}") from exc

    if task.id != directory.name:
        raise EvalTaskError(
            f"Task id '{task.id}' does not match its directory name '{directory.name}'"
        )
    return task


def load_tasks(tasks_dir: Path | str) -> list[EvalTask]:
    """Load all eval task directories ordered by task id."""
    root = Path(tasks_dir).expanduser().resolve()
    if not root.is_dir():
        raise EvalTaskError(f"Tasks directory not found: {root}")
    tasks: list[EvalTask] = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if child.is_dir() and not child.name.startswith("."):
            tasks.append(load_task(child))
    return tasks


def get_task(tasks_dir: Path | str, task_id: str) -> EvalTask:
    """Load one task by id without allowing path traversal outside tasks_dir."""
    root = Path(tasks_dir).expanduser().resolve()
    if not root.is_dir():
        raise EvalTaskError(f"Tasks directory not found: {root}")
    if not task_id or any(part in task_id for part in ("/", "\\", "..")):
        raise EvalTaskError(f"Invalid task id: {task_id}")
    task_dir = (root / task_id).resolve()
    if task_dir.parent != root:
        raise EvalTaskError(f"Invalid task id: {task_id}")
    return load_task(task_dir)

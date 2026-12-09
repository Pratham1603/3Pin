from pathlib import Path


class WorkspaceValidationError(ValueError):
    """Raised when a workspace path is missing, not a directory, or outside allowed roots."""


def validate_workspace(workspace: str, allowed_roots: list[str]) -> Path:
    """Validate that `workspace` resolves to an existing directory inside `allowed_roots`."""
    if not allowed_roots:
        raise WorkspaceValidationError("No allowed workspace roots configured")

    resolved_roots = [Path(root).expanduser().resolve() for root in allowed_roots]
    target = Path(workspace).expanduser().resolve()

    if not any(target.is_relative_to(root) for root in resolved_roots):
        raise WorkspaceValidationError(
            f"Workspace path '{workspace}' is outside allowed workspace roots"
        )

    if not target.exists() or not target.is_dir():
        raise WorkspaceValidationError(
            f"Workspace path '{workspace}' does not exist or is not a directory"
        )

    return target

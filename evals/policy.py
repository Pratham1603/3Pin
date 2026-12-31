from pathlib import Path
from typing import Any

from backend.app.agents import PermissionPolicyDecision

SHELL_METACHARACTERS: tuple[str, ...] = (
    ";",
    "&&",
    "||",
    "|",
    ">",
    "<",
    "\n",
    "\r",
    "`",
    "$(",
)
APPROVED_EDIT_KINDS: frozenset[str] = frozenset({"edit", "write"})
APPROVED_COMMAND_KINDS: frozenset[str] = frozenset({"execute"})


class EvalPermissionPolicy:
    """One-time permission policy used only by the explicit eval harness."""

    def __init__(self, workspace: str | Path, allowed_commands: list[str]) -> None:
        self._repo_root = Path(workspace).expanduser().resolve()
        self._allowed_commands = frozenset(allowed_commands)

    @property
    def repo_root(self) -> Path:
        return self._repo_root

    def evaluate(
        self,
        tool_call: Any,
        payload: dict[str, Any],
        workspace: str,
    ) -> PermissionPolicyDecision:
        """Approve one edit/command only when it stays inside the temp eval repo."""
        try:
            active_workspace = Path(workspace).expanduser().resolve()
        except OSError:
            return PermissionPolicyDecision("decline", "workspace could not be resolved")
        if active_workspace != self._repo_root:
            return PermissionPolicyDecision(
                "decline", "workspace does not match the eval repository"
            )

        kind = str(payload.get("tool_kind") or "").strip().lower()
        if kind in APPROVED_EDIT_KINDS:
            return self._evaluate_edit(payload)
        if kind in APPROVED_COMMAND_KINDS:
            return self._evaluate_command(tool_call, payload)
        return PermissionPolicyDecision(
            "decline", f"tool kind '{kind or 'unknown'}' is not allowed in eval mode"
        )

    def _evaluate_edit(self, payload: dict[str, Any]) -> PermissionPolicyDecision:
        raw_paths = payload.get("file_paths")
        if not isinstance(raw_paths, list) or not raw_paths:
            return PermissionPolicyDecision("decline", "edit has no target path")
        for raw_path in raw_paths:
            if not isinstance(raw_path, str) or not raw_path.strip():
                return PermissionPolicyDecision("decline", "edit target path is invalid")
            try:
                candidate = Path(raw_path).expanduser()
                if not candidate.is_absolute():
                    candidate = self._repo_root / candidate
                resolved = candidate.resolve(strict=False)
            except (OSError, RuntimeError):
                return PermissionPolicyDecision(
                    "decline", "edit target path could not be resolved"
                )
            if resolved == self._repo_root:
                return PermissionPolicyDecision(
                    "decline", "edit target must be a file inside the eval repository"
                )
            if not resolved.is_relative_to(self._repo_root):
                return PermissionPolicyDecision(
                    "decline",
                    f"edit target '{raw_path}' is outside the eval repository",
                )
        return PermissionPolicyDecision(
            "approve", "all edit targets resolve inside the eval repository"
        )

    def _evaluate_command(
        self, tool_call: Any, payload: dict[str, Any]
    ) -> PermissionPolicyDecision:
        command = self._extract_command(tool_call, payload)
        if not command:
            return PermissionPolicyDecision("decline", "command is missing or unsupported")
        if any(token in command for token in SHELL_METACHARACTERS):
            return PermissionPolicyDecision(
                "decline", "command contains disallowed shell metacharacters"
            )
        if command not in self._allowed_commands:
            return PermissionPolicyDecision(
                "decline", "command is not in the task allowed_commands list"
            )
        return PermissionPolicyDecision(
            "approve", "command exactly matches the task allowed_commands list"
        )

    @staticmethod
    def _extract_command(tool_call: Any, payload: dict[str, Any]) -> str | None:
        raw_input = getattr(tool_call, "raw_input", None)
        if not isinstance(raw_input, dict):
            raw_details = payload.get("raw_details")
            raw_input = (
                raw_details.get("rawInput") if isinstance(raw_details, dict) else None
            )
        if not isinstance(raw_input, dict):
            return None
        for key in ("command", "CommandLine"):
            value = raw_input.get(key)
            if isinstance(value, str) and value.strip():
                return value
        return None

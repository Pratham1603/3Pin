import asyncio
import contextlib
import json
import os
import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import uuid4

from acp import (
    PROTOCOL_VERSION,
    Client,
    RequestError,
    RequestPermissionResponse,
    spawn_agent_process,
)
from acp.core import DEFAULT_STDIO_BUFFER_LIMIT_BYTES
from acp.schema import (
    AgentMessageChunk,
    AgentPlanUpdate,
    AgentThoughtChunk,
    AllowedOutcome,
    AvailableCommandsUpdate,
    ClientCapabilities,
    ContentToolCallContent,
    DeniedOutcome,
    FileEditToolCallContent,
    Implementation,
    RequestPermissionRequest,
    SessionNotification,
    TerminalToolCallContent,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
    UsageUpdate,
)
from pydantic import BaseModel, Field

from backend.app.agents.base import AgentAdapter, AgentCapabilities
from backend.app.models import AgentEvent, AgentEventType, AgentSettings


class PermissionNotFoundError(LookupError):
    """Raised when an approval request_id is unknown."""


class PermissionAlreadyResolvedError(RuntimeError):
    """Raised when an approval request_id has already been answered or expired."""


@dataclass(frozen=True)
class PermissionPolicyDecision:
    """Automatic one-time decision returned by an internal permission policy."""

    decision: Literal["approve", "decline"]
    reason: str = ""


class PermissionPolicy(Protocol):
    """Internal opt-in policy used by the eval harness for one-time decisions."""

    def evaluate(
        self,
        tool_call: Any,
        payload: dict[str, Any],
        workspace: str,
    ) -> PermissionPolicyDecision:
        """Decide independently for one permission request; never persistent."""


class AcpAgentConfig(BaseModel):
    """Registry configuration for an ACP-compatible agent CLI."""

    id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    command: str = Field(min_length=1)
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)
    init_timeout_seconds: float = Field(default=15.0, gt=0)
    stop_timeout_seconds: float = Field(default=5.0, gt=0)
    approval_timeout_seconds: float = Field(default=120.0, gt=0)


DEFAULT_SUBPROCESS_ENV_VARS: tuple[str, ...] = (
    "PATH",
    "PATHEXT",
    "USERPROFILE",
    "HOME",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "ComSpec",
    "USERNAME",
    "PROCESSOR_ARCHITECTURE",
)


def build_agent_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal subprocess env from an explicit allowlist plus agent config."""
    env: dict[str, str] = {}
    for key in DEFAULT_SUBPROCESS_ENV_VARS:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    if extra_env:
        env.update(extra_env)
    return env


def resolve_command(command: str) -> str:
    """Resolve an executable name or path safely without shell invocation.

    On Windows, commands such as ``npx`` must resolve to ``npx.CMD`` via
    ``shutil.which`` so ``asyncio.create_subprocess_exec`` can launch them
    with ``shell=False``.
    """
    resolved = shutil.which(command)
    if resolved is not None:
        return resolved
    candidate = Path(command)
    if candidate.is_file():
        return str(candidate)
    raise FileNotFoundError(f"Agent command not found: {command}")


def _extract_text(content: Any) -> str:
    """Extract displayable text from an ACP content block."""
    if isinstance(content, TextContentBlock):
        return content.text
    text = getattr(content, "text", None)
    if isinstance(text, str):
        return text
    return str(content) if content is not None else ""


def _extract_tool_output(progress: ToolCallProgress) -> str:
    """Extract readable output text from a ToolCallProgress update."""
    if progress.content:
        parts: list[str] = []
        for item in progress.content:
            if isinstance(item, ContentToolCallContent):
                text = _extract_text(item.content)
                if text:
                    parts.append(text)
            elif isinstance(item, FileEditToolCallContent):
                parts.append(f"Edited {item.path}")
            elif isinstance(item, TerminalToolCallContent):
                parts.append(f"Terminal {item.terminal_id}")
        if parts:
            return "\n".join(parts)

    if progress.raw_output is not None:
        if isinstance(progress.raw_output, str):
            return progress.raw_output
        if isinstance(progress.raw_output, dict) and isinstance(
            progress.raw_output.get("output"), str
        ):
            return str(progress.raw_output["output"])
        return json.dumps(progress.raw_output, ensure_ascii=False)

    return progress.title or ""


def _format_in_progress_text(progress: ToolCallProgress) -> str:
    """Build a concise status summary for an in-progress ToolCallProgress."""
    title = progress.title or progress.name or "tool"
    if isinstance(progress.raw_input, dict):
        if isinstance(progress.raw_input.get("filePath"), str):
            return f"{title}: {progress.raw_input['filePath']}"
        if isinstance(progress.raw_input.get("command"), str):
            return f"{title}: {progress.raw_input['command']}"
    return title


def _extract_usage_metadata(response: Any) -> dict[str, Any]:
    """Serialize optional ACP PromptResponse usage into DONE event metadata."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    if hasattr(usage, "model_dump"):
        data = usage.model_dump(by_alias=True, exclude_none=True)
    elif isinstance(usage, dict):
        data = dict(usage)
    else:
        return {}
    return {"usage": data} if data else {}


def map_acp_update_to_events(
    update: Any,
    *,
    thread_id: str,
    run_id: str,
    rejected_tool_call_ids: set[str] | None = None,
) -> list[AgentEvent]:
    """Map one ACP session/update payload to zero or more AgentEvent objects."""
    if isinstance(update, AvailableCommandsUpdate):
        return []

    if isinstance(update, AgentMessageChunk):
        text = _extract_text(update.content)
        if not text:
            return []
        meta = {"message_id": update.message_id} if update.message_id else {}
        return [
            AgentEvent(
                thread_id=thread_id,
                run_id=run_id,
                type=AgentEventType.TEXT,
                text=text,
                metadata=meta,
            )
        ]

    if isinstance(update, AgentThoughtChunk):
        text = _extract_text(update.content)
        if not text:
            return []
        meta = {"message_id": update.message_id} if update.message_id else {}
        return [
            AgentEvent(
                thread_id=thread_id,
                run_id=run_id,
                type=AgentEventType.THOUGHT,
                text=text,
                metadata=meta,
            )
        ]

    if isinstance(update, ToolCallStart):
        tool_input: dict[str, Any]
        if isinstance(update.raw_input, dict):
            tool_input = update.raw_input
        elif update.raw_input is not None:
            tool_input = {"raw": update.raw_input}
        else:
            tool_input = {"title": update.title}
        return [
            AgentEvent(
                thread_id=thread_id,
                run_id=run_id,
                type=AgentEventType.TOOL_START,
                tool_name=update.name or update.title,
                tool_input=tool_input,
                text=update.title,
                metadata={
                    "tool_call_id": update.tool_call_id,
                    "kind": update.kind,
                    "status": update.status,
                },
            )
        ]

    if isinstance(update, ToolCallProgress):
        if update.status in ("completed", "failed"):
            is_rejected = (
                update.status == "failed"
                and rejected_tool_call_ids is not None
                and update.tool_call_id in rejected_tool_call_ids
            )
            if is_rejected:
                tool_label = update.name or update.title or "tool"
                return [
                    AgentEvent(
                        thread_id=thread_id,
                        run_id=run_id,
                        type=AgentEventType.TOOL_END,
                        tool_name=tool_label,
                        tool_output="Declined by you",
                        text=f"Declined: {tool_label}",
                        is_error=False,
                        metadata={
                            "tool_call_id": update.tool_call_id,
                            "status": update.status,
                            "denied": True,
                        },
                    )
                ]
            return [
                AgentEvent(
                    thread_id=thread_id,
                    run_id=run_id,
                    type=AgentEventType.TOOL_END,
                    tool_name=update.name or update.title,
                    tool_output=_extract_tool_output(update),
                    text=update.title,
                    is_error=(update.status == "failed"),
                    metadata={
                        "tool_call_id": update.tool_call_id,
                        "status": update.status,
                    },
                )
            ]
        return [
            AgentEvent(
                thread_id=thread_id,
                run_id=run_id,
                type=AgentEventType.STATUS,
                text=_format_in_progress_text(update),
                metadata={
                    "tool_call_id": update.tool_call_id,
                    "status": update.status,
                },
            )
        ]

    if isinstance(update, AgentPlanUpdate):
        summary = "; ".join(f"[{entry.status}] {entry.content}" for entry in update.entries)
        return [
            AgentEvent(
                thread_id=thread_id,
                run_id=run_id,
                type=AgentEventType.STATUS,
                text=summary or "Plan updated",
                metadata={"kind": "plan"},
            )
        ]

    if isinstance(update, UsageUpdate):
        return [
            AgentEvent(
                thread_id=thread_id,
                run_id=run_id,
                type=AgentEventType.STATUS,
                text=f"Context usage: {update.used}/{update.size} tokens",
                metadata={"kind": "usage", "used": update.used, "size": update.size},
            )
        ]

    return []


def _extract_file_paths(tool_call: Any) -> list[str]:
    """Collect unique file paths from toolCall locations, rawInput, and content."""
    paths: list[str] = []

    def _add(value: Any) -> None:
        if isinstance(value, str) and value and value not in paths:
            paths.append(value)

    for loc in getattr(tool_call, "locations", None) or []:
        _add(getattr(loc, "path", None))

    raw_input = getattr(tool_call, "raw_input", None)
    if isinstance(raw_input, dict):
        for key in ("filePath", "filepath", "Path", "path", "file", "targetFile"):
            _add(raw_input.get(key))
        files = raw_input.get("files")
        if isinstance(files, list):
            for entry in files:
                _add(entry)

    for item in getattr(tool_call, "content", None) or []:
        if isinstance(item, FileEditToolCallContent):
            _add(item.path)

    return paths


def build_permission_request_payload(
    request_id: str,
    tool_call: Any,
    options: list[Any],
) -> tuple[dict[str, Any], str, str]:
    """Build normalized permission payload and extract allow_once/reject_once optionIds.

    Only ``allow_once`` and ``reject_once`` options are exposed; ``allow_always``
    is never offered or selected.
    """
    tool_call_id = getattr(tool_call, "tool_call_id", None)
    tool_kind = getattr(tool_call, "kind", None)
    title = (
        getattr(tool_call, "title", None)
        or getattr(tool_call, "name", None)
        or "Tool action"
    )
    file_paths = _extract_file_paths(tool_call)
    raw_input = getattr(tool_call, "raw_input", None)
    command: str | None = None
    if isinstance(raw_input, dict):
        for key in ("command", "CommandLine"):
            candidate = raw_input.get(key)
            if isinstance(candidate, str) and candidate.strip():
                command = candidate
                break

    if isinstance(command, str) and command.strip():
        summary = command
    elif file_paths:
        summary = ", ".join(file_paths)
    else:
        summary = title

    raw_details = (
        tool_call.model_dump(by_alias=True, exclude_none=True)
        if hasattr(tool_call, "model_dump")
        else {}
    )

    allow_once_id = "once"
    reject_once_id = "reject"
    filtered_options: list[dict[str, str]] = []
    for opt in options:
        kind = getattr(opt, "kind", None)
        option_id = getattr(opt, "option_id", None)
        name = getattr(opt, "name", None) or str(option_id or kind or "")
        if kind == "allow_once" and isinstance(option_id, str):
            allow_once_id = option_id
            filtered_options.append(
                {"option_id": option_id, "kind": kind, "name": name}
            )
        elif kind == "reject_once" and isinstance(option_id, str):
            reject_once_id = option_id
            filtered_options.append(
                {"option_id": option_id, "kind": kind, "name": name}
            )

    payload = {
        "request_id": request_id,
        "tool_call_id": tool_call_id,
        "tool_kind": tool_kind,
        "title": title,
        "summary": summary,
        "file_paths": file_paths,
        "raw_details": raw_details,
        "options": filtered_options,
    }
    return payload, allow_once_id, reject_once_id


def parse_acp_permission_request(
    raw: str | dict[str, Any],
    *,
    thread_id: str,
    run_id: str,
    request_id: str = "req-1",
) -> AgentEvent:
    """Parse a raw JSON-RPC `session/request_permission` message into an AgentEvent."""
    data = json.loads(raw) if isinstance(raw, str) else raw
    params = data.get("params", data) if isinstance(data, dict) else data
    req = RequestPermissionRequest.model_validate(params)
    payload, _, _ = build_permission_request_payload(
        request_id, req.tool_call, req.options
    )
    return AgentEvent(
        thread_id=thread_id,
        run_id=run_id,
        type=AgentEventType.PERMISSION_REQUEST,
        tool_name=payload["title"],
        text=payload["summary"],
        metadata={"permission": payload},
    )


def parse_acp_notification(
    raw: str | dict[str, Any],
    *,
    thread_id: str,
    run_id: str,
    rejected_tool_call_ids: set[str] | None = None,
) -> list[AgentEvent]:
    """Parse a raw JSON-RPC `session/update` message or params dict into AgentEvents."""
    data = json.loads(raw) if isinstance(raw, str) else raw
    params = data.get("params", data) if isinstance(data, dict) else data
    notification = SessionNotification.model_validate(params)
    return map_acp_update_to_events(
        notification.update,
        thread_id=thread_id,
        run_id=run_id,
        rejected_tool_call_ids=rejected_tool_call_ids,
    )


@dataclass
class _PendingPermission:
    """In-flight permission request waiting for a user decision."""

    future: asyncio.Future[Literal["approve", "decline", "cancel"]]
    allow_once_id: str
    reject_once_id: str
    title: str


class _AdapterAcpClient(Client):
    """ACP Client callback receiver forwarding updates into the adapter queue."""

    def __init__(
        self,
        queue: asyncio.Queue[AgentEvent | None],
        *,
        thread_id: str,
        run_id: str,
        workspace: str,
        supports_approvals: bool,
        approval_timeout_seconds: float,
        pending_permissions: dict[str, _PendingPermission],
        resolved_permission_ids: set[str],
        permission_policy: PermissionPolicy | None = None,
    ) -> None:
        self._queue = queue
        self._thread_id = thread_id
        self._run_id = run_id
        self._workspace = workspace
        self._supports_approvals = supports_approvals
        self._approval_timeout_seconds = approval_timeout_seconds
        self._pending_permissions = pending_permissions
        self._resolved_permission_ids = resolved_permission_ids
        self._permission_policy = permission_policy
        self._rejected_tool_call_ids: set[str] = set()

    def on_connect(self, conn: Any) -> None:
        pass

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        for event in map_acp_update_to_events(
            update,
            thread_id=self._thread_id,
            run_id=self._run_id,
            rejected_tool_call_ids=self._rejected_tool_call_ids,
        ):
            await self._queue.put(event)

    async def request_permission(
        self,
        session_id: str,
        tool_call: Any,
        options: list[Any],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        request_id = uuid4().hex
        payload, allow_once_id, reject_once_id = build_permission_request_payload(
            request_id, tool_call, options
        )
        title = payload["title"]
        tool_call_id = payload["tool_call_id"]

        if self._permission_policy is not None:
            await self._queue.put(
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.PERMISSION_REQUEST,
                    tool_name=title,
                    text=payload["summary"],
                    metadata={"permission": payload, "eval_policy": True},
                )
            )
            try:
                policy_decision = self._permission_policy.evaluate(
                    tool_call, payload, self._workspace
                )
                decision = policy_decision.decision
                reason = policy_decision.reason
            except Exception as exc:
                decision = "decline"
                reason = f"permission policy error: {exc}"
            if decision not in ("approve", "decline"):
                decision = "decline"
                reason = "invalid permission policy decision"

            if decision == "approve":
                await self._queue.put(
                    AgentEvent(
                        thread_id=self._thread_id,
                        run_id=self._run_id,
                        type=AgentEventType.STATUS,
                        text=f"Eval policy approved once: {payload['summary']}",
                        metadata={
                            "request_id": request_id,
                            "decision": "approve",
                            "policy": "eval",
                            "reason": reason,
                            "tool_call_id": tool_call_id,
                        },
                    )
                )
                return RequestPermissionResponse(
                    outcome=AllowedOutcome(option_id=allow_once_id)
                )

            if isinstance(tool_call_id, str) and tool_call_id:
                self._rejected_tool_call_ids.add(tool_call_id)
            await self._queue.put(
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.STATUS,
                    text=f"Eval policy denied: {payload['summary']}",
                    metadata={
                        "request_id": request_id,
                        "decision": "decline",
                        "policy": "eval",
                        "reason": reason,
                        "tool_call_id": tool_call_id,
                    },
                )
            )
            return RequestPermissionResponse(
                outcome=AllowedOutcome(option_id=reject_once_id)
            )

        if not self._supports_approvals:
            if isinstance(tool_call_id, str) and tool_call_id:
                self._rejected_tool_call_ids.add(tool_call_id)
            await self._queue.put(
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.TOOL_END,
                    tool_name=title,
                    tool_output="Permission denied (approvals are not enabled).",
                    text=f"Denied: {title}",
                    is_error=False,
                    metadata={
                        "denied": True,
                        "tool_call_id": tool_call_id,
                    },
                )
            )
            return RequestPermissionResponse(outcome=DeniedOutcome())

        loop = asyncio.get_running_loop()
        future: asyncio.Future[Literal["approve", "decline", "cancel"]] = (
            loop.create_future()
        )
        self._pending_permissions[request_id] = _PendingPermission(
            future=future,
            allow_once_id=allow_once_id,
            reject_once_id=reject_once_id,
            title=title,
        )

        await self._queue.put(
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.PERMISSION_REQUEST,
                tool_name=title,
                text=payload["summary"],
                metadata={"permission": payload},
            )
        )

        try:
            decision = await asyncio.wait_for(
                future, timeout=self._approval_timeout_seconds
            )
        except TimeoutError:
            self._pending_permissions.pop(request_id, None)
            self._resolved_permission_ids.add(request_id)
            if isinstance(tool_call_id, str) and tool_call_id:
                self._rejected_tool_call_ids.add(tool_call_id)
            timeout_msg = (
                f"Approval timed out after {self._approval_timeout_seconds:g}s; "
                f"cancelled '{title}'."
            )
            await self._queue.put(
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.STATUS,
                    text=timeout_msg,
                    metadata={"request_id": request_id, "approval_timeout": True},
                )
            )
            await self._queue.put(
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.TOOL_END,
                    tool_name=title,
                    tool_output=timeout_msg,
                    is_error=False,
                    metadata={
                        "denied": True,
                        "approval_timeout": True,
                        "request_id": request_id,
                        "tool_call_id": tool_call_id,
                    },
                )
            )
            return RequestPermissionResponse(outcome=DeniedOutcome())
        except asyncio.CancelledError:
            self._pending_permissions.pop(request_id, None)
            self._resolved_permission_ids.add(request_id)
            if isinstance(tool_call_id, str) and tool_call_id:
                self._rejected_tool_call_ids.add(tool_call_id)
            return RequestPermissionResponse(outcome=DeniedOutcome())

        self._pending_permissions.pop(request_id, None)
        self._resolved_permission_ids.add(request_id)

        if decision == "cancel":
            if isinstance(tool_call_id, str) and tool_call_id:
                self._rejected_tool_call_ids.add(tool_call_id)
            await self._queue.put(
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.STATUS,
                    text=f"Cancelled pending approval: {payload['summary']}",
                    metadata={"request_id": request_id, "decision": "cancel"},
                )
            )
            return RequestPermissionResponse(outcome=DeniedOutcome())

        if decision == "approve":
            await self._queue.put(
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.STATUS,
                    text=f"Approved once: {payload['summary']}",
                    metadata={"request_id": request_id, "decision": "approve"},
                )
            )
            return RequestPermissionResponse(
                outcome=AllowedOutcome(option_id=allow_once_id)
            )

        if isinstance(tool_call_id, str) and tool_call_id:
            self._rejected_tool_call_ids.add(tool_call_id)
        await self._queue.put(
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.STATUS,
                text=f"Declined by you: {payload['summary']}",
                metadata={"request_id": request_id, "decision": "decline"},
            )
        )
        return RequestPermissionResponse(
            outcome=AllowedOutcome(option_id=reject_once_id)
        )

    async def write_text_file(self, session_id: str, path: str, content: str, **kwargs: Any) -> Any:
        raise RequestError.method_not_found("fs/write_text_file")

    async def read_text_file(
        self,
        session_id: str,
        path: str,
        line: int | None = None,
        limit: int | None = None,
        **kwargs: Any,
    ) -> Any:
        raise RequestError.method_not_found("fs/read_text_file")

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {}

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        return None


class AcpAdapter(AgentAdapter):
    """Generic Agent Client Protocol (ACP) adapter driven purely by AcpAgentConfig."""

    def __init__(
        self,
        config: AcpAgentConfig,
        *,
        permission_policy: PermissionPolicy | None = None,
    ) -> None:
        self._config = config
        self._permission_policy = permission_policy
        self.name = config.id
        self.display_name = config.display_name
        self.capabilities = config.capabilities

        self._queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._conn: Any = None
        self._process: asyncio.subprocess.Process | None = None
        self._session_id: str | None = None
        self._stop_requested = False
        self._started = False
        self._pending_permissions: dict[str, _PendingPermission] = {}
        self._resolved_permission_ids: set[str] = set()

    @property
    def agent_session_id(self) -> str | None:
        """Return the ACP session created by the most recent run."""
        return self._session_id

    async def start(
        self,
        prompt: str,
        workspace: str,
        settings: AgentSettings,
        *,
        agent_session_id: str | None = None,
        thread_id: str = "default",
        run_id: str = "default",
    ) -> None:
        """Spawn the configured ACP agent subprocess and begin the session."""
        if self._task is not None and not self._task.done():
            raise RuntimeError("AcpAdapter is already running")

        self._queue = asyncio.Queue()
        self._conn = None
        self._process = None
        self._session_id = None
        self._stop_requested = False
        self._started = True
        self._pending_permissions.clear()
        self._resolved_permission_ids.clear()
        self._task = asyncio.create_task(
            self._run_session(
                prompt=prompt,
                workspace=workspace,
                settings=settings,
                agent_session_id=agent_session_id,
                thread_id=thread_id,
                run_id=run_id,
            )
        )

    async def _drain_stderr(self, proc: asyncio.subprocess.Process, chunks: list[str]) -> None:
        """Read stderr continuously to prevent pipe deadlocks and capture crash details."""
        if proc.stderr is None:
            return
        total = 0
        max_bytes = 8192
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                if total < max_bytes:
                    decoded = line.decode("utf-8", errors="replace")
                    chunks.append(decoded)
                    total += len(decoded)
        except Exception:
            pass

    async def get_model_options(self, workspace: str) -> list[dict[str, str]]:
        """Start a short ACP session and return its advertised model choices."""
        if not self.capabilities.supports_model_selection:
            return []

        stderr_chunks: list[str] = []
        stderr_task: asyncio.Task[None] | None = None
        queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        client = _AdapterAcpClient(
            queue,
            thread_id="model-options",
            run_id=uuid4().hex,
            workspace=workspace,
            supports_approvals=self.capabilities.supports_approvals,
            approval_timeout_seconds=self._config.approval_timeout_seconds,
            pending_permissions={},
            resolved_permission_ids=set(),
        )
        executable = resolve_command(self._config.command)
        proc_env = build_agent_env(self._config.env)

        async with spawn_agent_process(
            client,
            executable,
            *self._config.args,
            env=proc_env,
            cwd=workspace,
            transport_kwargs={
                "limit": DEFAULT_STDIO_BUFFER_LIMIT_BYTES,
                "shutdown_timeout": 2.0,
            },
        ) as (conn, proc):
            stderr_task = asyncio.create_task(self._drain_stderr(proc, stderr_chunks))
            session_id: str | None = None
            try:
                init_response = await asyncio.wait_for(
                    conn.initialize(
                        protocol_version=PROTOCOL_VERSION,
                        client_capabilities=ClientCapabilities(),
                        client_info=Implementation(
                            name="3pin", title="3PIN", version="0.1.0"
                        ),
                    ),
                    timeout=self._config.init_timeout_seconds,
                )
                session = await asyncio.wait_for(
                    conn.new_session(cwd=workspace, mcp_servers=[]),
                    timeout=self._config.init_timeout_seconds,
                )
                session_id = session.session_id
                model_option = next(
                    (
                        option
                        for option in (session.config_options or [])
                        if getattr(option, "id", None) == "model"
                        and getattr(option, "type", None) == "select"
                    ),
                    None,
                )
                if model_option is None:
                    return []

                choices: list[dict[str, str]] = []
                for item in getattr(model_option, "options", []):
                    nested = getattr(item, "options", None)
                    values = nested if isinstance(nested, list) else [item]
                    for value in values:
                        option_value = getattr(value, "value", None)
                        option_name = getattr(value, "name", None)
                        if isinstance(option_value, str) and isinstance(option_name, str):
                            choices.append({"value": option_value, "name": option_name})
                return choices
            finally:
                if session_id is not None:
                    agent_caps = init_response.agent_capabilities
                    session_caps = agent_caps.session_capabilities if agent_caps else None
                    if session_caps is not None and session_caps.close is not None:
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(
                                conn.close_session(session_id=session_id),
                                timeout=self._config.stop_timeout_seconds,
                            )
                if stderr_task is not None:
                    stderr_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await stderr_task

    async def _run_session(
        self,
        *,
        prompt: str,
        workspace: str,
        settings: AgentSettings,
        agent_session_id: str | None,
        thread_id: str,
        run_id: str,
    ) -> None:
        """Execute ACP initialize -> new_session -> prompt lifecycle and emit events."""
        stderr_chunks: list[str] = []
        stderr_task: asyncio.Task[None] | None = None

        try:
            executable = resolve_command(self._config.command)
            args = [*self._config.args, *settings.extra_args]
            client = _AdapterAcpClient(
                self._queue,
                thread_id=thread_id,
                run_id=run_id,
                workspace=workspace,
                supports_approvals=self.capabilities.supports_approvals,
                approval_timeout_seconds=self._config.approval_timeout_seconds,
                pending_permissions=self._pending_permissions,
                resolved_permission_ids=self._resolved_permission_ids,
                permission_policy=self._permission_policy,
            )
            proc_env = build_agent_env(self._config.env)

            async with spawn_agent_process(
                client,
                executable,
                *args,
                env=proc_env,
                cwd=workspace,
                transport_kwargs={
                    "limit": DEFAULT_STDIO_BUFFER_LIMIT_BYTES,
                    "shutdown_timeout": 2.0,
                },
            ) as (conn, proc):
                self._conn = conn
                self._process = proc
                stderr_task = asyncio.create_task(self._drain_stderr(proc, stderr_chunks))

                init_response = await asyncio.wait_for(
                    conn.initialize(
                        protocol_version=PROTOCOL_VERSION,
                        client_capabilities=ClientCapabilities(),
                        client_info=Implementation(name="3pin", title="3PIN", version="0.1.0"),
                    ),
                    timeout=self._config.init_timeout_seconds,
                )

                await self._queue.put(
                    AgentEvent(
                        thread_id=thread_id,
                        run_id=run_id,
                        type=AgentEventType.STATUS,
                        text=f"Connected to {self.display_name}",
                    )
                )

                resumed_context = False
                if agent_session_id is not None and self.capabilities.supports_resume:
                    agent_caps = init_response.agent_capabilities
                    session_caps = agent_caps.session_capabilities if agent_caps else None
                    if session_caps is not None and session_caps.resume is not None:
                        try:
                            await asyncio.wait_for(
                                conn.resume_session(
                                    session_id=agent_session_id,
                                    cwd=workspace,
                                    mcp_servers=[],
                                ),
                                timeout=self._config.init_timeout_seconds,
                            )
                            self._session_id = agent_session_id
                            resumed_context = True
                        except Exception:
                            resumed_context = False

                if not resumed_context:
                    session = await asyncio.wait_for(
                        conn.new_session(cwd=workspace),
                        timeout=self._config.init_timeout_seconds,
                    )
                    self._session_id = session.session_id

                if agent_session_id is not None:
                    context_status = (
                        "Resumed prior agent context."
                        if resumed_context
                        else "Could not resume prior context; started a new session."
                    )
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.STATUS,
                            text=context_status,
                        )
                    )

                if settings.model is not None:
                    model_response = await asyncio.wait_for(
                        conn.set_config_option(
                            config_id="model",
                            session_id=self._session_id,
                            value=settings.model,
                        ),
                        timeout=self._config.init_timeout_seconds,
                    )
                    model_option = next(
                        (
                            option
                            for option in (model_response.config_options or [])
                            if getattr(option, "id", None) == "model"
                        ),
                        None,
                    )
                    current_model = getattr(model_option, "current_value", None)
                    if current_model != settings.model:
                        raise RuntimeError(
                            f"Agent did not apply selected model {settings.model!r}"
                        )
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.STATUS,
                            text=f"Using model {settings.model}",
                        )
                    )

                if self._stop_requested:
                    await self._send_cancel()
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.DONE,
                            metadata={"stop_reason": "cancelled"},
                        )
                    )
                    return

                response = await asyncio.wait_for(
                    conn.prompt(
                        session_id=self._session_id,
                        prompt=[TextContentBlock(text=prompt)],
                    ),
                    timeout=float(settings.timeout_seconds),
                )

                usage_metadata = _extract_usage_metadata(response)
                if response.stop_reason == "cancelled":
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.STATUS,
                            text="Run cancelled",
                        )
                    )
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.DONE,
                            metadata={
                                "stop_reason": response.stop_reason,
                                **usage_metadata,
                            },
                        )
                    )
                elif response.stop_reason == "refusal":
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.ERROR,
                            text="Agent refused the prompt.",
                            is_error=True,
                        )
                    )
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.DONE,
                            is_error=True,
                            metadata={
                                "stop_reason": response.stop_reason,
                                **usage_metadata,
                            },
                        )
                    )
                else:
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.DONE,
                            metadata={
                                "stop_reason": response.stop_reason,
                                **usage_metadata,
                            },
                        )
                    )
        except asyncio.CancelledError:
            if not self._stop_requested:
                await self._queue.put(
                    AgentEvent(
                        thread_id=thread_id,
                        run_id=run_id,
                        type=AgentEventType.ERROR,
                        text="Agent task was cancelled.",
                        is_error=True,
                    )
                )
            await self._queue.put(
                AgentEvent(
                    thread_id=thread_id,
                    run_id=run_id,
                    type=AgentEventType.DONE,
                    is_error=not self._stop_requested,
                    metadata={"stop_reason": "cancelled"},
                )
            )
        except TimeoutError:
            await self._send_cancel()
            await self._queue.put(
                AgentEvent(
                    thread_id=thread_id,
                    run_id=run_id,
                    type=AgentEventType.ERROR,
                    text="Agent timed out waiting for response.",
                    is_error=True,
                )
            )
            await self._queue.put(
                AgentEvent(
                    thread_id=thread_id,
                    run_id=run_id,
                    type=AgentEventType.DONE,
                    is_error=True,
                    metadata={"stop_reason": "timeout"},
                )
            )
        except Exception as exc:
            if stderr_task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(stderr_task, timeout=0.5)
            stderr_tail = "".join(stderr_chunks).strip()
            detail = f"{exc} | stderr: {stderr_tail}" if stderr_tail else str(exc)
            await self._queue.put(
                AgentEvent(
                    thread_id=thread_id,
                    run_id=run_id,
                    type=AgentEventType.ERROR,
                    text=detail,
                    is_error=True,
                )
            )
            await self._queue.put(
                AgentEvent(
                    thread_id=thread_id,
                    run_id=run_id,
                    type=AgentEventType.DONE,
                    is_error=True,
                )
            )
        finally:
            if stderr_task is not None and not stderr_task.done():
                stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await stderr_task
            self._conn = None
            self._process = None
            await self._queue.put(None)

    async def _send_cancel(self) -> None:
        """Best-effort ACP session/cancel notification."""
        if self._conn is not None and self._session_id is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._conn.cancel(session_id=self._session_id), timeout=1.0)

    async def stream_events(self) -> AsyncIterator[AgentEvent]:
        """Yield mapped AgentEvent items until the ACP session completes."""
        if not self._started:
            raise RuntimeError("AcpAdapter.start() must be called before stream_events()")

        while True:
            event = await self._queue.get()
            if event is None:
                break
            yield event

        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def resolve_permission(
        self, request_id: str, decision: Literal["approve", "decline"]
    ) -> None:
        """Resolve an in-flight ACP permission request Future."""
        pending = self._pending_permissions.get(request_id)
        if pending is None:
            if request_id in self._resolved_permission_ids:
                raise PermissionAlreadyResolvedError(
                    f"Approval request already answered: {request_id}"
                )
            raise PermissionNotFoundError(f"Unknown approval request: {request_id}")
        if pending.future.done():
            raise PermissionAlreadyResolvedError(
                f"Approval request already answered: {request_id}"
            )
        pending.future.set_result(decision)

    async def stop(self) -> None:
        """Cancel any pending permission requests, send ACP cancel, and exit cleanly."""
        self._stop_requested = True
        for req_id, pending in list(self._pending_permissions.items()):
            self._pending_permissions.pop(req_id, None)
            self._resolved_permission_ids.add(req_id)
            if not pending.future.done():
                pending.future.set_result("cancel")

        await self._send_cancel()

        if self._task is None or self._task.done():
            return

        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=self._config.stop_timeout_seconds)
        except TimeoutError:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task

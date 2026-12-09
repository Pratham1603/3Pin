import asyncio
import contextlib
import json
import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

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
    AvailableCommandsUpdate,
    ClientCapabilities,
    ContentToolCallContent,
    DeniedOutcome,
    FileEditToolCallContent,
    Implementation,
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


def map_acp_update_to_events(
    update: Any,
    *,
    thread_id: str,
    run_id: str,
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


def parse_acp_notification(
    raw: str | dict[str, Any],
    *,
    thread_id: str,
    run_id: str,
) -> list[AgentEvent]:
    """Parse a raw JSON-RPC `session/update` message or params dict into AgentEvents."""
    data = json.loads(raw) if isinstance(raw, str) else raw
    params = data.get("params", data) if isinstance(data, dict) else data
    notification = SessionNotification.model_validate(params)
    return map_acp_update_to_events(notification.update, thread_id=thread_id, run_id=run_id)


class _AdapterAcpClient(Client):
    """ACP Client callback receiver forwarding updates into the adapter queue."""

    def __init__(
        self,
        queue: asyncio.Queue[AgentEvent | None],
        *,
        thread_id: str,
        run_id: str,
    ) -> None:
        self._queue = queue
        self._thread_id = thread_id
        self._run_id = run_id

    def on_connect(self, conn: Any) -> None:
        pass

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        for event in map_acp_update_to_events(update, thread_id=self._thread_id, run_id=self._run_id):
            await self._queue.put(event)

    async def request_permission(
        self,
        session_id: str,
        tool_call: Any,
        options: list[Any],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        # Approvals are not wired yet; deny immediately so the agent never blocks on input.
        tool_name = (
            getattr(tool_call, "name", None)
            or getattr(tool_call, "title", None)
            or "permission"
        )
        tool_call_id = getattr(tool_call, "tool_call_id", None)
        await self._queue.put(
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.TOOL_END,
                tool_name=tool_name,
                tool_output="Permission denied (approvals are not enabled).",
                text=f"Denied: {tool_name}",
                is_error=True,
                metadata={
                    "denied": True,
                    "tool_call_id": tool_call_id,
                },
            )
        )
        return RequestPermissionResponse(outcome=DeniedOutcome())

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

    def __init__(self, config: AcpAgentConfig) -> None:
        self._config = config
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

    async def start(
        self,
        prompt: str,
        workspace: str,
        settings: AgentSettings,
        *,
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
        self._task = asyncio.create_task(
            self._run_session(prompt=prompt, workspace=workspace, settings=settings, thread_id=thread_id, run_id=run_id)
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

    async def _run_session(
        self,
        *,
        prompt: str,
        workspace: str,
        settings: AgentSettings,
        thread_id: str,
        run_id: str,
    ) -> None:
        """Execute ACP initialize -> new_session -> prompt lifecycle and emit events."""
        stderr_chunks: list[str] = []
        stderr_task: asyncio.Task[None] | None = None

        try:
            executable = resolve_command(self._config.command)
            args = [*self._config.args, *settings.extra_args]
            client = _AdapterAcpClient(self._queue, thread_id=thread_id, run_id=run_id)
            proc_env = dict(os.environ)
            proc_env.update(self._config.env)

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

                await asyncio.wait_for(
                    conn.initialize(
                        protocol_version=PROTOCOL_VERSION,
                        client_capabilities=ClientCapabilities(),
                        client_info=Implementation(name="agenthub", title="AgentHub", version="0.1.0"),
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

                session = await asyncio.wait_for(
                    conn.new_session(cwd=workspace),
                    timeout=self._config.init_timeout_seconds,
                )
                self._session_id = session.session_id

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
                        session_id=session.session_id,
                        prompt=[TextContentBlock(text=prompt)],
                    ),
                    timeout=float(settings.timeout_seconds),
                )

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
                            metadata={"stop_reason": response.stop_reason},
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
                            metadata={"stop_reason": response.stop_reason},
                        )
                    )
                else:
                    await self._queue.put(
                        AgentEvent(
                            thread_id=thread_id,
                            run_id=run_id,
                            type=AgentEventType.DONE,
                            metadata={"stop_reason": response.stop_reason},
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

    async def stop(self) -> None:
        """Send ACP session/cancel and ensure the subprocess exits cleanly."""
        self._stop_requested = True
        await self._send_cancel()

        if self._task is None or self._task.done():
            return

        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=self._config.stop_timeout_seconds)
        except TimeoutError:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task

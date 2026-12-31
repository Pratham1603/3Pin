"""Capture raw ACP JSON-RPC messages from a registered ACP agent into a JSONL fixture."""

import argparse
import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from acp import (  # noqa: E402
    PROTOCOL_VERSION,
    Client,
    RequestError,
    RequestPermissionResponse,
    spawn_agent_process,
)
from acp.connection import StreamEvent  # noqa: E402
from acp.core import DEFAULT_STDIO_BUFFER_LIMIT_BYTES  # noqa: E402
from acp.schema import (  # noqa: E402
    AllowedOutcome,
    ClientCapabilities,
    DeniedOutcome,
    Implementation,
    InitialSessionConfigOption2,
    TextContentBlock,
)

from backend.app.agents import (  # noqa: E402
    build_agent_env,
    create_default_registry,
    resolve_command,
)


class _CaptureClient(Client):
    """Minimal ACP Client handler used during session capture."""

    def __init__(self, decision: str = "cancelled") -> None:
        self._decision = decision

    def on_connect(self, conn: Any) -> None:
        pass

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        kind = getattr(update, "session_update", type(update).__name__)
        print(f"[session/update] {kind}", flush=True)

    async def request_permission(
        self,
        session_id: str,
        tool_call: Any,
        options: list[Any],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        tool_dump = (
            tool_call.model_dump(by_alias=True, exclude_none=True)
            if hasattr(tool_call, "model_dump")
            else str(tool_call)
        )
        options_dump = [
            opt.model_dump(by_alias=True, exclude_none=True)
            if hasattr(opt, "model_dump")
            else str(opt)
            for opt in options
        ]
        if self._decision == "reject":
            reject_id = next(
                (
                    opt.option_id
                    for opt in options
                    if getattr(opt, "kind", None) == "reject_once"
                    or getattr(opt, "option_id", None) == "reject"
                ),
                "reject",
            )
            response = RequestPermissionResponse(
                outcome=AllowedOutcome(option_id=reject_id)
            )
        elif self._decision == "once":
            once_id = next(
                (
                    opt.option_id
                    for opt in options
                    if getattr(opt, "kind", None) == "allow_once"
                    or getattr(opt, "option_id", None) == "once"
                ),
                "once",
            )
            response = RequestPermissionResponse(
                outcome=AllowedOutcome(option_id=once_id)
            )
        else:
            response = RequestPermissionResponse(outcome=DeniedOutcome())
        print(
            "[request_permission]\n"
            f"  session_id={session_id}\n"
            f"  tool_call={json.dumps(tool_dump, ensure_ascii=False)}\n"
            f"  options={json.dumps(options_dump, ensure_ascii=False)}\n"
            f"  response={response.model_dump_json(by_alias=True, exclude_none=True)}",
            flush=True,
        )
        return response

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


async def _drain_stderr(proc: asyncio.subprocess.Process) -> None:
    if proc.stderr is None:
        return
    try:
        while True:
            line = await proc.stderr.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").rstrip()
            if text:
                print(f"[agent stderr] {text}", file=sys.stderr, flush=True)
    except Exception:
        pass


async def capture_session(
    *,
    agent_id: str,
    workspace: Path,
    prompt: str,
    resume_prompt: str | None = None,
    model: str | None = None,
    set_model_option: bool = False,
    output_path: Path,
    timeout_seconds: float,
    ask_permissions: bool = False,
    decision: str = "cancelled",
    command: str | None = None,
    agent_args: list[str] | None = None,
) -> int:
    """Capture a new prompt, and optionally resume that session for a second prompt."""
    if not workspace.is_dir():
        raise FileNotFoundError(f"Workspace folder does not exist: {workspace}")

    if command is not None:
        executable = resolve_command(command)
        args = list(agent_args or [])
        extra_env: dict[str, str] = {}
    else:
        registry = create_default_registry()
        config = registry.get_acp_config(agent_id)
        if config is None:
            raise ValueError(
                f"Agent '{agent_id}' is not an ACP agent in the registry; "
                "pass --command and --arg to capture it before registration"
            )
        executable = resolve_command(config.command)
        args = list(config.args)
        extra_env = dict(config.env)

    proc_env = build_agent_env(extra_env)
    if ask_permissions and agent_id == "opencode":
        proc_env["OPENCODE_PERMISSION"] = '{"edit":"ask","bash":"ask"}'

    recorded: list[dict[str, Any]] = []

    def observer(event: StreamEvent) -> None:
        recorded.append(
            {
                "direction": event.direction.value,
                "message": event.message,
            }
        )

    async def _run_connection(
        prompt_text: str,
        *,
        resume_session_id: str | None = None,
        selected_model: str | None = None,
    ) -> str:
        async with spawn_agent_process(
            _CaptureClient(decision=decision),
            executable,
            *args,
            env=proc_env,
            cwd=str(workspace),
            transport_kwargs={
                "limit": DEFAULT_STDIO_BUFFER_LIMIT_BYTES,
                "shutdown_timeout": 2.0,
            },
            observers=[observer],
        ) as (conn, proc):
            stderr_task = asyncio.create_task(_drain_stderr(proc))
            try:
                init_resp = await conn.initialize(
                    protocol_version=PROTOCOL_VERSION,
                    client_capabilities=ClientCapabilities(),
                    client_info=Implementation(
                        name="3pin-capture",
                        title="3PIN Capture",
                        version="0.1.0",
                    ),
                )
                print(f"[initialize] protocol_version={init_resp.protocol_version}", flush=True)

                if resume_session_id is None:
                    sess_resp = await conn.new_session(
                        cwd=str(workspace),
                        mcp_servers=[],
                        config_options=(
                            [InitialSessionConfigOption2(config_id="model", value=model)]
                            if model is not None
                            else None
                        ),
                    )
                    session_id = sess_resp.session_id
                    model_option = next(
                        (
                            option
                            for option in (sess_resp.config_options or [])
                            if getattr(option, "id", None) == "model"
                        ),
                        None,
                    )
                    current_model = getattr(model_option, "current_value", None)
                    print(
                        f"[new_session] session_id={session_id} "
                        f"model_requested={model!r} model_current={current_model!r}",
                        flush=True,
                    )
                    if set_model_option and selected_model is not None:
                        try:
                            option_response = await conn.set_config_option(
                                config_id="model",
                                session_id=session_id,
                                value=selected_model,
                            )
                            updated_model_option = next(
                                (
                                    option
                                    for option in (option_response.config_options or [])
                                    if getattr(option, "id", None) == "model"
                                ),
                                None,
                            )
                            updated_model = getattr(
                                updated_model_option, "current_value", None
                            )
                            print(
                                f"[set_model_option] requested={selected_model!r} "
                                f"model_current={updated_model!r}",
                                flush=True,
                            )
                        except Exception as exc:
                            print(
                                "[set_model_option] failed: "
                                f"{type(exc).__name__}: {exc}",
                                flush=True,
                            )
                else:
                    agent_caps = init_resp.agent_capabilities
                    session_caps = agent_caps.session_capabilities if agent_caps else None
                    if session_caps is None or session_caps.resume is None:
                        raise RuntimeError(
                            "Agent did not advertise sessionCapabilities.resume"
                        )
                    session_id = resume_session_id
                    await conn.resume_session(
                        session_id=session_id,
                        cwd=str(workspace),
                        mcp_servers=[],
                    )
                    print(f"[resume_session] session_id={session_id}", flush=True)

                prompt_resp = await conn.prompt(
                    session_id=session_id,
                    prompt=[TextContentBlock(text=prompt_text)],
                )
                print(f"[prompt] stop_reason={prompt_resp.stop_reason}", flush=True)
                return session_id
            finally:
                stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await stderr_task

    async def _run() -> None:
        session_id = await _run_connection(prompt, selected_model=model)
        if resume_prompt is not None:
            await _run_connection(resume_prompt, resume_session_id=session_id)

    try:
        await asyncio.wait_for(_run(), timeout=timeout_seconds)
    finally:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8") as fh:
            for item in recorded:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")

    print(f"Saved {len(recorded)} raw ACP messages to {output_path}", flush=True)
    return len(recorded)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Capture raw ACP protocol messages from a registered ACP agent."
    )
    parser.add_argument("--agent", default="opencode", help="Registry ID of the ACP agent")
    parser.add_argument("--workspace", required=True, help="Workspace folder path for the session")
    parser.add_argument("--prompt", required=True, help="Prompt text to send")
    parser.add_argument(
        "--resume-prompt",
        help="Optional second prompt sent after reconnecting with session/resume",
    )
    parser.add_argument(
        "--model",
        help="Optional model config value sent as an initial session option",
    )
    parser.add_argument(
        "--set-model-option",
        action="store_true",
        help="Also call session/set_config_option after session/new",
    )
    parser.add_argument(
        "--name",
        required=True,
        help="Fixture base name (saved to backend/tests/fixtures/acp/<name>.jsonl)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Hard timeout in seconds (default: 120)",
    )
    parser.add_argument(
        "--ask-permissions",
        action="store_true",
        help=(
            'Set OPENCODE_PERMISSION={"edit":"ask","bash":"ask"} for OpenCode '
            "captures"
        ),
    )
    parser.add_argument(
        "--decision",
        choices=["cancelled", "reject", "once"],
        default="cancelled",
        help="How to answer session/request_permission (default: cancelled)",
    )
    parser.add_argument(
        "--command",
        help=(
            "Override the registry command with an executable path/name "
            "(for capturing an agent before registration)"
        ),
    )
    parser.add_argument(
        "--arg",
        dest="agent_args",
        action="append",
        default=None,
        help=(
            "Agent argument when --command is used; repeat for each argument "
            "(for example: --arg=acp --arg=--process-per-session)"
        ),
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    safe_name = Path(args.name).name
    if not safe_name or safe_name != args.name or safe_name in (".", ".."):
        raise SystemExit(f"Invalid fixture name: {args.name}")

    output_path = REPO_ROOT / "backend" / "tests" / "fixtures" / "acp" / f"{safe_name}.jsonl"
    asyncio.run(
        capture_session(
            agent_id=args.agent,
            workspace=Path(args.workspace).expanduser().resolve(),
            prompt=args.prompt,
            resume_prompt=args.resume_prompt,
            model=args.model,
            set_model_option=args.set_model_option,
            output_path=output_path,
            timeout_seconds=args.timeout,
            ask_permissions=args.ask_permissions,
            decision=args.decision,
            command=args.command,
            agent_args=args.agent_args,
        )
    )


if __name__ == "__main__":
    main()

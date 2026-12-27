"""Tiny fake ACP agent subprocess used by Phase 2 tests."""

import asyncio
import sys
from typing import Any
from uuid import uuid4

from acp import (
    PROTOCOL_VERSION,
    Agent,
    InitializeResponse,
    NewSessionResponse,
    PromptResponse,
    RequestError,
    run_agent,
)
from acp.interfaces import Client
from acp.schema import (
    AgentMessageChunk,
    AgentPlanUpdate,
    AgentThoughtChunk,
    AgentCapabilities,
    ContentToolCallContent,
    PermissionOption,
    PlanEntry,
    ResumeSessionResponse,
    TextContentBlock,
    ToolCallLocation,
    ToolCallProgress,
    ToolCallStart,
    ToolCallUpdate,
    SessionCapabilities,
    SessionResumeCapabilities,
    SessionConfigOptionSelect,
    SessionConfigSelectOption,
    SessionConfigOptionsCapabilities,
    SetSessionConfigOptionResponse,
)


class FakeAcpAgent(Agent):
    """Scripted ACP agent answering initialize, new_session, prompt, and cancel."""

    def __init__(
        self,
        *,
        hang_init: bool = False,
        supports_resume: bool = False,
        fail_resume: bool = False,
        supports_model_selection: bool = False,
    ) -> None:
        self._hang_init = hang_init
        self._supports_resume = supports_resume
        self._fail_resume = fail_resume
        self._supports_model_selection = supports_model_selection
        self._conn: Client | None = None
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._models: dict[str, str] = {}

    def on_connect(self, conn: Client) -> None:
        self._conn = conn

    async def initialize(self, protocol_version: int, **kwargs: Any) -> InitializeResponse:
        if self._hang_init:
            await asyncio.sleep(30.0)
        capabilities = None
        if self._supports_resume or self._supports_model_selection:
            capabilities = AgentCapabilities(
                session_capabilities=SessionCapabilities(
                    resume=SessionResumeCapabilities() if self._supports_resume else None,
                    options=(
                        SessionConfigOptionsCapabilities()
                        if self._supports_model_selection
                        else None
                    ),
                )
            )
        return InitializeResponse(
            protocol_version=PROTOCOL_VERSION,
            agent_capabilities=capabilities,
        )

    async def new_session(self, cwd: str, **kwargs: Any) -> NewSessionResponse:
        session_id = uuid4().hex
        self._cancel_events[session_id] = asyncio.Event()
        config_options = None
        if self._supports_model_selection:
            self._models[session_id] = "fake/default"
            config_options = [self._model_option(session_id)]
        return NewSessionResponse(session_id=session_id, config_options=config_options)

    def _model_option(self, session_id: str) -> SessionConfigOptionSelect:
        return SessionConfigOptionSelect(
            id="model",
            name="Model",
            category="model",
            current_value=self._models[session_id],
            options=[
                SessionConfigSelectOption(value="fake/default", name="Fake Default"),
                SessionConfigSelectOption(value="fake/fast", name="Fake Fast"),
            ],
        )

    async def set_config_option(
        self, config_id: str, session_id: str, value: str | bool, **kwargs: Any
    ) -> SetSessionConfigOptionResponse:
        if not self._supports_model_selection or config_id != "model" or not isinstance(value, str):
            raise RequestError.method_not_found("session/set_config_option")
        if value not in {"fake/default", "fake/fast"}:
            raise RequestError.invalid_params("Unknown fake model")
        self._models[session_id] = value
        return SetSessionConfigOptionResponse(config_options=[self._model_option(session_id)])

    async def resume_session(
        self, session_id: str, cwd: str, **kwargs: Any
    ) -> ResumeSessionResponse:
        if self._fail_resume:
            raise RequestError.method_not_found("session/resume")
        self._cancel_events.setdefault(session_id, asyncio.Event())
        return ResumeSessionResponse()

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        event = self._cancel_events.get(session_id)
        if event is not None:
            event.set()

    async def prompt(self, session_id: str, prompt: list[Any], **kwargs: Any) -> PromptResponse:
        assert self._conn is not None
        text = " ".join(getattr(block, "text", "") for block in prompt)
        cancel_event = self._cancel_events.setdefault(session_id, asyncio.Event())

        if "[crash]" in text:
            sys.stderr.write("fake acp crash on stderr\n")
            sys.stderr.flush()
            sys.exit(1)

        if "[hang]" in text:
            await self._conn.session_update(
                session_id=session_id,
                update=AgentMessageChunk(content=TextContentBlock(text="Hanging before response...")),
            )
            await asyncio.sleep(30.0)
            return PromptResponse(stop_reason="end_turn")

        if "[slow]" in text:
            await self._conn.session_update(
                session_id=session_id,
                update=AgentMessageChunk(content=TextContentBlock(text="Starting slow work...")),
            )
            try:
                await asyncio.wait_for(cancel_event.wait(), timeout=10.0)
                return PromptResponse(stop_reason="cancelled")
            except TimeoutError:
                return PromptResponse(stop_reason="end_turn")

        if "[tool_fail]" in text:
            await self._conn.session_update(
                session_id=session_id,
                update=ToolCallStart(
                    tool_call_id="tc-real-fail",
                    title="bash",
                    kind="execute",
                    status="pending",
                ),
            )
            await self._conn.session_update(
                session_id=session_id,
                update=ToolCallProgress(
                    tool_call_id="tc-real-fail",
                    title="bash",
                    status="failed",
                    raw_output={"error": "Command failed with exit code 1"},
                ),
            )
            return PromptResponse(stop_reason="end_turn")

        if "[ask_reject_edit]" in text:
            perm_resp = await self._conn.request_permission(
                session_id=session_id,
                tool_call=ToolCallUpdate(
                    tool_call_id="tc-reject-edit",
                    title="edit",
                    kind="edit",
                    status="pending",
                    locations=[ToolCallLocation(path="README.md")],
                    raw_input={"filePath": "README.md"},
                ),
                options=[
                    PermissionOption(option_id="once", name="Allow once", kind="allow_once"),
                    PermissionOption(option_id="always", name="Always allow", kind="allow_always"),
                    PermissionOption(option_id="reject", name="Reject", kind="reject_once"),
                ],
            )
            opt_id = getattr(perm_resp.outcome, "option_id", None)
            if opt_id == "reject":
                await self._conn.session_update(
                    session_id=session_id,
                    update=ToolCallProgress(
                        tool_call_id="tc-reject-edit",
                        title="edit",
                        status="failed",
                        content=[
                            ContentToolCallContent(
                                content=TextContentBlock(
                                    text="The user rejected permission to use this specific tool call."
                                )
                            )
                        ],
                    ),
                )
            return PromptResponse(stop_reason="end_turn")

        if "[ask2]" in text:
            options = [
                PermissionOption(option_id="once", name="Allow once", kind="allow_once"),
                PermissionOption(option_id="always", name="Always allow", kind="allow_always"),
                PermissionOption(option_id="reject", name="Reject", kind="reject_once"),
            ]
            r1 = await self._conn.request_permission(
                session_id=session_id,
                tool_call=ToolCallUpdate(
                    tool_call_id="tc-ask-1",
                    title="echo step1",
                    kind="execute",
                    status="pending",
                    raw_input={"command": "echo step1"},
                ),
                options=options,
            )
            r2 = await self._conn.request_permission(
                session_id=session_id,
                tool_call=ToolCallUpdate(
                    tool_call_id="tc-ask-2",
                    title="edit",
                    kind="edit",
                    status="pending",
                    locations=[ToolCallLocation(path="README.md")],
                    raw_input={"filePath": "README.md"},
                ),
                options=options,
            )
            o1 = getattr(r1.outcome, "option_id", getattr(r1.outcome, "outcome", "unknown"))
            o2 = getattr(r2.outcome, "option_id", getattr(r2.outcome, "outcome", "unknown"))
            await self._conn.session_update(
                session_id=session_id,
                update=AgentMessageChunk(
                    content=TextContentBlock(text=f"Decisions: {o1}, {o2}")
                ),
            )
            return PromptResponse(stop_reason="end_turn")

        if "[ask]" in text:
            perm_resp = await self._conn.request_permission(
                session_id=session_id,
                tool_call=ToolCallUpdate(
                    tool_call_id="tc-ask",
                    title="Get-ChildItem README.md",
                    kind="execute",
                    status="pending",
                    raw_input={"command": "Get-ChildItem README.md"},
                ),
                options=[
                    PermissionOption(option_id="once", name="Allow once", kind="allow_once"),
                    PermissionOption(option_id="always", name="Always allow", kind="allow_always"),
                    PermissionOption(option_id="reject", name="Reject", kind="reject_once"),
                ],
            )
            outcome_name = getattr(perm_resp.outcome, "outcome", "unknown")
            option_id = getattr(perm_resp.outcome, "option_id", None)
            await self._conn.session_update(
                session_id=session_id,
                update=AgentMessageChunk(
                    content=TextContentBlock(
                        text=f"Permission outcome: {outcome_name} option={option_id}"
                    )
                ),
            )
            return PromptResponse(stop_reason="end_turn")

        if "[plan]" in text:
            await self._conn.session_update(
                session_id=session_id,
                update=AgentPlanUpdate(
                    entries=[PlanEntry(content="Inspect repo", status="in_progress", priority="medium")]
                ),
            )
            await self._conn.session_update(
                session_id=session_id,
                update=AgentThoughtChunk(content=TextContentBlock(text="Thinking through plan")),
            )

        await self._conn.session_update(
            session_id=session_id,
            update=ToolCallStart(
                tool_call_id="tc-1",
                title="Read README.md",
                name="read_file",
                kind="read",
                status="in_progress",
                raw_input={"path": "README.md"},
            ),
        )
        await self._conn.session_update(
            session_id=session_id,
            update=ToolCallProgress(
                tool_call_id="tc-1",
                title="Read README.md",
                name="read_file",
                status="completed",
                content=[ContentToolCallContent(content=TextContentBlock(text="# 3PIN"))],
            ),
        )
        await self._conn.session_update(
            session_id=session_id,
            update=AgentMessageChunk(content=TextContentBlock(text="Hello from ACP. ")),
        )
        await self._conn.session_update(
            session_id=session_id,
            update=AgentMessageChunk(content=TextContentBlock(text=f"Prompt was: {text}")),
        )
        return PromptResponse(stop_reason="end_turn")


if __name__ == "__main__":
    hang_init = "--hang-init" in sys.argv[1:]
    supports_resume = "--supports-resume" in sys.argv[1:]
    fail_resume = "--fail-resume" in sys.argv[1:]
    supports_model_selection = "--supports-model-selection" in sys.argv[1:]
    asyncio.run(
        run_agent(
            FakeAcpAgent(
                hang_init=hang_init,
                supports_resume=supports_resume,
                fail_resume=fail_resume,
                supports_model_selection=supports_model_selection,
            )
        )
    )

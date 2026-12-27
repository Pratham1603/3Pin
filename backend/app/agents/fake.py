import asyncio
from collections.abc import AsyncIterator

from backend.app.agents.base import AgentAdapter, AgentCapabilities
from backend.app.models import AgentEvent, AgentEventType, AgentSettings


class FakeAdapter(AgentAdapter):
    """Deterministic adapter emitting scripted events for tests and local UI development."""

    name = "fake"
    display_name = "Fake Agent"
    capabilities = AgentCapabilities(
        supports_streaming=True,
        supports_stop=True,
        supports_approvals=False,
        supports_model_selection=True,
        supports_resume=False,
    )

    def __init__(
        self,
        *,
        step_delay: float = 0.05,
        scripted_events: list[AgentEvent] | None = None,
    ) -> None:
        self._step_delay = step_delay
        self._scripted_events = scripted_events
        self._prompt: str = ""
        self._workspace: str = "."
        self._settings: AgentSettings = AgentSettings()
        self._thread_id: str = "default"
        self._run_id: str = "default"
        self._started: bool = False
        self._stop_event = asyncio.Event()

    async def get_model_options(self, workspace: str) -> list[dict[str, str]]:
        """Return deterministic choices for exercising the model picker."""
        return [
            {"value": "fake/default", "name": "Fake Default"},
            {"value": "fake/fast", "name": "Fake Fast"},
        ]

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
        """Prepare a scripted run without spawning an external process."""
        self._prompt = prompt
        self._workspace = workspace
        self._settings = settings
        self._thread_id = thread_id
        self._run_id = run_id
        self._stop_event.clear()
        self._started = True

    def _default_events(self) -> list[AgentEvent]:
        """Build a short realistic sequence of events for the given prompt."""
        if "[error]" in self._prompt.lower():
            return [
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.STATUS,
                    text=f"Running Fake Agent in {self._workspace}",
                ),
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.ERROR,
                    text="Simulated FakeAdapter error",
                    is_error=True,
                ),
                AgentEvent(
                    thread_id=self._thread_id,
                    run_id=self._run_id,
                    type=AgentEventType.DONE,
                    is_error=True,
                ),
            ]

        model_note = f" (model: {self._settings.model})" if self._settings.model else ""
        return [
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.STATUS,
                text=f"Starting Fake Agent{model_note} in {self._workspace}",
            ),
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.TOOL_START,
                tool_name="read_file",
                tool_input={"path": "README.md"},
            ),
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.TOOL_END,
                tool_name="read_file",
                tool_output="Read README.md successfully.",
            ),
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.TEXT,
                text=f"Fake response for: {self._prompt}\n",
            ),
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.TEXT,
                text="All scripted steps completed.",
            ),
            AgentEvent(
                thread_id=self._thread_id,
                run_id=self._run_id,
                type=AgentEventType.DONE,
            ),
        ]

    async def stream_events(self) -> AsyncIterator[AgentEvent]:
        """Yield scripted events with small delays until completion or stop."""
        if not self._started:
            raise RuntimeError("FakeAdapter.start() must be called before stream_events()")

        events = self._scripted_events if self._scripted_events is not None else self._default_events()
        for event in events:
            if self._stop_event.is_set():
                return
            if self._step_delay > 0:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self._step_delay)
                    return
                except TimeoutError:
                    pass
            yield event

    async def stop(self) -> None:
        """Signal the active scripted stream to stop promptly."""
        self._stop_event.set()

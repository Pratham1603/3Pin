import json
from pathlib import Path
from typing import Any

from streamlit.testing.v1 import AppTest

from ui.api_client import ApiClientError
from backend.app.agents import parse_acp_permission_request

APP_PATH = str(Path(__file__).resolve().parents[2] / "ui" / "app.py")
EDIT_PERMISSION_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "acp"
    / "opencode_edit_reject_direct.jsonl"
)


def _captured_edit_permission_event(*, include_content: bool = True) -> dict[str, Any]:
    for line in EDIT_PERMISSION_FIXTURE.read_text(encoding="utf-8").splitlines():
        message = json.loads(line)["message"]
        if message.get("method") == "session/request_permission":
            event = parse_acp_permission_request(
                message, thread_id="t1", run_id="run-1", request_id="req-edit-ui"
            )
            if not include_content:
                permission = event.metadata["permission"]
                permission["raw_details"].pop("content", None)
                permission["raw_details"].get("rawInput", {}).pop("diff", None)
            return event.model_dump(mode="json")
    raise AssertionError("Captured fixture has no permission request")


class _FakeApiClient:
    """In-memory mock matching ThreePinClient for Streamlit AppTest."""

    def __init__(
        self,
        *,
        fail_on_load: bool = False,
        fail_status_code: int | None = None,
        is_git_repo: bool = True,
    ) -> None:
        self.fail_on_load = fail_on_load
        self.fail_status_code = fail_status_code
        self.is_git_repo = is_git_repo
        self.api_token: str | None = None
        self.agents: list[dict[str, Any]] = [
            {
                "name": "fake",
                "display_name": "Fake Agent",
                "capabilities": {
                    "supports_streaming": True,
                    "supports_stop": True,
                    "supports_model_selection": True,
                },
                "available": True,
            }
        ]
        self.threads: dict[str, dict[str, Any]] = {
            "t1": {
                "id": "t1",
                "title": "Fix login bug",
                "agent": "fake",
                "workspace": ".",
                "status": "idle",
                "active_run_id": None,
                "agent_session_id": None,
                "settings": {"model": None, "timeout_seconds": 600, "extra_args": []},
                "last_error": None,
                "messages": [
                    {"role": "user", "content": "Hello agent"},
                    {"role": "assistant", "content": "Hello user"},
                ],
            }
        }
        self.sent_messages: list[tuple[str, str]] = []
        self.approval_decisions: list[tuple[str, str, str]] = []
        self.new_conversation_calls: list[str] = []
        self.deleted_thread_ids: list[str] = []
        self.pending_event_mode = "default"
        self.agent_status_calls = 0

    def set_api_token(self, token: str | None) -> None:
        self.api_token = token.strip() if token and token.strip() else None
        if self.api_token == "valid-token":
            self.fail_on_load = False

    def list_agents(self) -> list[dict[str, Any]]:
        if self.fail_on_load:
            if self.fail_status_code == 401:
                raise ApiClientError(
                    "Authentication failed: missing or invalid API token.",
                    status_code=401,
                )
            raise ApiClientError("Cannot reach 3PIN backend at http://127.0.0.1:8000.")
        return self.agents

    def agent_status(self) -> list[dict[str, Any]]:
        self.agent_status_calls += 1
        return [
            {
                "name": "fake",
                "display_name": "Fake Agent",
                "installed": True,
                "version": "Built in",
                "logged_in": True,
                "login_hint": "No sign-in is required for the built-in agent.",
                "works": "not_tested",
            }
        ]

    def list_threads(self, *, limit: int = 100) -> list[dict[str, Any]]:
        return list(self.threads.values())[:limit]

    def get_thread(self, thread_id: str) -> dict[str, Any]:
        return self.threads[thread_id]

    def get_model_options(self, thread_id: str) -> list[dict[str, str]]:
        return [
            {"value": "fake/default", "name": "Fake Default"},
            {"value": "fake/fast", "name": "Fake Fast"},
        ]

    def create_thread(
        self, *, title: str = "New thread", agent: str = "fake", workspace: str = "."
    ) -> dict[str, Any]:
        tid = f"t{len(self.threads) + 1}"
        thread = {
            "id": tid,
            "title": title,
            "agent": agent,
            "workspace": workspace,
            "settings": {"model": None, "timeout_seconds": 600, "extra_args": []},
            "status": "idle",
            "active_run_id": None,
            "last_error": None,
            "messages": [],
        }
        self.threads[tid] = thread
        return thread

    def update_thread(self, thread_id: str, **kwargs: Any) -> dict[str, Any]:
        for k, v in kwargs.items():
            if v is not None:
                self.threads[thread_id][k] = v
        return self.threads[thread_id]

    def delete_thread(self, thread_id: str) -> None:
        self.deleted_thread_ids.append(thread_id)
        self.threads.pop(thread_id, None)

    def send_message(self, thread_id: str, content: str) -> dict[str, Any]:
        self.sent_messages.append((thread_id, content))
        self.threads[thread_id]["messages"].append({"role": "user", "content": content})
        self.threads[thread_id]["status"] = "running"
        self.threads[thread_id]["active_run_id"] = "run-1"
        return {"thread_id": thread_id, "run_id": "run-1"}

    def get_events(
        self, thread_id: str, *, after: str | None = None, limit: int = 200
    ) -> dict[str, Any]:
        if self.pending_event_mode in {"captured_edit", "edit_without_content"}:
            return {
                "thread_id": thread_id,
                "events": [
                    _captured_edit_permission_event(
                        include_content=self.pending_event_mode == "captured_edit"
                    )
                ],
                "last_id": "4-0",
            }
        if self.pending_event_mode == "usage":
            return {
                "thread_id": thread_id,
                "events": [
                    {
                        "id": "3-0",
                        "thread_id": thread_id,
                        "run_id": "run-1",
                        "type": "status",
                        "text": "Context usage: 9000/200000 tokens",
                        "metadata": {"kind": "usage"},
                    }
                ],
                "last_id": "3-0",
            }
        if self.pending_event_mode == "approval":
            return {
                "thread_id": thread_id,
                "events": [
                    {
                        "id": "2-0",
                        "thread_id": thread_id,
                        "run_id": "run-1",
                        "type": "permission_request",
                        "tool_name": "Get-ChildItem README.md",
                        "text": "Get-ChildItem README.md",
                        "metadata": {
                            "permission": {
                                "request_id": "req-ui-1",
                                "tool_kind": "execute",
                                "title": "Get-ChildItem README.md",
                                "summary": "Get-ChildItem README.md",
                                "file_paths": ["README.md"],
                                "raw_details": {
                                    "toolCallId": "tc-1",
                                    "kind": "execute",
                                    "rawInput": {"command": "Get-ChildItem README.md"},
                                },
                                "options": [
                                    {"option_id": "once", "kind": "allow_once", "name": "Allow once"},
                                    {"option_id": "reject", "kind": "reject_once", "name": "Reject"},
                                ],
                            }
                        },
                    }
                ],
                "last_id": "2-0",
            }
        return {
            "thread_id": thread_id,
            "events": [
                {
                    "id": "1-0",
                    "thread_id": thread_id,
                    "run_id": "run-1",
                    "type": "thought",
                    "text": "Checking files before responding...",
                },
                {
                    "id": "1-1",
                    "thread_id": thread_id,
                    "run_id": "run-1",
                    "type": "tool_end",
                    "tool_name": "edit",
                    "tool_output": "Permission denied (approvals are not enabled).",
                    "is_error": True,
                    "metadata": {"denied": True},
                },
            ],
            "last_id": "1-1",
        }

    def submit_approval(
        self, thread_id: str, request_id: str, decision: str
    ) -> dict[str, Any]:
        self.approval_decisions.append((thread_id, request_id, decision))
        self.threads[thread_id]["awaiting_approval"] = False
        self.threads[thread_id]["pending_approval"] = None
        return self.threads[thread_id]

    def stop_thread(self, thread_id: str) -> dict[str, Any]:
        self.threads[thread_id]["status"] = "stopped"
        self.threads[thread_id]["active_run_id"] = None
        return self.threads[thread_id]

    def new_conversation(self, thread_id: str) -> dict[str, Any]:
        self.new_conversation_calls.append(thread_id)
        self.threads[thread_id]["agent_session_id"] = None
        return self.threads[thread_id]

    def get_diff(self, thread_id: str) -> dict[str, Any]:
        if not self.is_git_repo:
            return {
                "is_git_repo": False,
                "diff": "",
                "untracked_files": [],
                "truncated": False,
            }
        return {
            "is_git_repo": True,
            "diff": "diff --git a/app.py b/app.py\n+print('hi')\n",
            "untracked_files": ["new_file.py"],
            "untracked_previews": {"new_file.py": "print('new')\n"},
            "untracked_skipped": {},
            "truncated": False,
        }


def test_streamlit_app_loads_and_shows_sidebar_tabs_and_changes() -> None:
    """Verify ui/app.py renders without exceptions, showing threads, chat, and git diff."""
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = _FakeApiClient()
    at.run()

    assert not at.exception
    assert any("Fix login bug" in h.value for h in at.header)
    assert any("+print('hi')" in c.value for c in at.code)
    preview = next(exp for exp in at.expander if exp.label == "new_file.py")
    assert preview.proto.expanded is False
    assert any(btn.label == "Refresh" for btn in at.button)
    assert len(at.sidebar.button) >= 2  # "+ New thread" + "t1"
    assert len(at.sidebar.selectbox) == 2
    assert len(at.sidebar.text_input) == 3
    assert len(at.chat_input) == 1


def test_streamlit_app_shows_friendly_message_when_not_a_git_repo() -> None:
    """Verify Changes tab displays a friendly info message when folder is not a git repo."""
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = _FakeApiClient(is_git_repo=False)
    at.run()

    assert not at.exception
    assert any("not a git repository" in info.value for info in at.info)


def test_streamlit_app_shows_agent_readiness_checks() -> None:
    """Setup tab shows Installed, Logged in, and Works for each registered agent."""
    at = AppTest.from_file(APP_PATH)
    fake_client = _FakeApiClient()
    at.session_state["api_client"] = fake_client

    at.run()

    assert not at.exception
    setup_tab = next(tab for tab in at.tabs if tab.label == "Setup")
    setup_values = [str(getattr(item, "value", "")) for item in setup_tab]
    assert any("Agent readiness" in value for value in setup_values)
    assert any("Installed" in value for value in setup_values)
    assert any("Logged in" in value for value in setup_values)
    assert any("Works" in value for value in setup_values)
    assert any("Not tested" in value for value in setup_values)
    assert fake_client.agent_status_calls == 1


def test_streamlit_app_setup_is_available_without_threads() -> None:
    """The Setup tab is available before a user creates their first thread."""
    fake_client = _FakeApiClient()
    fake_client.threads.clear()
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client

    at.run()

    assert not at.exception
    assert any(tab.label == "Setup" for tab in at.tabs)
    assert fake_client.agent_status_calls == 1


def test_streamlit_app_new_conversation_clears_agent_context() -> None:
    """The sidebar button clears saved agent context while keeping the thread."""
    fake_client = _FakeApiClient()
    fake_client.threads["t1"]["agent_session_id"] = "old-agent-session"
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client
    at.run()

    next(button for button in at.sidebar.button if button.label == "New conversation").click().run()

    assert not at.exception
    assert fake_client.new_conversation_calls == ["t1"]
    assert fake_client.threads["t1"]["agent_session_id"] is None


def test_streamlit_app_model_picker_saves_thread_setting() -> None:
    """The sidebar model picker is populated and stores the chosen thread model."""
    fake_client = _FakeApiClient()
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client
    at.run()

    model_picker = next(box for box in at.selectbox if box.label == "Model")
    assert "Fake Fast" in model_picker.options
    model_picker.set_value("fake/fast").run()

    assert fake_client.threads["t1"]["settings"]["model"] == "fake/fast"


def test_streamlit_app_confirms_before_deleting_thread() -> None:
    """The sidebar asks for confirmation before deleting a thread."""
    fake_client = _FakeApiClient()
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client
    at.run()
    actions = next(exp for exp in at.sidebar.expander if exp.label == "Thread actions")
    next(item for item in actions.text_input if item.label == "Thread name").set_value(
        "Renamed thread"
    ).run()
    actions = next(exp for exp in at.sidebar.expander if exp.label == "Thread actions")
    next(button for button in actions.button if button.label == "Save name").click().run()
    assert fake_client.threads["t1"]["title"] == "Renamed thread"
    actions = next(exp for exp in at.sidebar.expander if exp.label == "Thread actions")

    next(button for button in actions.button if button.label == "Delete thread").click().run()
    assert not fake_client.deleted_thread_ids
    assert any(
        "uncommitted changes block deletion" in warning.value for warning in at.warning
    )
    actions = next(exp for exp in at.sidebar.expander if exp.label == "Thread actions")
    assert any(button.label == "Confirm delete" for button in actions.button)

    next(button for button in actions.button if button.label == "Confirm delete").click().run()
    assert fake_client.deleted_thread_ids == ["t1"]


def test_streamlit_app_search_filters_thread_list() -> None:
    """The sidebar search filters thread buttons without changing the open thread."""
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = _FakeApiClient()
    at.run()

    next(item for item in at.sidebar.text_input if item.label == "Search threads").set_value(
        "missing"
    ).run()

    assert not at.exception
    assert any(caption.value == "No matching threads." for caption in at.sidebar.caption)
    assert at.session_state["selected_thread_id"] == "t1"


def test_streamlit_app_shows_worktree_binding_and_locks_source_path() -> None:
    """Managed threads identify their worktree and keep the source selector pinned."""
    fake_client = _FakeApiClient()
    fake_client.threads["t1"].update(
        {
            "workspace": r"C:\Users\Pratham\3pin-worktrees\repo\t1",
            "source_workspace": r"C:\Users\Pratham\sample-project",
            "workspace_mode": "worktree",
            "worktree_path": r"C:\Users\Pratham\3pin-worktrees\repo\t1",
            "worktree_branch": "3pin/thread/t1",
        }
    )
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client

    at.run()

    assert not at.exception
    project_folder = next(
        item for item in at.sidebar.text_input if item.label == "Project folder"
    )
    assert project_folder.proto.disabled is True
    assert any("Isolated worktree" in item.value for item in at.sidebar.caption)


def test_streamlit_app_renders_markdown_in_persisted_messages() -> None:
    """Persisted assistant content keeps Streamlit Markdown formatting."""
    fake_client = _FakeApiClient()
    fake_client.threads["t1"]["messages"][1]["content"] = "**Hello user**"
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client

    at.run()

    assert not at.exception
    assert any(item.value == "**Hello user**" for item in at.markdown)


def test_streamlit_app_shows_usage_status_caption() -> None:
    """Usage status events are visible in the live output area."""
    fake_client = _FakeApiClient()
    fake_client.pending_event_mode = "usage"
    fake_client.threads["t1"]["status"] = "running"
    fake_client.threads["t1"]["active_run_id"] = "run-1"
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client

    at.run()

    assert not at.exception
    assert any(
        item.value == "Context usage: 9000/200000 tokens" for item in at.caption
    )


def test_streamlit_app_creates_thread_and_submits_message() -> None:
    """Verify clicking + New thread creates a thread and chat_input sends a prompt."""
    fake_client = _FakeApiClient()
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client
    at.run()

    # Click "+ New thread"
    at.sidebar.button[0].click().run()
    assert not at.exception
    assert len(fake_client.threads) == 2
    assert at.session_state["selected_thread_id"] == "t2"

    # Submit a prompt in the new thread
    at.chat_input[0].set_value("Build tests").run()
    assert not at.exception
    assert fake_client.sent_messages == [("t2", "Build tests")]
    # Thread is now running, so Stop button is visible
    assert any(btn.label == "Stop" for btn in at.button)
    assert any("Stuck? Stop and retry" in caption.value for caption in at.caption)
    # Collapsed Thinking expander and DECLINED tool result render cleanly
    assert any(exp.label == "Thinking..." and exp.proto.expanded is False for exp in at.expander)
    assert any("DECLINED" in md.value and "edit" in md.value for md in at.markdown)


def test_streamlit_app_shows_friendly_error_when_backend_down() -> None:
    """Verify unreachable backend displays st.error rather than an uncaught exception."""
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = _FakeApiClient(fail_on_load=True)
    at.run()

    assert not at.exception
    assert any("Cannot reach 3PIN backend" in err.value for err in at.error)


def test_streamlit_app_renders_approval_card_and_submits_decision() -> None:
    """Verify approval card shows kind, command, raw details, Approve/Decline (never Always)."""
    fake_client = _FakeApiClient()
    fake_client.pending_event_mode = "approval"
    fake_client.threads["t1"]["status"] = "running"
    fake_client.threads["t1"]["active_run_id"] = "run-1"
    fake_client.threads["t1"]["awaiting_approval"] = True

    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client
    at.run()

    assert not at.exception
    assert any("Approval required" in md.value and "execute" in md.value for md in at.markdown)
    assert any("Get-ChildItem README.md" in c.value for c in at.code)
    assert any(exp.label == "Raw details" and exp.proto.expanded is False for exp in at.expander)
    assert not any("always" in btn.label.lower() for btn in at.button)

    approve_btn = next(btn for btn in at.button if btn.label == "Approve")
    approve_btn.click().run()
    assert not at.exception
    assert fake_client.approval_decisions == [("t1", "req-ui-1", "approve")]


def test_streamlit_app_shows_captured_edit_preview() -> None:
    """Edit approval card previews the diff fields from the real ACP fixture."""
    fake_client = _FakeApiClient()
    fake_client.pending_event_mode = "captured_edit"
    fake_client.threads["t1"]["status"] = "running"
    fake_client.threads["t1"]["active_run_id"] = "run-1"
    fake_client.threads["t1"]["awaiting_approval"] = True
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client

    at.run()

    assert not at.exception
    assert any("Edit preview" in item.value for item in at.markdown)
    assert any(
        "Phase 5 edit preview test." in item.value and item.value.startswith("Index:")
        for item in at.code
    )


def test_streamlit_app_explains_missing_edit_preview_content() -> None:
    """Edit requests without captured diff content explain why no preview appears."""
    fake_client = _FakeApiClient()
    fake_client.pending_event_mode = "edit_without_content"
    fake_client.threads["t1"]["status"] = "running"
    fake_client.threads["t1"]["active_run_id"] = "run-1"
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client

    at.run()

    assert not at.exception
    assert any(
        "did not include content to preview" in item.value for item in at.caption
    )


def test_streamlit_app_prompts_for_token_on_401() -> None:
    """Verify 401 shows friendly auth error and token input that reconnects cleanly."""
    fake_client = _FakeApiClient(fail_on_load=True, fail_status_code=401)
    at = AppTest.from_file(APP_PATH)
    at.session_state["api_client"] = fake_client
    at.run()

    assert not at.exception
    assert any("Authentication failed" in err.value for err in at.error)
    assert len(at.text_input) == 1

    at.text_input[0].set_value("valid-token").run()
    connect_btn = next(btn for btn in at.button if btn.label == "Connect")
    connect_btn.click().run()

    assert not at.exception
    assert any("Fix login bug" in h.value for h in at.header)

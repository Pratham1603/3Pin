import sys
from pathlib import Path
from typing import Any

import streamlit as st

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from ui.api_client import ApiClientError, ThreePinClient  # noqa: E402
from ui.components.changes_view import render_changes_tab  # noqa: E402
from ui.components.chat_view import render_chat_tab, render_status_pill  # noqa: E402
from ui.components.runs_view import render_runs_page  # noqa: E402
from ui.components.sidebar import render_sidebar, reset_stream_state  # noqa: E402
from ui.components.setup_view import render_setup_tab  # noqa: E402
from ui.components.wizard_view import render_first_run_wizard  # noqa: E402


def get_api_client() -> ThreePinClient:
    """Return a cached or test-injected ThreePinClient stored in session_state."""
    if "api_client" not in st.session_state:
        st.session_state.api_client = ThreePinClient()
    return st.session_state.api_client


def main() -> None:
    """Render the 3PIN Streamlit application."""
    st.set_page_config(page_title="3PIN", layout="wide")

    st.session_state.setdefault("selected_thread_id", None)
    st.session_state.setdefault("event_cursor", None)
    st.session_state.setdefault("live_events", [])
    st.session_state.setdefault("resolved_approval_ids", set())
    st.session_state.setdefault("ui_error", None)
    st.session_state.setdefault("current_page", "threads")

    client = get_api_client()

    try:
        config = client.get_config()
        if not config.get("configured", True):
            render_first_run_wizard(client, config)
            return
        agents = client.list_agents()
        threads = client.list_threads(limit=100)
    except ApiClientError as exc:
        st.error(exc.message)
        if exc.status_code == 401:
            token_val = st.text_input("API Token", type="password", key="auth_token_input")
            if st.button("Connect"):
                client.set_api_token(token_val)
                st.rerun()
        elif st.button("Retry"):
            st.rerun()
        return

    if "default_workspace" not in st.session_state:
        allowed_roots = config.get("allowed_workspace_roots") or []
        if allowed_roots:
            st.session_state.default_workspace = allowed_roots[0]

    selected_id = st.session_state.get("selected_thread_id")
    thread_ids = [t["id"] for t in threads]
    if selected_id not in thread_ids:
        selected_id = thread_ids[0] if thread_ids else None
        st.session_state.selected_thread_id = selected_id
        reset_stream_state()

    active_thread: dict[str, Any] | None = None
    if selected_id is not None:
        try:
            active_thread = client.get_thread(selected_id)
        except ApiClientError as exc:
            st.session_state.ui_error = exc.message

    render_sidebar(client, agents, threads, active_thread)

    if st.session_state.get("ui_error"):
        err_col, dismiss_col = st.columns([8, 1])
        with err_col:
            st.error(st.session_state.ui_error)
        with dismiss_col:
            if st.button("Dismiss", key="dismiss_ui_error"):
                st.session_state.ui_error = None
                st.rerun()

    if st.session_state.get("current_page") == "runs":
        render_runs_page(client)
        return

    if active_thread is None:
        st.title("3PIN")
        st.info("Create a thread in the sidebar (+ New thread) to start chatting with an agent.")
        with st.tabs(["Setup"])[0]:
            render_setup_tab(client)
        return

    title_col, status_col = st.columns([5, 1])
    with title_col:
        st.header(active_thread.get("title", "New thread"))
    with status_col:
        render_status_pill(
            active_thread.get("status", "idle"),
            awaiting_approval=bool(active_thread.get("awaiting_approval", False)),
        )

    capabilities_by_agent = {a["name"]: a.get("capabilities", {}) for a in agents}
    capabilities = capabilities_by_agent.get(active_thread.get("agent", ""), {})

    chat_tab, changes_tab, setup_tab = st.tabs(["Chat", "Changes", "Setup"])
    with chat_tab:
        render_chat_tab(client, active_thread, capabilities)
    with changes_tab:
        render_changes_tab(client, active_thread)
    with setup_tab:
        render_setup_tab(client)


if __name__ == "__main__":
    main()
else:
    # Streamlit executes the module directly via `streamlit run` or `AppTest.from_file`.
    main()

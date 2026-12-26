from typing import Any

import streamlit as st

from ui.api_client import ApiClientError, ThreePinClient

_STATUS_BADGE_MAP: dict[str, str] = {
    "idle": "idle",
    "running": "running",
    "stopped": "stopped",
    "error": "error",
}


def reset_stream_state() -> None:
    """Clear per-run cursor, live event buffer, and approval state in session state."""
    st.session_state.event_cursor = None
    st.session_state.live_events = []
    st.session_state.resolved_approval_ids = set()


def render_sidebar(
    client: ThreePinClient,
    agents: list[dict[str, Any]],
    threads: list[dict[str, Any]],
    active_thread: dict[str, Any] | None,
) -> None:
    """Render the 3PIN sidebar with thread management and thread settings."""
    with st.sidebar:
        st.title("3PIN")

        agent_names = [a["name"] for a in agents] or ["fake"]
        agent_labels = {a["name"]: a.get("display_name", a["name"]) for a in agents}

        default_agent = st.session_state.get("default_agent", agent_names[0])
        if default_agent not in agent_names:
            default_agent = agent_names[0]
        default_workspace = st.session_state.get("default_workspace", ".")

        if st.button("+ New thread", type="primary", use_container_width=True):
            try:
                created = client.create_thread(
                    title="New thread",
                    agent=default_agent,
                    workspace=default_workspace,
                )
                st.session_state.selected_thread_id = created["id"]
                st.session_state.ui_error = None
                reset_stream_state()
                st.rerun()
            except ApiClientError as exc:
                st.session_state.ui_error = exc.message

        st.subheader("Threads")
        selected_id = st.session_state.get("selected_thread_id")
        if not threads:
            st.caption("No threads yet. Click + New thread to start.")
        else:
            for thread in threads:
                tid = thread["id"]
                is_selected = tid == selected_id
                status_text = _STATUS_BADGE_MAP.get(thread.get("status", "idle"), "idle")
                label = f"{thread.get('title', 'New thread')}  [{status_text}]"
                if st.button(
                    label,
                    key=f"thread_btn_{tid}",
                    type="primary" if is_selected else "secondary",
                    use_container_width=True,
                ):
                    if not is_selected:
                        st.session_state.selected_thread_id = tid
                        st.session_state.ui_error = None
                        reset_stream_state()
                        st.rerun()

        st.divider()

        if active_thread is not None:
            is_running = active_thread.get("status") == "running"
            tid = active_thread["id"]
            current_agent = active_thread.get("agent", agent_names[0])
            if current_agent not in agent_names:
                agent_names = [*agent_names, current_agent]
                agent_labels.setdefault(current_agent, current_agent)

            agent_key = f"sidebar_agent_{tid}"
            ws_key = f"sidebar_workspace_{tid}"

            def _on_agent_change() -> None:
                chosen = st.session_state[agent_key]
                if chosen == active_thread.get("agent"):
                    return
                try:
                    client.update_thread(tid, agent=chosen)
                    st.session_state.ui_error = None
                    st.session_state.default_agent = chosen
                except ApiClientError as exc:
                    st.session_state.ui_error = exc.message
                    st.session_state[agent_key] = active_thread.get("agent", agent_names[0])

            def _on_workspace_change() -> None:
                chosen_ws = st.session_state[ws_key].strip()
                if not chosen_ws or chosen_ws == active_thread.get("workspace"):
                    return
                try:
                    client.update_thread(tid, workspace=chosen_ws)
                    st.session_state.ui_error = None
                    st.session_state.default_workspace = chosen_ws
                except ApiClientError as exc:
                    st.session_state.ui_error = exc.message

            st.selectbox(
                "Agent",
                options=agent_names,
                index=agent_names.index(current_agent),
                format_func=lambda name: agent_labels.get(name, name),
                key=agent_key,
                disabled=is_running,
                on_change=_on_agent_change,
            )
            st.text_input(
                "Project folder",
                value=active_thread.get("workspace", "."),
                key=ws_key,
                disabled=is_running,
                on_change=_on_workspace_change,
                help="Local folder path inside ALLOWED_WORKSPACE_ROOTS",
            )
            if not is_running and st.button(
                "New conversation",
                key=f"new_conversation_{tid}",
                help="Clear this thread's agent context. Existing messages stay visible.",
                use_container_width=True,
            ):
                try:
                    client.new_conversation(tid)
                    st.session_state.ui_error = None
                    reset_stream_state()
                    st.rerun()
                except ApiClientError as exc:
                    st.session_state.ui_error = exc.message
        else:
            st.session_state.default_agent = st.selectbox(
                "Agent",
                options=agent_names,
                index=agent_names.index(default_agent),
                format_func=lambda name: agent_labels.get(name, name),
                key="sidebar_default_agent",
            )
            st.session_state.default_workspace = st.text_input(
                "Project folder",
                value=default_workspace,
                key="sidebar_default_workspace",
            )

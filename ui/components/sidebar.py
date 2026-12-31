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
        current_page = st.session_state.get("current_page", "threads")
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
                st.session_state.current_page = "threads"
                st.session_state.ui_error = None
                reset_stream_state()
                st.rerun()
            except ApiClientError as exc:
                st.session_state.ui_error = exc.message

        nav_threads, nav_runs = st.columns(2)
        with nav_threads:
            if st.button(
                "Threads",
                key="nav_threads",
                type="primary" if current_page == "threads" else "secondary",
                use_container_width=True,
            ):
                st.session_state.current_page = "threads"
                st.rerun()
        with nav_runs:
            if st.button(
                "Runs",
                key="nav_runs",
                type="primary" if current_page == "runs" else "secondary",
                use_container_width=True,
            ):
                st.session_state.current_page = "runs"
                st.rerun()

        st.subheader("Threads")
        thread_search = st.text_input(
            "Search threads",
            key="thread_search",
            placeholder="Filter by thread name",
        ).strip().casefold()
        visible_threads = [
            thread
            for thread in threads
            if thread_search in thread.get("title", "").casefold()
        ]
        selected_id = st.session_state.get("selected_thread_id")
        if not visible_threads and thread_search:
            st.caption("No matching threads.")
        elif not visible_threads:
            st.caption("No threads yet. Click + New thread to start.")
        else:
            for thread in visible_threads:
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
                    if not is_selected or current_page != "threads":
                        st.session_state.selected_thread_id = tid
                        st.session_state.current_page = "threads"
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
            model_key = f"sidebar_model_{tid}"

            model_cache_key = (
                f"{tid}:{current_agent}:{active_thread.get('workspace', '.')}"
            )
            if st.session_state.get("model_options_cache_key") != model_cache_key:
                st.session_state.model_options_cache_key = model_cache_key
                st.session_state.model_options_cache = []
                try:
                    st.session_state.model_options_cache = client.get_model_options(tid)
                except ApiClientError:
                    pass

            agent_info = next(
                (agent for agent in agents if agent["name"] == current_agent), {}
            )
            supports_model_selection = bool(
                agent_info.get("capabilities", {}).get("supports_model_selection", False)
            )
            model_options = st.session_state.get("model_options_cache", [])
            model_values = [""] + [option["value"] for option in model_options]
            model_names = {option["value"]: option["name"] for option in model_options}
            saved_model = (active_thread.get("settings") or {}).get("model") or ""
            if st.session_state.get(model_key) not in model_values:
                st.session_state[model_key] = saved_model if saved_model in model_values else ""

            def _on_agent_change() -> None:
                chosen = st.session_state[agent_key]
                if chosen == active_thread.get("agent"):
                    return
                try:
                    current_settings = dict(active_thread.get("settings") or {})
                    current_settings["model"] = None
                    client.update_thread(tid, agent=chosen, settings=current_settings)
                    st.session_state.ui_error = None
                    st.session_state.default_agent = chosen
                    st.session_state.model_options_cache_key = None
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
                    st.session_state.model_options_cache_key = None
                except ApiClientError as exc:
                    st.session_state.ui_error = exc.message

            def _on_model_change() -> None:
                chosen_model = st.session_state[model_key] or None
                current_settings = dict(active_thread.get("settings") or {})
                current_settings["model"] = chosen_model
                try:
                    client.update_thread(tid, settings=current_settings)
                    st.session_state.ui_error = None
                except ApiClientError as exc:
                    st.session_state.ui_error = exc.message
                    st.session_state[model_key] = saved_model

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
                value=(
                    active_thread.get("source_workspace")
                    or active_thread.get("workspace", ".")
                ),
                key=ws_key,
                disabled=is_running or active_thread.get("workspace_mode") == "worktree",
                on_change=_on_workspace_change,
                help="Local folder path inside ALLOWED_WORKSPACE_ROOTS",
            )
            if active_thread.get("workspace_mode") == "worktree":
                branch = active_thread.get("worktree_branch") or "managed branch"
                st.caption(
                    f"Isolated worktree: `{active_thread.get('workspace', '.')}` · `{branch}`"
                )
            elif active_thread.get("workspace_notice"):
                st.caption(active_thread["workspace_notice"])
            if supports_model_selection and model_options:
                st.selectbox(
                    "Model",
                    options=model_values,
                    format_func=lambda value: (
                        "Agent default" if not value else model_names.get(value, value)
                    ),
                    key=model_key,
                    disabled=is_running,
                    on_change=_on_model_change,
                    help="Choose the model used for this thread's agent session.",
                )
            elif (
                supports_model_selection
                and st.session_state.get("model_options_cache_key") == model_cache_key
            ):
                if "model_options_cache" in st.session_state:
                    st.caption("Model choices are unavailable for this workspace right now.")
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
            with st.expander("Thread actions", expanded=False):
                title_key = f"thread_title_{tid}"
                if title_key not in st.session_state:
                    st.session_state[title_key] = active_thread.get("title", "New thread")
                st.text_input("Thread name", key=title_key, disabled=is_running)
                if st.button(
                    "Save name",
                    key=f"save_thread_name_{tid}",
                    disabled=is_running,
                    use_container_width=True,
                ):
                    try:
                        client.update_thread(tid, title=st.session_state[title_key].strip())
                        st.session_state.ui_error = None
                        st.rerun()
                    except ApiClientError as exc:
                        st.session_state.ui_error = exc.message

                confirm_key = f"confirm_delete_thread_{tid}"
                if not st.session_state.get(confirm_key, False):
                    if st.button(
                        "Delete thread",
                        key=f"delete_thread_{tid}",
                        disabled=is_running,
                        use_container_width=True,
                    ):
                        st.session_state[confirm_key] = True
                        st.rerun()
                else:
                    st.warning(
                        "Delete this thread and its messages? A managed worktree is removed only when clean; uncommitted changes block deletion."
                    )
                    confirm_col, cancel_col = st.columns(2)
                    with confirm_col:
                        if st.button(
                            "Confirm delete",
                            key=f"confirm_delete_thread_button_{tid}",
                            type="primary",
                            use_container_width=True,
                        ):
                            try:
                                client.delete_thread(tid)
                                st.session_state.pop(confirm_key, None)
                                st.session_state.pop(title_key, None)
                                st.session_state.selected_thread_id = None
                                st.session_state.ui_error = None
                                reset_stream_state()
                                st.rerun()
                            except ApiClientError as exc:
                                st.session_state.ui_error = exc.message
                    with cancel_col:
                        if st.button(
                            "Cancel",
                            key=f"cancel_delete_thread_{tid}",
                            use_container_width=True,
                        ):
                            st.session_state.pop(confirm_key, None)
                            st.rerun()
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

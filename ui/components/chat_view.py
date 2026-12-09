from typing import Any

import streamlit as st

from ui.api_client import AgentHubClient, ApiClientError

_STATUS_COLORS: dict[str, tuple[str, str]] = {
    "idle": ("#1f3a2e", "#7ee787"),
    "running": ("#2b2d5c", "#a5b4fc"),
    "stopped": ("#3a2f1f", "#f2cc60"),
    "error": ("#451e24", "#ffa198"),
}


def render_status_pill(status: str) -> None:
    """Render a compact colored status pill for the active thread."""
    bg, fg = _STATUS_COLORS.get(status, ("#262730", "#fafafa"))
    label = status.capitalize()
    st.markdown(
        f'<div style="text-align:right;padding-top:0.4rem;">'
        f'<span style="background:{bg};color:{fg};padding:0.25rem 0.75rem;'
        f'border-radius:999px;font-size:0.85rem;font-weight:600;">{label}</span>'
        f"</div>",
        unsafe_allow_html=True,
    )


def render_live_events(events: list[dict[str, Any]]) -> None:
    """Render streamed AgentEvent entries inside a structured live-output block."""
    if not events:
        st.caption("Waiting for agent output...")
        return

    text_chunks: list[str] = []
    thought_chunks: list[str] = []

    def _flush_thoughts() -> None:
        if thought_chunks:
            with st.expander("Thinking...", expanded=False):
                st.markdown("".join(thought_chunks))
            thought_chunks.clear()

    def _flush_text() -> None:
        if text_chunks:
            st.markdown("".join(text_chunks))
            text_chunks.clear()

    with st.container(border=True):
        for event in events:
            etype = event.get("type")
            if etype == "thought":
                _flush_text()
                if event.get("text"):
                    thought_chunks.append(event["text"])
            elif etype == "status":
                _flush_thoughts()
                _flush_text()
                st.caption(event.get("text") or "Working...")
            elif etype == "tool_start":
                _flush_thoughts()
                _flush_text()
                tool_name = event.get("tool_name") or event.get("text") or "tool"
                st.markdown(f"`TOOL` Running **{tool_name}**...")
            elif etype == "tool_end":
                _flush_thoughts()
                _flush_text()
                tool_name = event.get("tool_name") or "tool"
                output = event.get("tool_output") or ""
                meta = event.get("metadata") or {}
                if meta.get("denied"):
                    prefix = "DENIED"
                elif event.get("is_error"):
                    prefix = "ERROR"
                else:
                    prefix = "OK"
                summary = f"`{prefix}` **{tool_name}**"
                if output:
                    summary = f"{summary}: {output}"
                st.markdown(summary)
            elif etype == "text":
                _flush_thoughts()
                if event.get("text"):
                    text_chunks.append(event["text"])
            elif etype == "error":
                _flush_thoughts()
                _flush_text()
                st.error(event.get("text") or "Agent reported an error.")

        _flush_thoughts()
        _flush_text()


def _append_new_events(
    new_events: list[dict[str, Any]],
    active_run_id: str | None,
) -> bool:
    """Append unseen events for the active run and return True if DONE arrived."""
    existing: list[dict[str, Any]] = st.session_state.setdefault("live_events", [])
    seen_ids = {ev.get("id") for ev in existing if ev.get("id")}
    saw_done = False

    for ev in new_events:
        if active_run_id and ev.get("run_id") != active_run_id:
            continue
        ev_id = ev.get("id")
        if ev_id and ev_id in seen_ids:
            continue
        if ev_id:
            seen_ids.add(ev_id)
        existing.append(ev)
        if ev.get("type") == "done":
            saw_done = True

    return saw_done


@st.fragment(run_every=1)
def _live_output_poller(client: AgentHubClient, thread_id: str, active_run_id: str | None) -> None:
    """Poll GET /threads/{id}/events every second while the thread is running."""
    cursor = st.session_state.get("event_cursor")
    try:
        resp = client.get_events(thread_id, after=cursor)
    except ApiClientError as exc:
        st.warning(exc.message)
        return

    if resp.get("last_id"):
        st.session_state.event_cursor = resp["last_id"]

    saw_done = _append_new_events(resp.get("events", []), active_run_id)
    render_live_events(st.session_state.get("live_events", []))

    if saw_done:
        st.session_state.live_events = []
        st.rerun()


def render_chat_tab(
    client: AgentHubClient,
    thread: dict[str, Any],
    capabilities: dict[str, Any],
) -> None:
    """Render persisted messages, live streaming fragment, and prompt/stop controls."""
    thread_id = thread["id"]
    is_running = thread.get("status") == "running"
    active_run_id = thread.get("active_run_id")

    messages: list[dict[str, Any]] = thread.get("messages", [])
    if not messages and not is_running:
        st.caption("Send a message below to start the agent.")

    for msg in messages:
        role = msg.get("role", "assistant")
        with st.chat_message(role):
            st.markdown(msg.get("content", ""))

    if is_running:
        with st.chat_message("assistant"):
            _live_output_poller(client, thread_id, active_run_id)

    if thread.get("status") == "error" and thread.get("last_error"):
        st.error(f"Run error: {thread['last_error']}")

    supports_stop = bool(capabilities.get("supports_stop", True))

    if is_running and supports_stop:
        input_col, stop_col = st.columns([6, 1])
        with input_col:
            st.chat_input(
                "Agent is running...",
                disabled=True,
                key=f"chat_input_{thread_id}",
            )
        with stop_col:
            if st.button(
                "Stop",
                type="secondary",
                use_container_width=True,
                key=f"stop_btn_{thread_id}",
            ):
                try:
                    client.stop_thread(thread_id)
                    st.session_state.live_events = []
                    st.session_state.ui_error = None
                    st.rerun()
                except ApiClientError as exc:
                    st.session_state.ui_error = exc.message
                    st.rerun()
    else:
        prompt = st.chat_input(
            "Message the agent...",
            disabled=is_running,
            key=f"chat_input_{thread_id}",
        )
        if prompt:
            try:
                st.session_state.live_events = []
                st.session_state.ui_error = None
                client.send_message(thread_id, prompt)
                st.rerun()
            except ApiClientError as exc:
                st.session_state.ui_error = exc.message
                st.rerun()

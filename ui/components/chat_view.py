from typing import Any, Literal

import streamlit as st

from ui.api_client import ThreePinClient, ApiClientError

_STATUS_COLORS: dict[str, tuple[str, str]] = {
    "idle": ("#1f3a2e", "#7ee787"),
    "running": ("#2b2d5c", "#a5b4fc"),
    "awaiting_approval": ("#4a3214", "#f5b864"),
    "stopped": ("#3a2f1f", "#f2cc60"),
    "error": ("#451e24", "#ffa198"),
}


def render_status_pill(status: str, *, awaiting_approval: bool = False) -> None:
    """Render a compact colored status pill for the active thread."""
    key = "awaiting_approval" if status == "running" and awaiting_approval else status
    bg, fg = _STATUS_COLORS.get(key, ("#262730", "#fafafa"))
    label = "Awaiting approval" if key == "awaiting_approval" else status.capitalize()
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
                    prefix = "DECLINED"
                    if not output:
                        output = "Declined by you"
                elif event.get("is_error"):
                    prefix = "ERROR"
                else:
                    prefix = "OK"
                summary = f"`{prefix}` **{tool_name}**"
                if output:
                    summary = f"{summary}: {output}"
                st.markdown(summary)
            elif etype == "permission_request":
                _flush_thoughts()
                _flush_text()
                perm = (event.get("metadata") or {}).get("permission") or {}
                kind = perm.get("tool_kind") or "tool"
                title = perm.get("title") or event.get("tool_name") or "Action"
                st.caption(f"Permission requested ({kind}): {title}")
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
    resolved: set[str] = st.session_state.setdefault("resolved_approval_ids", set())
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

        meta = ev.get("metadata") or {}
        if meta.get("approval_timeout") and isinstance(meta.get("request_id"), str):
            resolved.add(meta["request_id"])

        if ev.get("type") == "done":
            saw_done = True

    return saw_done


def _find_pending_approval(
    events: list[dict[str, Any]],
    fallback_pending: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return the first unresolved permission request from live events or thread state."""
    resolved: set[str] = st.session_state.setdefault("resolved_approval_ids", set())

    for ev in events:
        if ev.get("type") != "permission_request":
            continue
        perm = (ev.get("metadata") or {}).get("permission")
        if not isinstance(perm, dict):
            continue
        req_id = perm.get("request_id")
        if isinstance(req_id, str) and req_id not in resolved:
            return perm

    if isinstance(fallback_pending, dict):
        req_id = fallback_pending.get("request_id")
        if isinstance(req_id, str) and req_id not in resolved:
            return fallback_pending

    return None


def _render_approval_card(
    client: ThreePinClient,
    thread_id: str,
    perm: dict[str, Any],
) -> None:
    """Render an interactive Approve / Decline card for one pending permission request."""
    req_id = str(perm.get("request_id", ""))
    kind = perm.get("tool_kind") or "tool"
    title = perm.get("title") or "Tool action"
    summary = perm.get("summary") or title
    file_paths = perm.get("file_paths") or []
    raw_details = perm.get("raw_details") or {}
    raw_input = raw_details.get("rawInput") if isinstance(raw_details, dict) else None
    command = raw_input.get("command") if isinstance(raw_input, dict) else None

    edit_preview = None
    if kind == "edit" and isinstance(raw_details, dict):
        if isinstance(raw_input, dict):
            raw_diff = raw_input.get("diff")
            if isinstance(raw_diff, str) and raw_diff.strip():
                edit_preview = raw_diff
        if edit_preview is None:
            content = raw_details.get("content")
            if isinstance(content, list):
                preview_parts: list[str] = []
                for item in content:
                    if not isinstance(item, dict) or item.get("type") != "diff":
                        continue
                    path = item.get("path")
                    old_text = item.get("oldText")
                    new_text = item.get("newText")
                    if not isinstance(old_text, str) or not isinstance(new_text, str):
                        continue
                    if isinstance(path, str) and path:
                        preview_parts.append(f"--- {path}\n+++ {path}\n")
                    preview_parts.extend(f"-{line}\n" for line in old_text.splitlines())
                    preview_parts.extend(f"+{line}\n" for line in new_text.splitlines())
                if preview_parts:
                    edit_preview = "".join(preview_parts)

    clicked_key = f"approval_clicked_{req_id}"
    already_clicked = bool(st.session_state.get(clicked_key))
    resolved: set[str] = st.session_state.setdefault("resolved_approval_ids", set())

    with st.container(border=True):
        st.markdown(f"**Approval required** · `{kind}`")
        if isinstance(command, str) and command.strip():
            if title and title != command:
                st.markdown(f"**Tool:** {title}")
            st.code(command, language="powershell")
        else:
            st.markdown(f"**Action:** {title}")
            if summary and summary != title:
                st.code(summary, language="text")

        if file_paths:
            paths_md = ", ".join(f"`{p}`" for p in file_paths)
            st.markdown(f"**Files:** {paths_md}")

        if kind == "edit":
            st.markdown("**Edit preview**")
            if edit_preview:
                st.code(edit_preview, language="diff")
            else:
                st.caption("This edit request did not include content to preview.")

        with st.expander("Raw details", expanded=False):
            st.json(raw_details)

        def _handle_decision(decision: Literal["approve", "decline"]) -> None:
            st.session_state[clicked_key] = decision
            try:
                client.submit_approval(thread_id, req_id, decision)
                resolved.add(req_id)
                st.session_state.ui_error = None
            except ApiClientError as exc:
                if exc.status_code in (404, 409):
                    resolved.add(req_id)
                st.session_state.ui_error = exc.message

        approve_col, decline_col, _ = st.columns([1, 1, 3])
        with approve_col:
            if st.button(
                "Approve",
                key=f"approve_btn_{req_id}",
                type="primary",
                disabled=already_clicked,
                use_container_width=True,
            ):
                _handle_decision("approve")
                st.rerun(scope="fragment")
        with decline_col:
            if st.button(
                "Decline",
                key=f"decline_btn_{req_id}",
                type="secondary",
                disabled=already_clicked,
                use_container_width=True,
            ):
                _handle_decision("decline")
                st.rerun(scope="fragment")


@st.fragment(run_every=1)
def _live_output_poller(
    client: ThreePinClient,
    thread_id: str,
    active_run_id: str | None,
    fallback_pending: dict[str, Any] | None = None,
) -> None:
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
    live_events = st.session_state.get("live_events", [])
    render_live_events(live_events)

    pending = _find_pending_approval(live_events, fallback_pending)
    if pending is not None and not saw_done:
        _render_approval_card(client, thread_id, pending)

    if saw_done:
        st.session_state.live_events = []
        st.session_state.get("diff_cache", {}).pop(thread_id, None)
        st.rerun()


def render_chat_tab(
    client: ThreePinClient,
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
            _live_output_poller(
                client,
                thread_id,
                active_run_id,
                thread.get("pending_approval"),
            )

    if thread.get("status") == "error" and thread.get("last_error"):
        st.error(f"Run error: {thread['last_error']}")

    supports_stop = bool(capabilities.get("supports_stop", True))

    if is_running and supports_stop:
        st.caption("Stuck? Stop and retry.")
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
                    st.session_state.resolved_approval_ids = set()
                    st.session_state.get("diff_cache", {}).pop(thread_id, None)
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
                st.session_state.resolved_approval_ids = set()
                st.session_state.ui_error = None
                client.send_message(thread_id, prompt)
                st.rerun()
            except ApiClientError as exc:
                st.session_state.ui_error = exc.message
                st.rerun()

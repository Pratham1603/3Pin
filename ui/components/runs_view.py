import json
from typing import Any

import streamlit as st

from ui.api_client import ApiClientError, ThreePinClient


def _format_duration(ms: int | float | None) -> str:
    if ms is None:
        return "-"
    value = float(ms)
    if value < 1000:
        return f"{int(round(value))} ms"
    return f"{value / 1000:.2f} s"


def _format_tokens(usage: dict[str, Any] | None) -> str:
    if not usage:
        return "-"
    total = usage.get("total_tokens")
    return str(total) if total is not None else "-"


def render_runs_page(client: ThreePinClient) -> None:
    """Render recent run traces with timeline, counts, latency, and JSON export."""
    st.header("Runs")
    if st.button("Refresh runs", key="refresh_runs"):
        st.session_state.pop("runs_cache", None)

    if "runs_cache" not in st.session_state:
        try:
            st.session_state.runs_cache = client.list_runs(limit=100)
        except ApiClientError as exc:
            st.error(exc.message)
            return
    runs: list[dict[str, Any]] = st.session_state.runs_cache

    if not runs:
        st.info("No runs recorded yet. Send a message in a thread to create a trace.")
        return

    durations = [int(run.get("duration_ms") or 0) for run in runs]
    completed = sum(1 for run in runs if run.get("outcome") == "completed")
    metric_cols = st.columns(4)
    metric_cols[0].metric("Runs", len(runs))
    metric_cols[1].metric("Completed", completed)
    metric_cols[2].metric("Average duration", _format_duration(sum(durations) / len(durations)))
    metric_cols[3].metric("Total tool calls", sum(int(run.get("tool_call_count") or 0) for run in runs))

    run_by_id = {run["run_id"]: run for run in runs}
    run_ids = list(run_by_id)
    selected_id = st.selectbox(
        "Select run",
        options=run_ids,
        format_func=lambda run_id: (
            f"{run_by_id[run_id].get('started_at', '')} · "
            f"{run_by_id[run_id].get('agent', '')} · "
            f"{run_by_id[run_id].get('outcome', '')} · "
            f"{_format_duration(run_by_id[run_id].get('duration_ms'))}"
        ),
        key="selected_run_id",
    )
    try:
        detail = client.get_run(selected_id)
    except ApiClientError as exc:
        st.error(exc.message)
        return

    st.subheader("Summary")
    summary_cols = st.columns(5)
    summary_cols[0].metric("Outcome", str(detail.get("outcome", "unknown")).capitalize())
    summary_cols[1].metric("Duration", _format_duration(detail.get("duration_ms")))
    summary_cols[2].metric("Events", len(detail.get("events") or []))
    summary_cols[3].metric("Tool calls", len(detail.get("tool_calls") or []))
    summary_cols[4].metric("Tokens", _format_tokens(detail.get("token_usage")))
    if detail.get("error"):
        st.error(detail["error"])

    st.download_button(
        "Download JSON",
        data=json.dumps(detail, indent=2),
        file_name=f"run-{selected_id}.json",
        mime="application/json",
        key=f"download_run_{selected_id}",
    )

    st.subheader("Tool calls")
    tool_calls = detail.get("tool_calls") or []
    if not tool_calls:
        st.caption("No tool calls recorded for this run.")
    for call in tool_calls:
        status_parts = [str(call.get("status") or "unknown")]
        if call.get("denied"):
            status_parts.append("denied")
        if call.get("is_error"):
            status_parts.append("error")
        duration = _format_duration(call.get("duration_ms"))
        with st.container(border=True):
            st.markdown(
                f"**{call.get('tool_name') or call.get('title') or 'Tool'}** · "
                f"{' / '.join(status_parts)} · {duration}"
            )
            if call.get("title") and call.get("title") != call.get("tool_name"):
                st.caption(str(call["title"]))
            if call.get("output"):
                st.code(str(call["output"]), language=None)

    st.subheader("Timeline")
    for event in detail.get("events") or []:
        event_type = str(event.get("type", "event"))
        elapsed = _format_duration(event.get("elapsed_ms"))
        text = event.get("text") or event.get("tool_output") or ""
        label = f"`{elapsed}` · **{event_type}**"
        if event.get("tool_name"):
            label += f" · `{event['tool_name']}`"
        if event.get("is_error"):
            label += " · error"
        with st.container(border=True):
            st.markdown(label)
            if text:
                st.write(text)
            if event.get("tool_input"):
                st.json(event["tool_input"], expanded=False)
            if event.get("tool_output") and event.get("tool_output") != text:
                st.code(str(event["tool_output"]), language=None)

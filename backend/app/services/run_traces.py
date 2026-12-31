from backend.app.models import AgentEventType, RunToolCall, RunTraceEvent


def _duration_ms(start, end) -> int:
    return max(0, int((end - start).total_seconds() * 1000))


def derive_tool_calls(events: list[RunTraceEvent]) -> list[RunToolCall]:
    """Pair tool_start/tool_end trace events into tool call summaries."""
    calls: list[RunToolCall] = []
    by_id: dict[str, RunToolCall] = {}

    for event in events:
        metadata = event.metadata or {}
        raw_tool_call_id = metadata.get("tool_call_id")
        tool_call_id = (
            raw_tool_call_id if isinstance(raw_tool_call_id, str) and raw_tool_call_id else None
        )

        if event.type == AgentEventType.TOOL_START:
            call = RunToolCall(
                tool_call_id=tool_call_id,
                tool_name=event.tool_name,
                tool_kind=metadata.get("kind")
                if isinstance(metadata.get("kind"), str)
                else None,
                title=event.text,
                status=metadata.get("status")
                if isinstance(metadata.get("status"), str)
                else None,
                input=event.tool_input,
                started_at=event.timestamp,
            )
            calls.append(call)
            if tool_call_id is not None:
                by_id[tool_call_id] = call
            continue

        if event.type != AgentEventType.TOOL_END:
            continue

        target: RunToolCall | None = None
        if tool_call_id is not None:
            target = by_id.get(tool_call_id)
        if target is None:
            open_calls = [call for call in calls if call.ended_at is None]
            target = next(
                (
                    call
                    for call in open_calls
                    if call.tool_call_id is None and call.tool_name == event.tool_name
                ),
                None,
            ) or next(
                (call for call in open_calls if call.tool_name == event.tool_name),
                None,
            ) or next((call for call in open_calls if call.tool_call_id is None), None)

        if target is None:
            target = RunToolCall(
                tool_call_id=tool_call_id,
                tool_name=event.tool_name,
                title=event.text,
                started_at=event.timestamp,
            )
            calls.append(target)
            if tool_call_id is not None:
                by_id[tool_call_id] = target

        if event.tool_name:
            target.tool_name = event.tool_name
        target.output = event.tool_output
        target.ended_at = event.timestamp
        target.duration_ms = _duration_ms(target.started_at, event.timestamp)
        status = metadata.get("status")
        if isinstance(status, str):
            target.status = status
        target.is_error = event.is_error
        target.denied = bool(metadata.get("denied")) or target.denied

    return calls

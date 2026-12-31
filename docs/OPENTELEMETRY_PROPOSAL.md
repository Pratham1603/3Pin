# OpenTelemetry export proposal (not implemented)

> Status: proposal only. No OpenTelemetry dependency, exporter, configuration, or UI has been added. Adding a dependency requires explicit approval.

## Goal

Optionally export local run traces to an OpenTelemetry collector so runs can be correlated with the rest of a user's tooling, without changing 3PIN's local-first defaults or weakening its safety rules.

## Proposed dependency

- Add `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http` as an **optional** extra (for example `uv sync --extra otel`), not as a required runtime dependency.
- Import them lazily so installs without the extra keep working unchanged.

## Configuration (opt-in, disabled by default)

- Environment-only settings, read at backend startup: an explicit enable flag plus an OTLP endpoint. Disabled unless both are present.
- No credentials in logs, traces, config files, or source. Standard OTel environment variables (`OTEL_EXPORTER_OTLP_ENDPOINT`, headers via the environment) may be honored only as documented by the SDK; 3PIN never writes them to disk.
- Optionally pass through `THREE_PIN_DATA_DIR`-independent values only; do not expose an eval-style policy through telemetry settings.

## Span mapping (drawn from existing `RunRecord` data)

- **Run root span:** one per run, attributes: run id, thread id, agent id, workspace (redacted or basename-only by default), outcome, stop reason, duration, token usage fields when present.
- **Child spans:** tool calls (`started_at` → `ended_at`, tool name/kind/status, denied/error flags) and permission approval wait time.
- **Events:** selected trace events (status, errors) as span events, with bounded text.
- **Privacy:** prompts and tool outputs are omitted or truncated/redacted by default; include full content only behind an explicit opt-in flag. Never export environment values or credentials.
- **Failure handling:** exporter errors are logged once and ignored; a telemetry outage must never fail or delay a run. Batching and timeouts are mandatory.

## Non-goals

- No Supabase/CrewAI/other integration changes.
- No eval permission policy or approval "always allow" behavior via telemetry.
- No new endpoints, UI controls, or automatic upload of traces without the explicit env opt-in.
- No root span for eval harness runs unless they are recorded as runs on a later opt-in path.

## Approval needed before implementation

1. Approve the optional dependency group and package names.
2. Approve the environment variable names and default-off behavior.
3. Approve the default redaction level for prompts/tool outputs.

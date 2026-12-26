# Decisions

Add a short entry at the end of each completed phase.

## Phase N — <name>

- **Decision:**
- **Why:**

## Phase 0 — Baseline and contributor docs

- **Decision:** Keep the existing Streamlit, FastAPI, MongoDB, Redis, and ACP adapter design; document its safety boundaries and phase workflow in the repository.
- **Why:** The project already works and the improvement plan explicitly calls for incremental, reviewable changes that preserve its current stack.

## Phase 1 — Stability and safety gaps

- **Decision:** Keep OpenCode's current 3PIN process override for edit and bash. The audit showed a wildcard allow, broad read allow, and allow entries for question and plan entry; propose a process-only wildcard `ask` default while retaining edit/bash `ask`. Do not change the setting until the user approves.
- **Why:** The explicit ask rules protect edits and shell commands, but the reported wildcard allow leaves other permission classes permissive. A wildcard ask default narrows that behavior while preserving an approval path.

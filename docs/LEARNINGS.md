# Learnings

Add a short entry at the end of each completed phase.

## Phase N — <name>

- **What changed:**
- **Bugs found:**
- **What a learner should understand:**

## Phase 0 — Baseline and contributor docs

- **What changed:** Added root contributor instructions and templates for phase learnings and decisions.
- **Bugs found:** The sandbox cannot write pytest's default temp directory. With temp paths moved into the workspace, two ACP approval timing tests failed; 72 passed and 2 integration tests skipped.
- **What a learner should understand:** Pytest setup errors can come from the environment, while later assertion failures still need to be reported separately.

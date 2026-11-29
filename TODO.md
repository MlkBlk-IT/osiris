# TODO — OSIRIS (MCP-Osiris)

> One file, one place: this TODO.md (repo root) is the single backlog for OSIRIS.
> English, timestamped.

## Done — 2026-11-29
- [x] `debt_ledger.py` — unpaid tech-debt ledger (add/record/mark_paid/count_open/get_open/list_by_priority). Verified runtime: add -> open=1, mark_paid -> open=0.
- [x] `poteto.py` — compact step orchestrator (mark_done/mark_failed/retry/progress). Verified runtime: progress 33.33, retry_step -> True.
- [x] `task_orchestrator.py` — plan->steps->status executor with retry/resume. Verified runtime: run() returns full counters.
- [x] `memory.py` — cavemem compact store (LRU-capped).

## Open
- [ ] Orchestrator: test retry/stop_on_failure semantics — run() on a retried failing step returned completed=False with status='running'.
- [ ] Expose debt_ledger / poteto / task_orchestrator through the MCP tool surface (`osiris.call`) if the agent should drive them directly.
- [ ] debt_ledger: richer priority ordering + due dates; poteto: persistence roundtrip test (dumps/loads).

## Legacy remains
- [ ] See CHANGELOG.md [Unreleased] and any prior audit notes for outstanding items.

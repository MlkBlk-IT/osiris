# PROGRESS — OSIRIS (MCP-Osiris)

> One file, one place: this PROGRESS.md (repo root) is the single progress log for OSIRIS.
> English, timestamped. No entry without a real, re-runnable test.

---

## 2026-11-29 — Poteto orchestrator + cavemem + debt ledger

**Asked.** Add three capabilities to OSIRIS (reusing existing `core/` patterns, no
migration): a lightweight task orchestrator (poteto), a compact caveman-style memory
(cavemem), and an unpaid tech-debt ledger.

**Changed (`src/osiris/core/`).**

- `debt_ledger.py` (new) — unpaid-debt ledger, SQLite-backed. API: `add(description,
  priority, task_id, linked_task)`, `record(...)`, `mark_paid(debt_id)`, `count_open()`,
  `get_open()`, `get_all()`, `list_by_priority()`, `delete()`, `dump()`.
- `poteto.py` (new) — compact orchestrator. `Poteto(objective, steps, task_id, persist)`;
  properties `total_steps`, `current_step`, `completed_steps`; methods `mark_done()`,
  `mark_failed(reason)`, `can_retry()`, `retry_step()`, `skip_current()`,
  `progress_percentage()`, `has_failed()`, `to_dict()`/`from_dict()`, `dumps()`/`loads()`.
- `task_orchestrator.py` (new) — plan->steps->status executor with retry & resume.
  `make_orchestrator(objective, steps, max_retries, retry_delay, stop_on_failure)` ->
  `TaskOrchestrator`; `run()` returns `{task_id, objective, status, total_steps,
  completed_steps, failed_steps, completed, failed, updated_at}`.
- `memory.py` — extended (cavemem compact key->value store, LRU-capped).

**Verified (real runtime output, isolated temp DB).**

- `debt_ledger`: `add('missing retry guard', priority='high') -> id d_001a2264632ee`,
  `count_open() -> 1`; `mark_paid(id) -> True`, `count_open() -> 0`.
- `poteto`: total 3, `current_step='write'`; `mark_done()` -> `'test'`,
  `progress_percentage() -> 33.33`; `mark_failed('flake') -> has_failed()=True,
  can_retry()=True, retry_step()=True`.
- `task_orchestrator`: `run()` -> dict with full step counters (`ITEM4_RUNTIME_OK`).
- All three modules import clean under `sys.path.insert(0, 'src')`.

**Left open.** Orchestrator `run()` on a retried failing step returned `completed=False`
while `status='running'` — worth a dedicated test of retry/stop_on_failure semantics.

---

## 2026-11-06 — v0.1.2 (historical, see CHANGELOG.md)

npm E404 root cause, dashboard network exposure (loopback-only + token), wheel resources,
version drift, LoopGuard escalation, structured plan constraints, handoff ref leak, honest
lossless/UNVERIFIED integrity. Schema versioned via `PRAGMA user_version`. CI matrix adds
Windows + Python 3.13 + wheel smoke test.

---

_End of log._

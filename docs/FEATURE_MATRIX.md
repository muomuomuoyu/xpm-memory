# Feature Implementation Matrix

## Dependencies

- **Python Runtime Dependencies**: **0** (100% Python `>= 3.10` standard library)
- **System Dependencies**: Git `>= 2.42.0` (`git worktree add --orphan`), SQLite (bundled with Python; FTS5 optional with automatic fallback)

## Implementation Status

For the unpublished takeover candidate, **Verified** denotes relevant local tests, not independent live-client or all-platform certification. See [current audit](INTEGRITY_TAKEOVER.md).

| Feature / Component | Status | Verification Evidence / Limitations |
|---|---|---|
| Markdown + Git Worktree storage & `recover` | **Verified** | Tested across `test_xpm.py`, `test_recovery.py` (incomplete commit & staged deletion) |
| SQLite FTS5 hybrid search & fallback | **Verified** | Tested in `test_recovery.py`, `test_xpm_fixes.py`, `benchmark.py` |
| Configurable `PROFILES.json` module isolation | **Verified** | Tested in `test_xpm_fixes.py` |
| Context Governor (turn cap, dedup, request versions) | **Verified** | Tested in `test_governor.py` & `tests/context_comparison.py` |
| Generation & session cumulative budgets | **Accounting Only** | Recorded & reported in `context_ledger` / `usage_report`; not hard-capped across turns |
| Actual model request token usage | **Post-Hoc Accounting Only** | Imported via `ingest_usage` / `codex usage --events`; live pre-request cap not implemented |
| Multi-process locking, claims & `handoff`/`takeover` | **Verified** | Tested in `test_xpm.py` (cross-platform case semantics) & `test_recovery.py` |
| Lightweight Source Registry | **Verified** | Tested in `test_xpm_fixes.py` |
| Knowledge Identity (`knowledge_key`) & Lifecycle (`validity`) | **Verified** | Cross-category topic conflict guard, `supersedes` in `add()`/`update()`, tested in `test_integrity_v2.py` |
| Incremental Dependency Tracker (`memory_dependencies`) | **Verified** | SQLite-indexed candidate/file queries, rename/delete/branch-switch detection, `permanent_spec` protection |
| Stale Memory Guard & Context Invalidation | **Verified** | Automatic candidate validity check in `search`/`read`/`context`/hooks, deduplicated `XPM INVALIDATED` notices |
| Deterministic Verification Gate & Evidence Ledger | **Verified** | Operator-enrolled policy approval, policy/claim hash binding, task/input coverage, current evidence recheck, and version-bound operator confirmations. Generic command exit does not prove a specific technical claim. |
| v1 -> v2 Schema Migration (`migrate`) | **Verified** | SQLite Backup API, interrupt recovery, post-commit rollback, preserves historical session receipt bytes and legacy permanent specifications; 14 historical fixture files byte-matched to the published v0.1.0 Git blob IDs; final integrated candidate independently tested on Linux |
| Unity / Blender / Maven / JS Adapters | **Simulated Stubs Only** | `SimulatedValidator` stubs only; real client runtime adapters planned; simulated evidence cannot promote |
| Manual / Generic AI CLI (`tools/project_memory.py`) | **Verified** | Full task, search, claim, handoff, and receipt lifecycle |
| Codex CLI 11-event Hook dispatcher (simulated) | **Verified (Simulated)** | Tested in `test_xpm.py`, `test_recovery.py`, `test_governor.py` |
| Codex CLI native `hooks/list` & live enforcement | **Experimental / Pending Native Trust** | `codex app-server` discovers 11 hooks; live `ENFORCED` session requires user `/hooks` trust |
| Codex Desktop Hook UI | **Experimental** | Config generated; Desktop client review/trigger unverified |
| Google Antigravity Hook Adapter (`xpm/agy_hook.py`) | **Verified (Unit) / Experimental (Live App)** | Adapter & opt-out tested in `test_xpm_fixes.py`; live IDE session E2E unverified |
| DeepSeek Harness (DSH) | **CLI Verified / No Native Hooks** | Works via terminal CLI (`--agent dsh`); no native workspace hook interface observed |
| Asset snapshots & Blender/Unity unsaved-state detection (P1) | **Not Implemented** | Planned future work |
| Automatic parameter tuning & cost attribution (P2) | **Not Implemented** | Planned future work |

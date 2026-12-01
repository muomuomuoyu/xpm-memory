# Architecture & Feature Implementation Matrix

## System Overview

XPM separates **durable knowledge**, **search indexing**, and **runtime coordination** into three isolated layers:

1. **Git Memory Worktree (`.memory/`)**:
   - Stores formal knowledge (`chapters/`, `decisions/`, `failures/`), `sessions/`, `handoffs/`, `conflicts/`, `rules/`, `book/` category indexes, and `CONFIG.json` / `TAXONOMY.json` / `ALIASES.json` / `PROFILES.json`.
   - Every formal write is committed atomically on the `project-memory` branch.
2. **Rebuildable Search Index (`index.sqlite3`)**:
   - SQLite FTS5 virtual table (`fts`) + `docs` metadata table (`INDEX_VERSION = 3`).
   - Automatically falls back to token-matching if SQLite FTS5 is unavailable.
   - Can be discarded and rebuilt anytime via `xpm rebuild`.
3. **Runtime State & Context Ledger (`state.sqlite3`, `pending.json`, `writer.lock`)**:
   - Tracks tasks, turns, user request revisions (`requests`), context injections (`context_ledger`), resource locks (`locks`), tool evidence, receipts (`receipts`), and hook audit logs (`hook_audit`).
   - `pending.json` acts as a write-ahead recovery journal for Git + SQLite commits.

## Module Layout

| Module | Responsibility |
|---|---|
| `xpm/core.py` | `Memory` facade: `add`, `update`, `read`, `archive`, `dedup`, `compact`, `rebuild`, `validate`, `recover` |
| `xpm/storage.py` | Record schema (`KINDS`, `STATES`, `PROVENANCE_TYPES`), Markdown frontmatter serialization, process locking, Git helpers, sensitive-data rejection |
| `xpm/search.py` | `Index`: bilingual tokenization, `ALIASES.json` expansion, `PROFILES.json` module isolation, FTS5/BM25 + fallback ranking, duplicate detection |
| `xpm/tasks.py` | `Tasks`: `begin`, `context`, `checkpoint`, `finish`, `handoff`, `takeover`, `claim`, `release`, `run`, `verify_receipt` |
| `xpm/governor.py` | Context Governor & Context Ledger: turn/session budgets, `L0`-`L3` tiering, cross-hook deduplication, request chunking, usage import |
| `xpm/hooks.py` | Codex 11-event hook dispatcher (`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PreCompact`, `PostCompact`, `Stop`, `Interrupt`, `SessionEnd`, `SubagentStart`, `SubagentStop`) |
| `xpm/agy_hook.py` | Antigravity lifecycle hook adapter (`PreInvocation`, `SessionStart`, `Stop`) with opt-out detection |
| `xpm/registry.py` | Lightweight source registry (`sources check`, `sources scan`, `sources link`) skipping large binaries |
| `xpm/install.py` | `initialize`, `link`, `locate`, `configure_hooks`, `update_agents`, built-in `software` and `gamedev` profiles |
| `xpm/native.py` | Read-only Codex `app-server` hook discovery (`hooks/list`) |
| `xpm/cli.py` | Unified CLI entry point (`xpm`) |

## Feature Implementation Matrix (Verified vs Experimental vs Not Implemented)

| Feature | Status | Evidence / Notes |
|---|---|---|
| Markdown + Git Worktree storage & `recover` | **Verified** | Tested in `test_xpm.py`, `test_recovery.py` (including incomplete commit & staged deletion) |
| SQLite FTS5 hybrid search & fallback | **Verified** | Tested in `test_recovery.py`, `test_xpm_fixes.py`, `benchmark.py` |
| Configurable `PROFILES.json` module isolation | **Verified** | Tested in `test_xpm_fixes.py` |
| Context Governor & Context Ledger | **Verified** | Tested in `test_governor.py` & `tests/context_comparison.py` |
| Multi-process locking, claims & `handoff`/`takeover` | **Verified** | Tested in `test_xpm.py`, `test_recovery.py` |
| Lightweight Source Registry | **Verified** | Tested in `test_xpm_fixes.py` |
| Codex 11-event Hook dispatcher (simulated) | **Verified** | Tested in `test_xpm.py`, `test_recovery.py`, `test_governor.py` |
| Codex CLI native `hooks/list` discovery | **Verified (Discovery)** | `tools/native_verify.py` & `xpm/native.py`; live enforcement requires user `/hooks` trust |
| Antigravity Hook Adapter (`xpm/agy_hook.py`) | **Verified (Unit)** / **Pending Live App E2E** | Tested in `test_xpm_fixes.py`; live IDE session E2E unverified |
| Codex Desktop Hook UI | **Experimental** | Config generated; Desktop client review/trigger unverified |
| DeepSeek Harness native Hooks | **Not Supported by Host** | No native hook interface observed; use CLI + `AGENTS.md` |
| P1 Asset snapshots / Blender & Unity unsaved-state detection | **Not Implemented** | Planned future work; not included in this release |
| P2 Automatic parameter tuning / cost attribution | **Not Implemented** | Planned future work; not included in this release |

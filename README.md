# XPM — Cross-AI Project Memory & Context Governor

[中文说明 (README.zh-CN.md)](README.zh-CN.md)

**XPM** is an **Alpha-stage** (`v0.2.0a2`), lightweight, local-first, zero-dependency Python system for persistent cross-AI project memory, task handoff, resource locking, knowledge integrity, deterministic verification, and low-token context governance.

It stores formal knowledge (`chapter`, `decision`, `failure`) and session logs as structured Markdown in an isolated Git worktree (`.memory/`), indexed by a rebuildable SQLite FTS5 database (`index.sqlite3`) and a transactional runtime ledger (`state.sqlite3`).

> **Alpha update (0.2.0a2).** This version fixes persistence opt-out, turn registration, source validation, constraint recovery, concurrent indexing, and verification evidence. Migration rollback restores the original file bytes, including Windows line endings. Live client acceptance is tracked in the [feature matrix](docs/FEATURE_MATRIX.md). See the [repair and upgrade notes](docs/REPAIR_NOTES_v0.2.0a2.md) for details.

## Key Features

- **Ultra-Low Token Context Governor & Context Ledger**:
  - Budgets context per turn/session (`L0` rules & user requirements, `L1` active checkpoints, `L2` compact titles/summaries/IDs, `L3` on-demand full reads).
  - Cross-hook & cross-turn deduplication by `(memory_id, revision, content_hash)` so already-loaded records are not re-injected.
  - Branch/commit awareness excludes incompatible branch experiments from automatic candidates.
- **Zero Third-Party Python Runtime Dependencies**: Pure Python 3.10+ standard library; requires system Git (`>= 2.42.0` for `git worktree add --orphan`) and SQLite (with FTS5 and automatic token-matching fallback).
- **Recoverable Git + SQLite Transactions**: Write-ahead `pending.json` journal with process locking (`writer.lock`), tamper-evident task receipts, and `recover` / `rebuild --damaged` recovery.
- **Cross-AI Task Handoff & Resource Claims**: Shared read locks and exclusive write claims (`claim` / `release` / `run`), plus `handoff` / `takeover` across AI tools (Codex, Antigravity, DeepSeek Harness, or manual CLI).
- **Configurable Domain Profiles & Aliases**: Built-in `software` and `gamedev` category templates, custom `TAXONOMY.json`, `ALIASES.json`, and optional `PROFILES.json` for module-isolated retrieval.
- **Lightweight Source Registry**: Tracks referenced project files (`sources check` / `sources scan`) with SHA-256 for text/docs and stat-only tracking for large binaries.

## Quick Start

### 1. Install

```bash
# Standard install (or editable: pip install -e .)
pip install .
```

Or run directly without `pip install`:

```bash
python -m xpm.cli --help
```

### 2. Initialize & Link a Project

Keep the memory worktree and runtime directory **outside** your main project repository:

```bash
xpm init /path/to/MyProject_Memory --runtime /path/to/MyProject_Runtime --name "MyProject" --profile software --link-project /path/to/MyProject
```

### 3. Basic Workflow

```bash
cd /path/to/MyProject
python tools/project_memory.py doctor
python tools/project_memory.py begin "Implement rate limiter" --agent manual
python tools/project_memory.py search "rate limiter"
python tools/project_memory.py read <8-char-id> --task <task-id>
python tools/project_memory.py finish <task-id> --status completed --summary "Implemented token bucket limiter" --tags gateway,ratelimit
```

## Platform Support Status

| Platform | Integration | Status | Notes |
|---|---|---|---|
| **Manual / Any AI CLI** | `python tools/project_memory.py` + `AGENTS.md` | **Verified** | Full task, search, claim, handoff, and receipt lifecycle |
| **Codex CLI** | `.codex/hooks.json` (11 events) + `codex install` | **Adapter tests passed / native acceptance pending** | Generates 11 hook definitions; an untrusted project may expose zero enabled hooks. `codex doctor` reports observed trust warnings. |
| **Codex Desktop** | Project `.codex/hooks.json` | **Experimental** | Config generated; live Desktop hook review/trigger unverified |
| **Google Antigravity** | `xpm/agy_hook.py` (`PreInvocation`, `SessionStart`, `Stop`) + `AGENTS.md` | **Verified (Unit/Adapter)** / **Pending Live App E2E** | Adapter & opt-out tested in unit tests; live IDE session E2E pending |
| **DeepSeek Harness (DSH)** | `AGENTS.md` + CLI (`--agent dsh`) | **Verified (CLI)** / **No Native Hooks** | Works via terminal CLI; no native workspace hook interface observed |

See [docs/platforms.md](docs/platforms.md) and [docs/architecture.md](docs/architecture.md) for the complete implementation matrix.

## Observed Performance & Context Reduction (Alpha)

- **Context Reduction (`tests/context_comparison.py`)**: In a deterministic local payload replay (8 synthetic records, 3 turns + 1 compaction, 3 critical constraints), XPM (`xpm_governed`) emitted **453** estimated tokens vs. **3,236** for traditional full-memory loading (**86.0% reduction**), with `1.000` constraint retention and `1.000` retrieval recall. *Scope note: token counts are heuristic estimates (`xpm.search.weight`), not live model API billing (`model_measurements: null`).*
- **Search & Memory (`tests/benchmark.py --size 1000`)**: Across 1,000 synthetic records in an isolated SQLite FTS5 + Git worktree, hybrid search median latency is **5.74 ms** (P95 **6.13 ms**), context assembly is **6.64 ms**, and peak Python search allocation (`tracemalloc`) is **80.2 KiB** in the Linux takeover audit candidate. This synthetic text benchmark is not a full dependency-heavy workload.

## Documentation

- [v0.2.0a2 Repairs & Upgrade Notes](docs/REPAIR_NOTES_v0.2.0a2.md)
- [Installation & Uninstallation](docs/installation.md)
- [Usage & CLI Reference](docs/usage.md)
- [Architecture](docs/architecture.md) & [Feature Matrix](docs/FEATURE_MATRIX.md)
- [Platform Integration Guide](docs/platforms.md)
- [Context Governor](docs/context-governor.md)
- [Codex Hooks Guide](docs/codex.md)
- [Troubleshooting & Recovery](docs/troubleshooting.md)
- [Test Report](docs/reports/TEST_REPORT.md) & [Benchmark Report](docs/reports/BENCHMARK_REPORT.md)

## Fictional Demo

Try XPM with the included fictional **Starlight Gateway** demo (no real project data):

```bash
python examples/seed_demo.py --memory /tmp/demo_mem --runtime /tmp/demo_runtime
```

## License

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE) and [SECURITY.md](SECURITY.md).

# XPM system architecture

XPM persists engineering state across changes of agent, model, or session. AI clients and human developers work through the CLI or a platform adapter. They continue to use their existing editor, Git repository and CI/CD for the actual source, assets, tests and build outputs.

## State and storage

| Layer | Responsibility |
| --- | --- |
| Integration | The generic `xpm` CLI and generated `AGENTS.md` protocol expose project operations. Native hooks invoke those operations on supported client events. See [platform coverage](platforms.md). |
| Engineering state | The core tracks task ownership, requests, checkpoints, claims, source validity, verification evidence and context delivery attempts. The team assigns and schedules tasks. |
| Git memory worktree | `.memory/` contains durable Markdown records, rules, configuration, and session and handoff archives on the `project-memory` branch. Revisions and receipts can be traced through Git. |
| Search index | `index.sqlite3` indexes durable records and can be rebuilt with `xpm rebuild`. FTS5 has an automatic token-matching fallback. |
| Runtime ledger | `state.sqlite3` holds operational state including active tasks, `user_requests`, `checkpoints`, `resources`, `context_ledger`, verification evidence and receipts. The runtime belongs to the project and has its own lifecycle. |
| Transaction recovery | `pending.json` records recoverable writes that span Git and SQLite. Process locks serialize publication and lifecycle changes. `xpm recover` reconciles incomplete transactions. |

The default setup links a project to its memory worktree and runtime via the generated local configuration. Successors need access to the intended project checkout, memory worktree and corresponding runtime. A rebuilt search index cannot restore the runtime ledger.

## Controlled handoff

The outgoing participant records a checkpoint and can publish a handoff. A successor inspects the task, source baseline and claims. After confirming that work and tools have stopped, an operator or successor can recover the task and transfer ownership. A resumed archived task starts a linked round after the prior round's tools and claims are resolved. See the [handoff procedure](usage.md#cross-ai-handoff--takeover).

Claims govern declared resources through the CLI and supported hook paths. They are advisory for processes that write directly to the project outside those paths. The current runtime coordinates local processes.

## Module layout

| Module | Responsibility |
| --- | --- |
| `xpm/core.py` | Record lifecycle, revisions, dependency-aware retrieval, Git publication, recovery and index rebuild |
| `xpm/storage.py` | Record schema, Markdown serialization, process locking, Git helpers and sensitive-data rejection |
| `xpm/search.py` | Search index, term matching, FTS5, alias expansion, module profiles and duplicate detection |
| `xpm/tasks.py` | Task lifecycle, handoff, resource claims, tool observations and receipt verification |
| `xpm/governor.py` | Per-turn injection budgets, context ledger, user request versions, deduplication and usage import |
| `xpm/registry.py` | Source registry, fingerprints and incremental knowledge dependency checks |
| `xpm/verify.py` and `xpm/operator.py` | Verification policies, validators, evidence and operator authorization |
| `xpm/hooks.py` and `xpm/native.py` | Codex event dispatcher and read-only native hook discovery |
| `xpm/agy_hook.py` | Antigravity lifecycle hook adapter |
| `xpm/install.py` and `xpm/cli.py` | Initialization, project linking, hook configuration and CLI entry points |

The [feature matrix](FEATURE_MATRIX.md) records implementation and verification status. The [Context Governor guide](context-governor.md) describes budget enforcement and accounting.

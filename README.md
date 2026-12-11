# XPM — Cross-AI Project Memory

[简体中文](README.zh-CN.md) · [Quick start](#quick-start) · [Platform integration](#platform-integration) · [Documentation](#documentation)

**Engineering State & Context Governance for Multi-Agent Software Development.**

**Agents are replaceable. Engineering state is persistent.**

XPM is AI-agnostic software engineering infrastructure designed for large-scale multi-agent development.

- **Engineering state** records current requirements, decisions, task ownership, checkpoints, resource claims, and verification evidence across agents and sessions.
- **Context governance** determines what a task needs to see. It checks knowledge validity, protects required constraints, budgets optional context per turn, and deduplicates emitted fragments.

A fresh agent with project access can recover the task and load the context it needs to continue.

[**v0.3.0**](https://github.com/muomuomuoyu/xpm-memory/releases/tag/v0.3.0) adds a persistent default retrieval scope for tasks. The generic CLI supports the full handoff workflow. Windows live acceptance for Codex CLI hooks was recorded in v0.2.0, with details under [platform integration](#platform-integration).

## AI agent hot-swapping

A fresh agent with access to the project and its XPM state can recover the current requirements, checkpoint, Git baseline, resource claims, and relevant knowledge. The state belongs to the project, independent of the model, vendor, session, context window, and host memory service. The incoming agent follows the XPM protocol through a shell or a supported integration.

Switch when a quota runs out, a context window fills, a chat closes, or a service goes offline. Use the same handoff to change models for cost or capability, bring in a specialist or a different developer, or resume a project months later.

**Controlled takeover** changes who owns the task. Live model inference and in-flight tools stay with their original processes. Confirm that the outgoing agent and related tools have stopped, inspect the checkpoint, source baseline and claims, recover an interrupted task, then take over with a new session. An archived round can be continued as a new linked round after its outstanding tools and claims are resolved.

Across devices or clouds, the successor needs authorized access to the intended source checkout and artifacts, the memory worktree, and the corresponding runtime state. A cloud agent needs a workspace through which those resources are reachable. See the [CLI handoff procedure](docs/usage.md#cross-ai-handoff--takeover).

## Why XPM exists

A long-running project accumulates decisions, requirements, failed approaches, dependencies, parallel work, and test evidence. When an agent changes, the team needs to know which requirements still apply, which findings match the current code, who owns a resource, and what remains to be verified. A larger context window can hold more of that material. The project still needs explicit rules for consistency, ownership, invalidation, and acceptance.

## Why XPM is different

These are architectural baselines. Individual file-based or retrieval-based products may add their own engineering controls.

| Dimension | Plain Markdown memory | Vector retrieval / RAG memory | XPM |
| --- | --- | --- | --- |
| Primary goal | Record information | Recall relevant information | Engineering continuity |
| Managed unit | Files and text | Chunks and embeddings | Knowledge, tasks, revisions, evidence |
| Knowledge versioning | File history or external tooling | Implementation-dependent | Versioned engineering records |
| Knowledge validity | Review or additional tooling | Additional validation | Dependency tracking and validity checks |
| Agent hot-swapping | Additional workflow | Additional workflow | Controlled task takeover |
| Cross-vendor handoff | Manual handoff or extensions | History recall or extensions | Generic project protocol |
| Parallel agents | External coordination | External coordination | Shared reads and exclusive write claims |
| Engineering acceptance | External checks | External checks | Deterministic evidence gates |
| Context governance | Loading policy | Retrieval policy | Tiered budgets and a context ledger |
| Failure recovery | External recovery | Implementation-dependent | Journaled writes and task recovery |
| Typical use | Project notes and guidance | Semantic lookup and recall | Long-running, complex projects |

Markdown carries the durable records. Git preserves their history, and SQLite supports indexing and coordination. Semantic relevance and engineering validity answer different questions. Recovering a task also requires its state, ownership and checkpoint. Passing acceptance requires current evidence.

## Software engineering principles

XPM uses deterministic software engineering controls to govern work performed by nondeterministic agents.

| Principle | How XPM applies it |
| --- | --- |
| Version control | A dedicated Git memory worktree, record revisions and content hashes, branch and base-commit metadata, history and revision conflict checks |
| Configuration management | Project rules, versioned user requirements, configurable taxonomies and module-scoped retrieval profiles |
| Task lifecycle | Registration, states, checkpoints, pause and resume, recovery, handoff, takeover, and archived rounds with receipts |
| Concurrency control | Multi-process coordination, shared read claims, exclusive write claims, and overlapping-path conflict checks for declared operations |
| Dependency management | Source references and fingerprints, incremental validity checks for changed, renamed or missing files, and branch-aware retrieval |
| Transaction recovery | A write-ahead journal coordinates Git publication with SQLite updates. Recovery reconciles interrupted writes, and the search index can be rebuilt. |
| Quality assurance | Operator-approved policies, evidence bound to claims or tasks and observed inputs, acceptance gates, and Git-backed task receipts |
| Context governance | L0–L3 context, on-demand reads, per-turn injection budgets, deduplication, and recovery after compaction |
| Separation of concerns | The executor, integration protocol, state manager, durable knowledge, search index, runtime ledger, and project resources have distinct roles. |

## Engineering state management

- **Durable knowledge** records rules, decisions, reference material, failed approaches and handoff or session records. Formal knowledge has a revision, a validity state, and source or evidence links where applicable.
- **Operational state** records tasks, user request revisions, checkpoints, claims, tool observations, and receipts. Participants can inspect the same state through the CLI.
- **Search** surfaces candidate knowledge through SQLite FTS5 with an automatic token-matching fallback. The index is rebuildable. XPM is local-first, has zero third-party Python runtime dependencies, and requires only Python with SQLite and system Git for core operation. A vector index or embeddings could supplement retrieval as a future extension.

## System architecture

```mermaid
flowchart TB
    A["AI execution · Codex, Claude, Gemini, Antigravity, DeepSeek, local models, humans"]
    I["Integration · generic CLI, AGENTS.md, platform hooks and adapters"]
    X["XPM engineering state · task lifecycle, takeover, resource coordination, knowledge integrity, context, evidence, recovery"]
    subgraph P["Persistence"]
        K["Git memory worktree · durable knowledge and archives"]
        S["SQLite search index · rebuildable"]
        R["SQLite runtime ledger · tasks, claims, context and evidence"]
        J["Write-ahead recovery journal"]
        K --> S
    end
    F["Project resources · source, assets, documents, tests, build artifacts"]
    A --> I --> X
    X --> K
    X --> S
    X --> R
    X --> J
    A -->|"work through editors, Git and CI/CD"| F
    X -->|"tracks references, claims and evidence"| F
```

Editors, Git and CI/CD continue to operate on the project files. XPM governs the state and evidence that participants use to coordinate that work. See the [architecture guide](docs/architecture.md).

## Multi-agent development workflow

This is an illustrative lifecycle for the fictional **Starlight Gateway**. The client labels show the evidence available for each integration.

```mermaid
flowchart TD
    C["N · Codex CLI designs the system and implements core code"]
    K["XPM saves requirements, decisions, claims and a checkpoint"]
    S["Codex quota runs out or its session closes"]
    A["E/U · A fresh Antigravity agent reads rules, task state, knowledge and claims"]
    H["Confirm the old agent and tools stopped, review the baseline, recover and take over"]
    M["Antigravity develops the module and saves its checkpoint"]
    R["P · Claude Code reviews the change via the project protocol"]
    T["C · DeepSeek Harness runs tests, analyzes failures and tunes the module via CLI"]
    V["Human developer reviews the changes and accepts the result"]
    X["XPM retains the shared engineering state and evidence"]
    C --> K --> S --> A --> H --> M --> R --> T --> V --> X
```

**N** = native live-client acceptance. **C** = verified CLI workflow. **E** = experimental integration, with adapter tests where specified. **U** = live-client acceptance pending. **P** = generic protocol route for a capable client, with platform-specific acceptance unverified.

**Parallel example.** Six agents can own architecture, frontend, backend, database, testing and code review tasks independently. Register each task, claim declared write paths, and use shared read claims for inspection. If two tasks need to edit the same resource, coordinate ownership before the second write. Use checkpoints and receipts for dependent work. Each participant can use a separate chat. The team assigns and schedules the work.

## Designed for large-scale projects

The design targets long-lived enterprise systems, multi-module and multi-repository codebases, major refactors, AAA game and Unity/Unreal Engine/Blender workflows, and research or engineering programs spanning multiple languages and toolchains. Give each agent the current state and context for its task, with broader knowledge available on demand.

The published evidence covers core regressions, local synthetic workloads, and specific client workflows. Dependency-heavy scale tests, 100,000-record validation, cluster-wide multi-repository coordination, distributed execution, and production stress testing remain open.

## Platform integration

| Client or path | Status | Entry point and scope |
| --- | --- | --- |
| Manual, human or generic AI CLI | **C · Verified CLI workflow** | `xpm` or `python tools/project_memory.py` with `AGENTS.md`. Task, retrieval, claim, handoff and receipt lifecycle. |
| OpenAI Codex CLI | **N · Live on Windows** | Project `.codex/hooks.json`, with user trust via `/hooks`. Tested on Codex CLI 0.153.4 for task and tool events, opt-out, conflict denial, receipts, compaction recovery and interruption. |
| Codex Desktop | **E/U · Experimental** | Generates project hook configuration. Live hook review and firing await acceptance. |
| Google Antigravity | **E/U · Adapter tests** | `xpm-agy-hook` handles `PreInvocation`, `SessionStart` and `Stop` in adapter tests. Live IDE acceptance is pending. |
| DeepSeek Harness (DSH) | **C · CLI verified** | Terminal CLI with `--agent dsh`. No native workspace hook interface was observed. |
| ChatGPT, Claude / Claude Code, Gemini, DeepSeek, GitHub Copilot, Cursor, local models and other agents | **P · Generic protocol** | Requires shell or equivalent integration, protocol execution capability and access to project resources. Platform-specific acceptance is unverified. |

See the [platform guide](docs/platforms.md), [feature matrix](docs/FEATURE_MATRIX.md), and [Codex hook setup](docs/codex.md).

## Knowledge integrity and verification

Stable knowledge identities and revisions preserve the history of technical decisions. When tracked sources or the applicable Git baseline change, XPM checks the affected knowledge and can exclude stale or incompatible records from normal retrieval. In supported hook paths it can flag invalidated items that a session already read.

Acceptance is a separate step from archiving progress. An enrolled operator approves an exact verification policy, then XPM records and rechecks evidence against the policy, task or claim, and observed project inputs. Evidence may come from scoped executable assertions or reviewed file fingerprints. Human and visual acceptance use version-bound operator confirmations. A task summary records reported work. Claim promotion and verified acceptance require matching evidence, and a generic successful command exit alone is insufficient. See the [integrity and verification audit](docs/INTEGRITY_TAKEOVER.md).

## Context Governor and Context Ledger

| Level | Context |
| --- | --- |
| L0 | Project rules and current user requirements |
| L1 | Active task state and checkpoint |
| L2 | Relevant summaries, titles and record IDs |
| L3 | Full record bodies on demand |

The Governor budgets estimated injected context per turn. The Ledger tracks emitted fragments and request revisions and deduplicates across hooks and turns in the active context generation. Required constraints and recovery fragments can exceed the normal cap. Compaction recovery restores the essential task state and requirements. Generation and session totals are accounting. Actual model usage can be imported after the request where supported. See [enforcement and accounting](docs/context-governor.md).

## Quick start

Requires **Python 3.10+** with SQLite and **Git 2.42+**. From the source checkout, run `python -m pip install .`. To invoke the CLI from source without installation, run `python -m xpm.cli --help`. A wheel and upgrade instructions are available from the [release](https://github.com/muomuomuoyu/xpm-memory/releases/tag/v0.3.0) and [installation guide](docs/installation.md).

In a scratch directory, create and link a fictional project. Keep the memory worktree and runtime outside the project directory.

```bash
mkdir starlight-gateway
xpm init ./starlight-gateway-memory --runtime ./starlight-gateway-runtime --name "Starlight Gateway" --profile software --link-project ./starlight-gateway
cd starlight-gateway
python tools/project_memory.py doctor
python tools/project_memory.py begin "Review rate limiter design" --agent manual
```

Replace `TASK_ID` with the task ID from `begin`. Save what the next participant needs and pause the open task when you stop work.

```bash
python tools/project_memory.py checkpoint TASK_ID --completed "Opened the design review" --remaining "Review refill edge cases"
python tools/project_memory.py handoff TASK_ID
python tools/project_memory.py pause TASK_ID
```

In a fresh session in the same linked project, inspect the task and verify that the previous agent and its tools have stopped before using `--confirm-stopped`.

```bash
python tools/project_memory.py active
python tools/project_memory.py handoff TASK_ID --inspect
python tools/project_memory.py rules
python tools/project_memory.py locks --task TASK_ID
python tools/project_memory.py recover --task TASK_ID --confirm-stopped
python tools/project_memory.py takeover TASK_ID --agent review-agent --session review-session --reason "Continue the design review" --confirm-stopped
python tools/project_memory.py context --task TASK_ID
```

Read any selected result with `python tools/project_memory.py read RECORD_ID --task TASK_ID`, using its record ID or unique eight-character prefix. After actually completing the review, archive the outcome:

```bash
python tools/project_memory.py finish TASK_ID --status completed --summary "Reviewed the refill edge cases" --tags gateway,review
```

Use the [fictional rate limiter design](examples/demo-project/docs/rate-limiter.md) as the subject of the review. For seeded examples, see the [fictional demo](examples/demo-project/README.md) and [seeding script](examples/seed_demo.py). See [CLI usage](docs/usage.md) for claiming files, continuing archived rounds, and inspecting task records.

Use `begin --scope NAME` to save a default retrieval scope. Task-bound retrieval, takeover and linked rounds reuse the recorded scope. See [task-scoped retrieval](docs/usage.md#task-scoped-retrieval).

## Benchmarks and verification

- **Release verification.** The [v0.2.0 release](https://github.com/muomuomuoyu/xpm-memory/releases/tag/v0.2.0) records 113 source regressions and four installed-wheel self-tests. Its [12-job CI matrix](https://github.com/muomuomuoyu/xpm-memory/actions/runs/46873357250) passed on Windows, Linux and macOS with Python 3.10–3.13. Native client evidence is listed separately under [platform integration](#platform-integration).
- **Context replay.** XPM emitted **453** estimated tokens versus **3,236** for full-memory loading, an **86.0%** reduction in a local replay of eight synthetic records, three turns, one compaction and three critical constraints. Both groups retained all three constraints and retrieved all expected knowledge. Counts use the `xpm.search.weight` heuristic. The replay has no live model usage or billing data.
- **Synthetic retrieval.** At 1,000 synthetic records on Windows with Python 3.13.3, Git 2.52.0 and SQLite 3.49.1 with FTS5, hybrid search took **7.87 ms median / 8.29 ms P95**. Context assembly took **8.79 ms median**, and peak traced Python allocation for a search was **84.9 KiB**. These measurements cover an isolated synthetic text workload. See the [benchmark report](docs/reports/BENCHMARK_REPORT.md) for reproduction and historical results.

## Limitations and roadmap

- **Local coordination.** The CLI and hooks coordinate participating tools through a shared local runtime. Distributed scheduling, cross-cloud state synchronization, and autonomous team orchestration are outside v0.3.0.
- **Evidence scope.** Operator enrollment and evidence checks operate within the local trust boundary. Processes with the same filesystem privileges can alter local state. Unity, Blender, Maven, and JavaScript/TypeScript verification adapters are simulated stubs whose evidence cannot pass acceptance.
- **Open work.** Live Desktop and Antigravity acceptance, heavy dependency and multi-repository workloads, asset snapshots and unsaved-editor-state detection, automatic tuning, and cost attribution still need work. Session-wide hard caps and live pre-request model token caps are unimplemented. See the [feature matrix](docs/FEATURE_MATRIX.md).

## Documentation

- [Installation, upgrade and removal](docs/installation.md) · [CLI reference and handoff](docs/usage.md) · [Troubleshooting and recovery](docs/troubleshooting.md)
- [Architecture](docs/architecture.md) · [Feature matrix](docs/FEATURE_MATRIX.md) · [Context governance](docs/context-governor.md)
- [Platform integration](docs/platforms.md) · [Codex hooks](docs/codex.md) · [Knowledge integrity audit](docs/INTEGRITY_TAKEOVER.md)
- [Changelog](CHANGELOG.md) · [Alpha repair notes](docs/REPAIR_NOTES_v0.2.0a2.md) · [Historical v0.1.0 test report](docs/reports/TEST_REPORT.md)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and test instructions. Reproduce integration changes in isolated, fictional projects and document the client, platform, and scope of any live acceptance.

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE) and [SECURITY.md](SECURITY.md).

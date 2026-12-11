# AI platform integration

An agent can use XPM from a clean session if it can follow the project protocol and access the workspace, worktree and corresponding runtime. The generated `AGENTS.md` section describes the shared CLI workflow. Native hooks are a separate layer of automation whose coverage depends on the client and platform.

| Platform or path | Integration | Evidence |
| --- | --- | --- |
| **Manual / generic CLI** | `AGENTS.md` with `xpm` or `python tools/project_memory.py` | Verified task, search, claim, handoff and receipt lifecycle. |
| **Codex CLI** | Project `.codex/hooks.json`, 11 events, user trust via `/hooks` | Windows live acceptance in Codex CLI 0.153.4. Coverage includes task and tool events, persistence opt-out, conflict denial, archival receipts, compaction recovery and interruption. |
| **Codex Desktop** | Project hook configuration | Experimental. Live hook review and firing await acceptance. |
| **Google Antigravity** | `xpm-agy-hook` and `AGENTS.md` | Adapter and opt-out tests pass. Live IDE acceptance is pending. |
| **DeepSeek Harness (DSH)** | `AGENTS.md` with terminal CLI and `--agent dsh` | Verified CLI use. No native workspace hook interface was observed. |
| **Other agents** | Generic protocol with a shell or equivalent integration | Open to clients that can execute the protocol and reach the required resources. Platform-specific acceptance is unverified. |

See the [feature matrix](FEATURE_MATRIX.md), [Codex hook guide](codex.md) and [CLI handoff procedure](usage.md#cross-ai-handoff--takeover).

## Antigravity adapter

`xpm/agy_hook.py` reads Antigravity hook JSON from standard input and emits JSON on standard output.

- `SessionStart` and `PreInvocation` can register a task and emit compact project context.
- `Stop` can request one continuation when task archiving is still needed.
- The adapter recognizes supported persistence opt-out phrases, including `no memory persistence` and `禁止写入记忆`.

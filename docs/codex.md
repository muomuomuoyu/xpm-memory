# Codex Hooks Integration & Verification

Project hook config is generated at `<project>/.codex/hooks.json`, invoking `<project>/.codex/hooks/xpm_hook.py`, which delegates to `xpm/hooks.py`. All events run synchronously.

| Event | XPM Action |
|---|---|
| `SessionStart` | Silent on normal startup; injects recovery/compact context when `source=compact` |
| `UserPromptSubmit` | Registers turn & sanitized user prompt; prepares budgeted context |
| `PreToolUse` | Verifies retrieval token, checks resource claims & protected XPM core paths |
| `PostToolUse` | Records tool status, paths, and file metadata diffs as evidence |
| `PreCompact` | Persists task progress, loaded versions, claims, and remaining items |
| `PostCompact` | Marks post-compaction state for `SessionStart(compact)` |
| `Stop` | Archives turn results & verifies Git receipt; at most 2 continuation prompts if key semantics are missing |
| `Interrupt` | Persists interrupt checkpoint and preserves active claims |
| `SessionEnd` | Saves incomplete session state and last checkpoint |
| `SubagentStart` | Associates subagent with parent task and loads essential rules |
| `SubagentStop` | Saves subagent report and evidence to parent task |

## Enabling in Codex CLI

```bash
cd /path/to/MyProject
python tools/project_memory.py codex install
python tools/project_memory.py codex doctor
codex -C /path/to/MyProject
```

Inside Codex CLI, run `/hooks`, review each XPM project hook entry, and trust it.

```bash
python tools/project_memory.py --json codex status
python tools/project_memory.py --json codex audit
python tools/project_memory.py --json codex receipts
```

- `DEGRADED`: Config, trust, or native execution evidence is incomplete.
- `ENFORCED`: Hooks are trusted and core events have live execution evidence.
- `RECOVERY`: Unfinished transaction or state corruption requires `recover`.

## Native Verification

```bash
python -m tools.native_verify --project /path/to/MyProject --sessions 1 --archive
```

This runs a synthetic read-only task to verify real hook events, auto-archival, Git receipts, and `Stop` retry count. It exits cleanly if hooks are still `untrusted`.

# Troubleshooting & Recovery

## Diagnostics

```bash
python tools/project_memory.py doctor
python tools/project_memory.py --json status
python tools/project_memory.py validate
```

## Common Issues

### 1. Interrupted Transaction (`pending.json` exists)
Run:
```bash
python tools/project_memory.py recover
```
XPM replays any uncompleted Git + SQLite transaction if working tree integrity checks pass.

### 2. Corrupted Search Index (`index.sqlite3`)
`index.sqlite3` is completely rebuildable from `.memory/` Markdown files:
```bash
python tools/project_memory.py rebuild --damaged
```
The damaged file is backed up before rebuilding. **Never delete `state.sqlite3`**, which holds active tasks, locks, receipts, and request history.

### 3. PowerShell JSON Quoting Errors
In PowerShell, single-quoted or unescaped JSON in `--data` can fail to parse. Prefer `--file <path.json>` or direct flags on `finish` (`--status`, `--summary`, `--tags`) and `checkpoint` (`--completed`, `--remaining`, `--next-step`).

### 4. Editing Protected XPM Core Files Under Codex Hooks
When Codex Hooks are active, `PreToolUse` blocks edits to XPM core files unless maintenance mode is enabled:
```bash
python tools/project_memory.py codex maintenance enter --session <session-id> --reason "Upgrade XPM"
# ... perform edits ...
python tools/project_memory.py codex maintenance exit --session <session-id>
```

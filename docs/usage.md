# Usage & CLI Reference

Global flags (`--memory`, `--project`, `--json`, `--quiet`, `--debug`) go **before** the subcommand:

```bash
python tools/project_memory.py --json active
```

Exit codes: `0` = success, `2` = input/state/execution error.

When using `--memory` from outside a linked project, provide `--project` for source verification. A store that has observed multiple project roots cannot infer the intended worktree from its last access. An unconfirmed read preserves the stored revision and temporarily withholds the verified badge.

## Task Lifecycle

```bash
# Start a task (returns task ID + initial retrieval)
python tools/project_memory.py begin "Fix token bucket refill" --agent manual

# Search formal knowledge (summary + IDs only, low-token)
python tools/project_memory.py search "rate limiter"
python tools/project_memory.py failures --category 01_architecture

# Read full record body by 8-char prefix (recorded in Context Ledger)
python tools/project_memory.py read <8-char-id> --task <task-id>

# Claim resources before editing shared files/assets
python tools/project_memory.py claim <task-id> src/gateway.py

# Run external scripts with declared resource scope
python tools/project_memory.py run <task-id> --resource src/gateway.py -- python scripts/check.py

# Save milestone checkpoint
python tools/project_memory.py checkpoint <task-id> --completed "Updated refill logic" --remaining "Run load test"

# Finish & archive task (no JSON escaping needed)
python tools/project_memory.py finish <task-id> --status completed --summary "Fixed token bucket refill and verified unit tests" --tags gateway,ratelimit

# Release remaining claims
python tools/project_memory.py release <task-id>
```

Codex-owned tasks require `executed`, `affected_files`, `tests`, `failures`, and `remaining`. Use a UTF-8 JSON result file, or supply all flags, including explicit empty strings for empty lists:

```bash
python tools/project_memory.py finish <task-id> --status completed --summary "Completed the read-only review" --tags review --executed "Inspected the supplied files" --affected-files "" --tests "Not run" --failures "" --remaining ""
```

Record the actual outcome; the summary and test text do not grant technical verification. `handoff --inspect` is read-only and rejects `--file`, `--data`, and `--stdin`. Archived tasks reject new checkpoints.

## Cross-AI Handoff & Takeover

```bash
# Inspect active tasks and handoff metadata
python tools/project_memory.py active
python tools/project_memory.py handoff <task-id> --inspect

# Confirm old process stopped, then take over from another AI agent
python tools/project_memory.py recover --task <task-id> --confirm-stopped
python tools/project_memory.py takeover <task-id> --agent antigravity --session <session-id> --reason "Continue verification" --confirm-stopped
```

## Knowledge Maintenance

```bash
# Add formal knowledge from JSON
python tools/project_memory.py add --file record.json

# Check for duplicates before adding
python tools/project_memory.py dedup --file record.json

# Update existing record (requires current revision; prefix IDs supported)
python tools/project_memory.py update <8-char-id> --revision 1 --data '{"summary": "Updated summary"}'

# Archive/deprecate a record (preserves Git history)
python tools/project_memory.py archive <8-char-id> --revision <current-revision>

# Track referenced project files for drift
python tools/project_memory.py sources check --apply
python tools/project_memory.py sources scan docs --apply
```

## Installed-package diagnostics

`python -m xpm.selftest` runs four small checks in disposable fixtures. `codex test` runs the same shipped checks from a linked project. These diagnose installation and core lifecycle behavior; run `python -m unittest discover -s tests -v` from the source distribution for the complete regression suite.

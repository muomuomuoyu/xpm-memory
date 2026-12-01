# Usage & CLI Reference

Global flags (`--memory`, `--project`, `--json`, `--quiet`, `--debug`) go **before** the subcommand:

```bash
python tools/project_memory.py --json active
```

Exit codes: `0` = success, `2` = input/state/execution error.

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
python tools/project_memory.py archive <8-char-id> --status deprecated

# Track referenced project files for drift
python tools/project_memory.py sources check --apply
python tools/project_memory.py sources scan --apply
```

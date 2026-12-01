# AI Platform Integration Guide

XPM is designed to work across multiple AI coding assistants while keeping one shared source of truth.

| Platform | Integration Mechanism | Current Status | Notes |
|---|---|---|---|
| **Codex CLI** | `.codex/hooks.json` (11 events) + `AGENTS.md` | **Verified (Hooks & Simulated)** / **Pending Native Trust** | `codex app-server` discovers all 11 project hooks; run `/hooks` in Codex CLI to trust |
| **Codex Desktop** | `.codex/hooks.json` | **Experimental** | Config generated; Desktop client hook review/trigger not yet verified on live app |
| **Google Antigravity** | `xpm/agy_hook.py` (`PreInvocation`, `SessionStart`, `Stop`) + `AGENTS.md` | **Verified (Adapter Unit Tests)** / **Pending Live App E2E** | Supports opt-out phrases (`do not write ... memory`); live IDE session E2E pending |
| **DeepSeek Harness (DSH)** | `AGENTS.md` + `tools/project_memory.py --agent dsh` | **Verified (CLI)** / **No Native Hooks** | No native workspace hook interface observed; invoke CLI via terminal |
| **Other / Manual CLI** | `AGENTS.md` + `xpm` / `tools/project_memory.py` | **Verified** | Full workflow via standard CLI |

## Antigravity Adapter (`xpm/agy_hook.py`)

`xpm/agy_hook.py` reads Antigravity hook JSON from `stdin` and outputs JSON to `stdout`:
- `SessionStart` / `PreInvocation`: auto-registers a task for `conversationId`, runs initial search, and injects a compact `injectSteps` reminder.
- `Stop`: nudges once (`decision: "continue"`) if the task has not been finished with `finish`.
- **Opt-out**: Prompts matching `do not write ... memory`, `no memory persistence`, or Chinese equivalents (`禁止写入记忆` etc.) skip all writes.

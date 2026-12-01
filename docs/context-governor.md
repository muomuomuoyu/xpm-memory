# XPM Context Governor & Context Ledger

XPM's Context Governor (`xpm/governor.py`) minimizes injected context overhead while protecting critical user constraints.

## Default Memory Token Budgets

| Scenario | Default Budget (est. tokens) |
|---|---:|
| New session (`startup`) | 320 (often 0 when silent) |
| Simple task (`simple`) | 180 |
| Continuous task (`continuous`) | 260 |
| Ordinary task (`ordinary`) | 650 |
| Complex task / explicit request (`complex`) | 1,350 |
| Cross-AI takeover (`handoff`) | 2,200 |
| Post-compact recovery (`compact`) | 1,700 |

## Completeness Audit: Enforcement vs. Accounting

| Capability | Status | Mechanism & Distinction |
|---|---|---|
| **Single-hook budget** | **Enforced (via Turn Cap)** | `reserve()` enforces `cap` on non-required fragments within `(session, generation, turn)` |
| **Current task turn budget** | **Enforced** | Stored per `(fixture, session, generation, turn)` in `event_once`; `used` summed from `context_ledger` |
| **Current context generation budget** | **Accounting Only** | `context_ledger` tracks `generation` and `usage_report()` aggregates it, but `reserve()` enforces `cap` per **turn**, not as a hard cross-turn generation cap |
| **Session cumulative budget** | **Accounting Only** | `usage_report()` sums session tokens from `context_ledger`; there is no hard cross-turn session cutoff |
| **Actual model request token usage** | **Post-Hoc Accounting Only** | `model_usage` table imports structured usage (`codex usage --events <jsonl>`); live pre-request model token capping is **Not Implemented** (Codex hooks lack `PostModelRequest`) |
| **Concurrent atomic budget reservation** | **Enforced** | `reserve()` runs inside `with transaction(db):`, expires stale `reserved` rows (>90s), and commits `emitted`/`failed` via `finalize()` |
| **Cross-hook & cross-turn deduplication** | **Enforced** | Checks `context_ledger` across the active `(session, generation)` for matching `(item, revision)` or `digest` |
| **User requirement version management** | **Enforced** | `user_requests` table tracks `(task, revision)`, `request_hash`, `complete`, `previous_task`, `previous_revision`, `replaces`, and `hard_constraints` |
| **Context delivery status** | **Local State Enforced / Host Delivery Unknown** | `context_ledger.state` tracks `reserved`, `emitted`, `failed`, `expired`, `suppressed`, `deduplicated`; `delivery_state` remains `'unknown'` because hosts do not confirm per-fragment delivery |
| **Critical constraint integrity protection** | **Enforced (May Exceed Normal Budget)** | Fragments marked `required=True` (e.g., hard user constraints & compact recovery) intentionally bypass `if not required and used + estimated + tokens > cap: continue` in `xpm/governor.py` |

## Why Forced Constraint Injection Can Exceed Normal Budget

In `xpm/governor.py:reserve()`, fragments are sorted so `required=True` items are evaluated first, and the budget check explicitly skips `required=True` items:

```python
if not required and used + estimated + tokens > cap:
    continue
```

This guarantees that critical user constraints (e.g., `"never change ..."`, `"must ..."`) and post-compaction recovery blocks are never silently dropped when a turn's `cap` (such as `180` or `650` estimated tokens) is smaller than the required constraint text. Long user prompts are chunked via `request show <task-id> --effective` + `--part`, and hook-protected writes pause until all parts are read.

## Three-Group Comparison Benchmark

Run `python tests/context_comparison.py` for an isolated, deterministic three-group local payload replay:
- **Group A (`no_memory`)**: Zero persistent memory.
- **Group B (`traditional_full_load`)**: Naive full-body loading on every turn.
- **Group C (`xpm_governed`)**: XPM concise retrieval + Context Governor + Context Ledger.

Token counts are estimated locally via `xpm.search.weight`; `model_measurements` is `null` unless real model usage is imported separately.

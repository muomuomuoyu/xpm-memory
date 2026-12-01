# Benchmark & Resource Consumption Report

**Scope**: Deterministic local payload replay & synthetic SQLite/Git benchmarks in isolated temporary directories. No live model API tokens were consumed (`model_measurements: null`).

## 1. Three-Group Context Comparison (`tests/context_comparison.py`)

8 synthetic records (3 relevant Gateway/Rate-Limiter + 5 unrelated service records), 3 turns + 1 compaction event, 3 critical user constraints:

| Metric | Group A (`no_memory`) | Group B (`traditional_full_load`) | Group C (`xpm_governed`) |
|---|---:|---:|---:|
| Context injections | 0 | 4 | 3 |
| Estimated context tokens (`xpm.search.weight`) | 0 | 3,236 | 407 |
| Duplicate injection rate | 0.000 | 0.750 | 0.429 |
| Critical constraint retention rate | 0.000 | 1.000 | 1.000 |
| Retrieval recall | 0.000 | 1.000 | 1.000 |
| Stop continuation requested | false | false | false |
| Local execution time (ms) | 0.00 | 6,679.07 | 7,799.85 |

- **Estimated Token Reduction (Group C vs. Group B)**: **87.42%** (Group A's zero-token baseline is never used as a denominator).

## 2. Multi-Scale Performance Benchmarks (`tests/benchmark.py`)

Measured on Windows, Python 3.13, SQLite FTS5, Git 2.52.0 using synthetic records in isolated temporary worktrees:

| Metric | 100 Records | 1,000 Records |
|---|---:|---:|
| Full index rebuild (`index_build_seconds`) | 1.26 s | 11.96 s |
| Hybrid search median / P95 | 0.88 ms / 1.05 ms | 2.03 ms / 2.43 ms |
| Context assembly median / P95 | 1.53 ms / 1.58 ms | 2.90 ms / 3.66 ms |
| Deduplication check median / P95 | 2.56 ms / 2.87 ms | 6.58 ms / 8.06 ms |
| Checkpoint median / P95 | 2.16 ms / 8.70 ms | 2.29 ms / 2.53 ms |
| Incremental add + Git commit | 765.10 ms | 943.99 ms |
| `PreToolUse` hook (incl. Python startup) median / P95 | 99.95 ms / 107.53 ms | 100.45 ms / 104.69 ms |
| `SessionStart` hook (incl. Python startup) median / P95 | 100.45 ms / 102.63 ms | 97.08 ms / 108.60 ms |
| Search peak Python allocation (`tracemalloc`) | 68.5 KiB | 68.5 KiB |
| First search result matches target | true | true |

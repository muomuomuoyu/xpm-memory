# Benchmark and resource consumption report

## v0.2.0 baseline

Reproduced from tag `v0.2.0` (commit `7c6e1bc05ae433aed411aa7d54d407a5c1898bc8`) in temporary synthetic projects on Windows, with CPython 3.13.3, Git 2.52.0.windows.1 and SQLite 3.49.1 with FTS5. Install the package from the source checkout before running the scripts.

```bash
python -m pip install .
python tests/context_comparison.py
python tests/benchmark.py --size 100
python tests/benchmark.py --size 1000
```

### Context replay

The deterministic local payload replay uses eight synthetic records, three turns, one compaction event and three critical constraints.

| Metric | No persistent memory | Full-memory loading | XPM-governed retrieval |
| --- | ---: | ---: | ---: |
| Injections | 0 | 4 | 3 |
| Estimated context tokens | 0 | 3,236 | 453 |
| Critical constraint retention | 0.000 | 1.000 | 1.000 |
| Retrieval recall | 0.000 | 1.000 | 1.000 |

The reduction is **86.0%** against full-memory loading. The replay uses the `xpm.search.weight` heuristic and reports `model_measurements: null`. See the [v0.2.0 CI run](https://github.com/muomuomuoyu/xpm-memory/actions/runs/46873357250) for additional replays. The token comparison measures injected text volume. Local execution time and actual model costs are separate measurements.

### Synthetic retrieval and coordination

| Metric | 100 records | 1,000 records |
| --- | ---: | ---: |
| Full index rebuild | 1.40 s | 12.47 s |
| Hybrid search median / P95 | 6.08 / 6.86 ms | 7.87 / 8.29 ms |
| Context assembly median / P95 | 7.10 / 7.82 ms | 8.79 / 9.09 ms |
| Deduplication check median / P95 | 4.15 / 4.47 ms | 5.55 / 5.74 ms |
| Checkpoint median / P95 | 2.27 / 2.42 ms | 2.36 / 2.86 ms |
| Incremental add and Git commit | 928.99 ms | 1,084.40 ms |
| Simulated `PreToolUse` hook, including Python startup, median / P95 | 115.23 / 138.67 ms | 131.24 / 153.58 ms |
| Simulated `SessionStart` hook, including Python startup, median / P95 | 113.49 / 138.38 ms | 109.61 / 119.35 ms |
| Search peak Python allocation (`tracemalloc`) | 85.2 KiB | 84.9 KiB |

The top search result matched the expected record at both sizes. Search and context percentiles summarize 35 local samples per size. The allocation metric covers traced Python allocations during one query. Timings depend on the machine and filesystem. The fixture exercises isolated text retrieval and local operations. Dependency-heavy corpora, distributed coordination and production stress loads require separate evaluation.

## Historical measurements

The [v0.1.0 Windows report](https://github.com/muomuomuoyu/xpm-memory/blob/v0.1.0/docs/reports/BENCHMARK_REPORT.md) records the historical 3,236 versus 407 estimated-token replay and the original 100- and 1,000-record timings. The [v0.2.0a1 Linux takeover report](../INTEGRITY_TAKEOVER.md) records that candidate's historical measurements, including 5.74 ms median and 6.13 ms P95 search latency at 1,000 records. Each report describes its own machine, revision and workload.

# Verification & Test Report

**Environment**: Windows, Python 3.13.3, Git 2.52.0.windows.1, SQLite (FTS5 enabled).

## 1. Unit Test Suite

Command:
```bash
python -m unittest discover -s tests -v
```
- **Result**: **31 / 31 tests PASSED**.
- Coverage:
  - `test_governor.py` (9 tests): Context budget rollback, cross-hook deduplication, compact recovery, branch exclusion, revision delta, usage import without inventing metrics.
  - `test_recovery.py` (14 tests): FTS5 & fallback search, concurrent revision conflict, receipt forgery detection, incomplete Git commit recovery, staged deletion protection, nested workspace isolation, sensitive record rejection.
  - `test_xpm.py` (4 tests): Revision conflict & rebuild, cross-platform resource claim case semantics, handoff/takeover & Git receipt, 4-process concurrent writes, simulated 11-event Codex hook lifecycle.
  - `test_xpm_fixes.py` (4 tests): Prefix batch read/update, category filter & `finish` flags, configurable `PROFILES.json` domain isolation, lightweight source registry, Antigravity hook adapter & opt-out.

## 2. Wheel Build, Non-Editable Install & Uninstall

- Built wheel `xpm_memory-0.1.0-py3-none-any.whl` (69,294 bytes) via `python -m pip wheel --no-deps .`.
- Installed non-editably into a clean `venv`, verified `xpm --help`, and cleanly uninstalled via `pip uninstall -y xpm-memory`.

## 3. Fictional Demo Seeding & CLI Lifecycle

- `examples/seed_demo.py`: Seeded fictional **Starlight Gateway** project (3 records + 2 referenced docs) into an isolated temp directory; `top_hit` returned `"Starlight Gateway Token Bucket Rate Limiter"`.

## 4. Benchmarks

See [BENCHMARK_REPORT.md](BENCHMARK_REPORT.md) for the three-group `context_comparison.py` replay and 100 / 1,000-record `benchmark.py` results.

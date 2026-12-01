# Changelog

All notable changes to this project will be documented in this file.

## [0.2.0-alpha] - 2026-12-01 (dev: feat/memory-integrity-verification)

### Unpublished integration revision
- Compared the interrupted development tree with the tested takeover tree; retained the takeover runtime implementation rather than reintroducing incomplete alternative trust paths.
- Pinned the migration fixture to the published v0.1.0 commit using all 14 relevant Git blob IDs.
- Correct the fictional demo to seed unverified samples without operator enrollment or fabricated verification, and add an independent regression test.
- Enable CI on the independent integration review branch.

### Unpublished takeover audit revision
- Preserve dependency baselines across revisions and fail closed on invalid evidence or interrupted invalidation.
- Require enrolled local operator authorization for policy approval and human confirmation. Bind proof to exact claims, tasks, observed inputs and current policy.
- Guard stale-to-trusted transitions, make migration repeatable without refreshing proof, and handle Antigravity invalidation across simulated conversation turns.
- Fix journal recovery when its first sorted path is unchanged. Add a pinned historical migration fixture and 11 independent regression tests. See current audit report; not a new public release.

### Added
- **Knowledge Identity (`knowledge_key`, `identity_state`)**: Stable logical topic identity with cross-category/title-change conflict protection and `supersedes` consistency in both `add()` and `update()`.
- **Knowledge Lifecycle (`validity`)**: Explicit validity states (`valid`, `unverified`, `source_changed`, `source_missing`, `review_required`, `conflicted`, `superseded`, `deprecated`, `historical`) separated from `status`, `verification`, and `provenance`.
- **Incremental Dependency Tracker (`memory_dependencies`)**: Per-memory/per-revision source fingerprints supporting modify, delete, rename, branch switch, and Git revert detection without full-repo scans, while preserving genuine permanent specifications; user-confirmed technical facts remain subject to validity checks.
- **Stale Memory Guard & Context Invalidation**: Consistent filtering across FTS5, fallback search, `context`, `read`, `retrieve`, Codex hooks, and Antigravity hooks, plus targeted, deduplicated `XPM INVALIDATED` notices via `context_ledger`.
- **Verification Gate & Evidence Ledger (`xpm/verify.py`)**: `verification_evidence` table, `.memory/VERIFICATION.json` policy binding, `CommandValidator`, `PythonUnittestValidator`, `SimulatedValidator` stubs, before/after state fingerprinting, `xpm verify` and `xpm promote` CLI commands.
- **Backward-Compatible Migration (`xpm/migrate.py`)**: `xpm migrate` with automatic backup, interrupt recovery, and rollback.

## [0.1.0] - 2026-12-01

### Added
- Standalone open-source release of XPM (Cross-AI Project Memory & Context Governor).
- Zero-dependency Python 3.10+ package (`pyproject.toml`) with `xpm` and `xpm-agy-hook` entry points.
- Configurable project initialization (`--name`, `--profile software|gamedev`, `--categories-file`).
- Generic `.memory/PROFILES.json` support for configurable module-isolated retrieval.
- Fictional **Starlight Gateway** demo project and seeding script (`examples/demo-project`, `examples/seed_demo.py`).
- Bilingual documentation (`README.md`, `README.zh-CN.md`) and full technical guides under `docs/`.
- GitHub Actions CI workflow (`.github/workflows/ci.yml`) for Linux and Windows across Python 3.10–3.13.

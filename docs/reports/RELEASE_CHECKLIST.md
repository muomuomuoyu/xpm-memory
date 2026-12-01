# GitHub Release Readiness Checklist & Unresolved Blockers

## Readiness Checklist

- [x] Standalone open-source release directory and clean source archive prepared
- [x] Zero third-party Python runtime dependencies (`pyproject.toml`); system requirements documented (`Python >= 3.10`, `Git >= 2.42.0`, `SQLite`)
- [x] Apache-2.0 `LICENSE` & `NOTICE` added and audited
- [x] Bilingual `README.md` and `README.zh-CN.md` completed
- [x] Full documentation (`architecture.md`, `FEATURE_MATRIX.md`, `installation.md`, `usage.md`, `platforms.md`, `troubleshooting.md`, `codex.md`, `context-governor.md`)
- [x] `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `.gitignore`, `.gitattributes`
- [x] GitHub Actions CI workflow (`.github/workflows/ci.yml`)
- [x] Fictional **Starlight Gateway** demo (`examples/demo-project`, `examples/seed_demo.py`) verified
- [x] Full-tree & archive security/privacy scan passed (0 private identifiers, 0 secrets, 0 local paths, 0 cache/build artifacts)
- [x] Cross-platform unit tests, wheel/sdist build, non-editable install/uninstall, and multi-scale benchmarks verified
- [ ] **Manual**: Initialize fresh Git history and push to GitHub after human review

## Unresolved Items & Release Blockers

1. **Codex CLI Live Native Trust (`ENFORCED` mode)**:
   - `codex app-server` discovers all 11 project hooks and simulated hook tests pass; live `ENFORCED` execution in an interactive Codex CLI session requires user `/hooks` trust approval and has not been completed end-to-end.
2. **Google Antigravity Live IDE E2E**:
   - `xpm/agy_hook.py` passes unit tests (`test_antigravity_hook_adapter_and_opt_out`), but live Antigravity IDE session hook triggering remains unverified end-to-end.
3. **Codex Desktop Client**:
   - Experimental only; Desktop client hook review UI and live triggers have not been verified.
4. **Cross-Turn Generation/Session Hard Cap & Live Pre-Request Model Token Cap**:
   - `context_ledger` and `model_usage` provide accounting and post-hoc import; hard cross-turn session caps and live pre-request model token caps are not implemented.
5. **P1 / P2 Roadmap Features**:
   - Asset snapshots, Blender/Unity unsaved-state detection, and automated parameter tuning are not implemented and are marked as such in `docs/FEATURE_MATRIX.md`.

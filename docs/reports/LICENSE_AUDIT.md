# Third-Party Dependency & License Audit

## Summary

**XPM (`xpm-memory`) has ZERO third-party Python runtime dependencies.**
All core modules (`xpm/*.py`) and test suites (`tests/*.py`) use only the Python 3.10+ standard library.

## Runtime & Tooling Dependencies

| Component | Type | License | Apache-2.0 Compatibility | Notes |
|---|---|---|---|---|
| **Python Standard Library** (`sqlite3`, `json`, `pathlib`, `subprocess`, `argparse`, `hashlib`, `re`, `threading`, `multiprocessing`, etc.) | Runtime | PSF License 2.0 | **Compatible** | Shipped with Python; no copyleft obligations |
| **SQLite** (bundled with Python, optional FTS5) | Embedded DB | Public Domain | **Compatible** | Used via Python `sqlite3` module; automatic fallback if FTS5 is absent |
| **Git CLI** | External System Tool | GPL-2.0 | **Compatible (External CLI)** | Invoked via `subprocess` as an independent OS process; XPM does not link `libgit2` or GPL libraries |
| **setuptools** | Build-time only (`pyproject.toml`) | MIT License | **Compatible** | Only needed if packaging/installing via `pip`; not imported at runtime |
| **Codex CLI / Antigravity / DSH** | Optional Host AI Tools | Proprietary / Vendor-specific | **N/A (Optional Host)** | XPM interacts only via JSON over `stdin`/`stdout` or CLI; no vendor SDKs bundled |

## Conclusion

No third-party PyPI packages are bundled or required at runtime. Licensing the XPM codebase under **Apache License 2.0** (`LICENSE` + `NOTICE`) has **no license conflicts**.

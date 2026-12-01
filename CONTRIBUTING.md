# Contributing to XPM

Thank you for your interest in contributing to XPM!

## Core Design Principles

1. **Zero Third-Party Python Dependencies**: Core `xpm/` modules must rely only on the Python 3.10+ standard library, Git CLI, and SQLite.
2. **Ultra-Low Token Overhead**: Retrieval and hook injections must respect Context Governor budgets and Context Ledger deduplication.
3. **Truthful Verification**: Do not claim platform support or features as verified without reproducible tests or documented evidence.
4. **No Real User/Project Secrets**: Never commit real project memories, local absolute paths, API keys, or SQLite runtime databases.

## Running Tests Locally

```bash
python -m unittest discover -s tests -v
python tests/context_comparison.py
```

## Pull Request Checklist

- All existing unit tests pass (`python -m unittest discover -s tests -v`).
- New behavior includes isolated unit tests using `tempfile.TemporaryDirectory()`.
- Documentation (`README.md`, `README.zh-CN.md`, `docs/`) is updated if CLI flags or schemas change.

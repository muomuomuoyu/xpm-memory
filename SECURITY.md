# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| 0.1.x | Yes |

## Built-in Safeguards

- XPM rejects records containing common secret patterns (API keys, private keys, tokens, passwords) before writing to Markdown or Git (`xpm/storage.py:reject_sensitive`).
- Symlink traversal and out-of-worktree writes are blocked (`_managed`, `load_path`).
- Runtime SQLite databases (`state.sqlite3`, `index.sqlite3`) and `pending.json` are excluded from `.gitignore` and stored outside the memory worktree.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.
Instead, report security issues privately to the repository maintainers via GitHub Security Advisories (Private Vulnerability Reporting) or direct maintainer contact, including:
- Affected version and OS/Python environment
- Steps to reproduce or minimal proof of concept
- Potential impact

# Installation & Uninstallation Guide

## Requirements

- **Third-party Python runtime dependencies**: **None** (pure Python standard library).
- **System environment dependencies**:
  - **Python**: `>= 3.10` (tested on Python 3.13)
  - **Git**: `>= 2.42.0` (required for `git worktree add --orphan` in `xpm init`; verified on Git 2.47.3 and 2.52.0)
  - **SQLite**: Bundled with Python (FTS5 recommended; automatic token-matching fallback if FTS5 is absent)
  - **Build tool** (only for building/installing from source via `pip`): `setuptools >= 77.0.3`

## Install

### Option A: Standard or Editable `pip` Install

```bash
git clone <your-repo-url> xpm
cd xpm
pip install .
# Or editable mode for development:
# pip install -e .
```

This installs the `xpm` and `xpm-agy-hook` console scripts.

### Option B: Build Wheel & Source Distribution

```bash
python -m pip wheel --no-deps . -w dist/
# Or with python -m build:
python -m build
pip install dist/xpm_memory-0.3.0-py3-none-any.whl
```

### Option C: Zero-Install Module Execution

```bash
python -m xpm.cli --help
```

## Upgrade an Existing Store

Pause writers and back up the memory worktree, its Git common repository and the runtime directory together. Rehearse the upgrade on an isolated copy with its worktree and runtime paths redirected to the copy. Preserve any unrelated uncommitted changes before migrating. Use the new package’s `xpm` command when an older linked launcher still loads bundled source.

For schema v1, run `xpm --memory <worktree> migrate --project-root <project>` using the intended source project, then run `xpm --memory <worktree> validate`. The migration preserves historic session records and receipts. Technical claims without current verification evidence may require review. Keep the complete backup for a return to the previous software version, including its original SQLite schema. Stores already on schema v2 can use the upgraded package directly.

## Initialize & Link a Project

Keep the memory worktree and runtime directory **outside** your project's main working tree:

```bash
xpm init /path/to/MyProject_Memory --runtime /path/to/MyProject_Runtime --name "MyProject" --profile software --link-project /path/to/MyProject
```

If you already have an existing Git repository for your project and want to attach the `project-memory` orphan branch as a worktree:

```bash
xpm init /path/to/MyProject_Memory --source-repo /path/to/MyProject --runtime /path/to/MyProject_Runtime --link-project /path/to/MyProject
```

`link` creates:
- `<project>/.codex/xpm.json` pointing to the memory worktree
- `<project>/tools/project_memory.py` project launcher
- `<project>/AGENTS.md` XPM protocol section (wrapped in `<!-- XPM-PROTOCOL-BEGIN -->` ... `<!-- XPM-PROTOCOL-END -->`)

## Optional: Install Codex Project Hooks

```bash
cd /path/to/MyProject
python tools/project_memory.py codex install
python tools/project_memory.py codex doctor
```

Then open `codex` in the project directory and run `/hooks` to review and trust the project hooks.

## Uninstall

### 1. Remove Project Hooks Only

```bash
cd /path/to/MyProject
python tools/project_memory.py codex uninstall
```

### 2. Remove Project Link & Protocol

1. Run `codex uninstall` (if Codex hooks were installed).
2. Remove the `<!-- XPM-PROTOCOL-BEGIN -->` ... `<!-- XPM-PROTOCOL-END -->` block from `AGENTS.md`.
3. Delete `.codex/xpm.json` and `tools/project_memory.py`.

### 3. Uninstall Python Package

```bash
pip uninstall -y xpm-memory
```

> **Note**: Uninstalling does **not** delete your memory worktree or runtime database unless you remove those directories manually.

# XPM 0.2.0a1 — Integration review (unpublished)

## Reconciliation

Compared the common development baseline, the interrupted Antigravity source snapshot and the tested takeover candidate. The interrupted snapshot changed nine files. The takeover implementation is retained in all 15 `xpm/*.py` runtime modules, byte for byte; the interrupted implementation has no identified independent feature required to close the eight previously reported invariant failures. In particular, its `approved=true` shortcut would weaken independent policy authorization. The decision is selective retention, not a mechanical three-way merge. The interrupted local branch and existing releases are not changed.

Changes made to the integrated tree after reconciliation:

- Updated the historical migration fixture: all 12 Python modules plus LICENSE and NOTICE match the Git blob IDs in published tag `v0.1.0`, commit `8402ccc74401adda7f7b146ad8469229a821616c`. See `tests/fixtures/README.md`. The test still checks fixture SHA-256, receipt preservation, interruption/resume, post-commit rollback and repeat migration. It requires no network or mutable `main` branch.
- Fixed a separate CI demo regression discovered during review. All three fictional examples are now explicitly unverified; the demo neither enrolls an operator nor creates approval or verification evidence. Added `test_demo.py` to assert this behavior.
- Added the independent integration branch to the push CI trigger, retaining the existing three OS / four Python matrix. Updated documentation; removed transient audit artifacts from the clean source archive.

## Verification

| Check | Result | Scope |
|---|---|---|
| Takeover candidate unit tests | 51/51, 17.372 s | Earlier Linux run, Python 3.13.5, Git 2.47.3 |
| Takeover candidate unit tests | 51/51, 126.306 s | Operator-supplied Windows log, Python 3.13.3, Git 2.52.0.windows.1 |
| Published-tag fixture verification | 14/14 matching Git blob IDs | Public commit tree; source fixture subset, not the entire v0.1.0 repository |
| Integrated candidate final unit tests | 52/52, 20.186 s | Linux, Python 3.13.5, Git 2.47.3; includes new demo regression |
| CI demo command | Passed | Temporary fictional project; no operator approval |
| Wheel build | Passed | Local build, Python standard-library runtime |
| Context comparison | 3,236 vs 453 estimated tokens; 86.0% reduction, 1.0 constraint retention and retrieval recall | Deterministic local replay; model measurements null |

The full remote CI matrix has not yet run on the integrated candidate. The Windows result is for the preceding package, not the updated fixture/demo test. Native Codex and Antigravity integration, Unity/Blender live validators and real-project migration remain unverified. Local operator authorization is trust-on-first-use, not a security boundary against a malicious same-privilege process. No guarantee of arbitrary natural-language claim correctness or exhaustive invariant coverage is made. Dependency-heavy 10,000-record evaluation and Hook cold-start performance remain open.

## Next gate

Keep the development worktree with interrupted changes intact. Create a separate Git worktree on the published tag with the branch `feat/memory-integrity-verification-integrated`, overlay the reviewed source archive, verify the diff and Git author/committer identity, and run tests on Windows. Push the review branch only after review; then inspect the three-platform CI and use a pull request before merging. Do not migrate a production memory store until an isolated copy has been backed up and rehearsed. Package version remains `0.2.0a1`; this is not a new public release.

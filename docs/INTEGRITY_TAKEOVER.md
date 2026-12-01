# XPM 0.2.0a1 — Unpublished takeover audit candidate

## Scope and reproducibility

This candidate starts from the supplied 55-file `xpm-v0.2.0-audit.zip`, not the later partially edited local Antigravity worktree. No remote repository, actual project database, or live AI client was modified. Do not overwrite that worktree: compare the independent source tree first. Package version remains 0.2.0a1, and no new release is asserted.

Linux / Python 3.13.5 / Git 2.47.3: `python -m unittest discover -s tests -v` ran 51 tests in 17.372 seconds, all passed. There are 11 additional independent methods relative to the 40-test source baseline. Some existing tests were adapted to exercise explicit operator authorization and actual claim assertions instead of self-reported approval or a generic successful command. Assertions for the underlying lifecycle and safety behavior remain. The original takeover fixture came from a pre-publication v0.1.0 candidate. In the integrated candidate it has been replaced by a fixture whose 14 files match the published v0.1.0 Git blob IDs. See `tests/fixtures/README.md` and the [integration review](reports/INTEGRATION_REVIEW.md). The tests do not need a local `main` branch or network fetch.

## What changed

| Invariant | Implemented and exercised behavior |
|---|---|
| INV-01 | Metadata changes preserve the prior dependency snapshot. Changes to claim material withdraw prior trust. |
| INV-02 | Retrieval checks current policy and bound evidence; invalid evidence invalidates dependent claims. |
| INV-03 | No trust from `author_agent=manual` or `visual_confirmed` alone; operator authorization and object-bound confirmations. |
| INV-04 | Task evidence must bind to the task and cover required/observed inputs; technical claims require explicit matching claim proof. |
| INV-05 | Stale or archived records cannot become trusted through flag changes; valid revalidation requires current claim-specific evidence. |
| INV-06 | Fail-closed handling of changed/missing dependencies and journal recovery; test covers interruption after Git publication before SQLite synchronization. |
| INV-07 | Completed migration is a no-op on repeat; historical session bytes retained; old technical claims without modern proof require review. |
| INV-08 | Existing Antigravity conversation adapter processes targeted deduplicated invalidations (simulated calls only). |

## Local operator workflow

This change intentionally requires human approval of verification strategies and user/visual acceptance. Normal searches, unverified progress reports and ordinary task archiving remain available without operator authorization. From a trusted interactive terminal linked to an isolated test project:

```sh
python -m xpm.cli operator init
python -m xpm.cli verify claim-hash MEMORY_ID
```

Enroll once, using a local passphrase of at least 12 characters. Do not give the passphrase to an AI agent, store it in a repository or pass it as a command argument. The runtime stores a salted PBKDF2 verifier, not the plaintext. Enrollment is trust-on-first-use, not authenticated identification of a particular human. The operator must be the first to enroll. Review the exact draft claim, input files, test assertions, and policy before approving. For example, a policy in the memory worktree's `.memory/VERIFICATION.json` can use `file_assertions` with real SHA-256 values and the actual claim hash from the CLI:

```json
{
  "schema_version": 1,
  "policies": {
    "mode_claim": {
      "version": "1",
      "validator": "file_assertions",
      "scope": "project",
      "watched_paths": ["src/mode.py"],
      "assertions": [{"path": "src/mode.py", "sha256": "REPLACE_WITH_REVIEWED_FILE_SHA256"}],
      "claim_hashes": ["REPLACE_WITH_REVIEWED_CLAIM_HASH"]
    }
  }
}
```

The placeholders are not valid proof. A hash assertion proves exact reviewed bytes, not arbitrary business or architectural correctness. The operator must establish that the reviewed content actually supports the claim. Use a scoped, approved Python unittest policy to test executable assertions when suitable. Generic command success is not sufficient for technical claim promotion. Approve an exact policy, run it, and use the returned evidence ID:

```sh
python -m xpm.cli verify approve mode_claim
python -m xpm.cli verify run mode_claim
python -m xpm.cli promote MEMORY_ID --revision REVISION --evidence EVIDENCE_ID
```

For technical task acceptance, run the relevant approved verification policy with `--task TASK_ID`. For visual review, inspect the actual artifact first, then use an interactive operator confirmation, for example:

```sh
python -m xpm.cli confirm task_visual TASK_ID --kind visual_accepted --path path/to/reviewed/artifact
```

No claim of a hardware-backed or OS-level trust boundary is made. Local same-privilege processes with filesystem/SQLite access, an agent able to initiate enrollment before the operator, or a malicious test runner can undermine these checks. A successful test suite does not prove arbitrary code semantics. User confirmation and technical validation remain separate. Existing legacy permanent assertions are retained with legacy provenance, not treated as fresh technical proof.

## Migration and remaining gates

Close/pause all clients before migration; make an external backup of the memory worktree, Git common repository and runtime first. Rehearse on an isolated copy using `python -m xpm.cli migrate`; do not test migration on the production memory store. Migration is intended to refuse unrelated dirty paths, retain immutable session records, downgrade legacy technical claims without modern evidence, and preserve the original baseline on repeated runs. Linux automated fixtures cover normal migration and selected interruption/rollback cases, not every filesystem or crash scenario.

- The preceding takeover package passed 51 tests on the operator's Windows machine; the integrated package with the corrected fixture still needs fresh Windows/macOS CI. Native Codex/Antigravity/DSH clients have not been independently run for this candidate. Unity/Blender verification remains simulated or not implemented. Unsaved editor state requires future integration.
- `tests/context_comparison.py`: 3,236 vs 453 estimated tokens, 86.0% reduction, 1.0 retention and recall. Synthetic local replay, not live API billing.
- `tests/benchmark.py --size 1000`: search median 5.74 ms (P95 6.13 ms), context median 6.64 ms, peak Python search allocation 80.2 KiB. Hook with Python startup median: PreToolUse 684.99 ms and SessionStart 665.93 ms. These are isolated synthetic measurements; investigate the cold-start overhead on the intended machines before making performance claims.
- Full 10,000-record dependency-heavy and real game-project migration tests remain unverified. No claim of exhaustive invariant proof is made.

The original takeover review archive contains raw takeover logs. The integrated source archive excludes transient audit artifacts. See [integration review](reports/INTEGRATION_REVIEW.md) for current test scope. Earlier reports under `docs/reports/` are historical. Release remains gated on fresh cross-platform CI, security review, and isolated migration rehearsal.

# Level 2 real-script canary

`canary-real-scripts.yml` exercises the real snapshot and restore helpers against
synthetic state and real Docker bind mounts. It is independent of the older
`canary-10-minute-persistence.yml` baseline.

## Files added

- `.github/workflows/canary-real-scripts.yml`
- `.github/runner-persistence.canary-real-scripts.json`
- `tests/canary/canary_common.py`
- `tests/canary/run_real_scripts.py`
- `tests/canary/writer.py`
- `tests/canary/preflight.py`
- `tests/canary/test_canary.py`
- `tests/canary/test_artifact_isolation.js`
- `tests/canary/test_required_tools.py`
- `tests/canary/README.md`

No existing production file is modified. The follow-up commit changes only the
existing test `tests/snapshot/test_runner_handoff.js` plus canary tests/docs.

## Isolation contract

- Runs only in `imanpr33trai/pizzabi-rdp`, on `canary/*` branches.
- The first step runs before checkout and rejects the production fork, other
  repositories, non-canary refs, cross-repository restore configuration,
  `SOURCE_REPO_TOKEN`, production Drive scope, and non-canary artifact settings.
- No Tailscale, SSH server, Drive, production artifact, production secret, or
  handoff dispatch is used. `remaining_handoffs` is fixed at zero for Level 2.
- `runner-persistence.canary-real-scripts.json` exists only on this canary branch.
  Its source repository is the primary repository, its runner ID starts with
  `pizzabi-canary-`, and Drive is disabled.
- Only the JSON scenario report is uploaded. Its name starts with
  `pizzabi-canary-real-scripts-` and retention is one day. Snapshot archives stay
  in the temporary runner directory.
- `test_artifact_isolation.js` proves the production selector ignores canary
  workflow paths and names. Python tests prove the inverse canary policy rejects
  production workflow paths and names.
- Failure injection exists only in `tests/canary/` and is reached only by the
  selected scenario. It is never a workflow default or production-script change.
- Production files are compared with Singh commit `0412237`; no change is allowed
  in `arch-remote.yml`, production config, production scripts, manifest format,
  or exclusion semantics.

## Local verification

Required tools are Docker, Python 3 with SQLite, `rsync`, `sqlite3`, `tar`,
`gzip`, Git, and Bun. Missing tools are errors, never skips.

```bash
python3 -m unittest discover -s tests/canary -v
bun tests/canary/test_artifact_isolation.js
python3 tests/canary/run_real_scripts.py --scenario restore-in-place
python3 tests/canary/run_real_scripts.py --scenario quiesce-and-snapshot
python3 tests/canary/run_real_scripts.py --scenario opencode-integrity
python3 tests/canary/run_real_scripts.py --scenario carry-forward
python3 tests/canary/run_real_scripts.py --scenario hermes-exclusion
python3 tests/canary/run_real_scripts.py --scenario flags-off-regression
```

Each command prints a PASS/FAIL table and exits nonzero if any row is red. A red
result against broken production code is intentional; checks must not be removed
or weakened to obtain green.

## Scenario expectations

| Scenario | Expected PASS checks |
|---|---|
| `restore-in-place` | Restore occurs after container startup; workspace and WAL are visible; mount inode is unchanged; real bidirectional mount tokens pass; injected mid-promotion failure restores old contents and keeps rollback storage outside mounts. |
| `quiesce-and-snapshot` | Writers and protected stand-ins start; real quiesce stops writers; `sshd` and `tailscaled` stay alive; rsync/tar/audit/manifest preserve required state and exclusions; detached mount tokens prevent publication. |
| `opencode-integrity` | Staged WAL passes integrity and restores into a container; an unrecoverably corrupted database produces no archive or manifest. |
| `carry-forward` | Injected workspace and OpenCode failures carry verified previous archives; manifests mark success and carry metadata; following restores return old contents; coverage rejects silent workspace loss. |
| `hermes-exclusion` | Default archives retain checkout; old archives restore with prepared checkout preserved when enabled; enabled staging excludes only the Hermes-root checkout; disabled restore retains old checkout. |
| `flags-off-regression` | Production files equal the Singh base; PR #3 default-off tests pass; unset and explicit-false restores have byte-for-byte file and symlink parity. |

The optional `soak_seconds` (0-600) runs after all checks. Default zero adds no
artificial delay and does not measure a handoff gap; that belongs to Level 3.

## Owner-only dispatch

No push or dispatch occurs without explicit owner approval. The owner first
publishes the reviewed canary branch from the primary checkout:

```bash
git push --set-upstream origin canary/real-scripts
```

GitHub requires a dispatched workflow definition to exist on the default branch.
Do **not** merge the canary to Singh merely to satisfy this. With explicit owner
approval, temporarily set only the primary repository's default branch:

```bash
gh api --method PATCH repos/imanpr33trai/pizzabi-rdp -f default_branch=canary/real-scripts
```

Then dispatch any scenario against that exact branch in the primary repository:

```bash
gh workflow run canary-real-scripts.yml --repo imanpr33trai/pizzabi-rdp --ref canary/real-scripts -f scenario=restore-in-place -f soak_seconds=0
gh workflow run canary-real-scripts.yml --repo imanpr33trai/pizzabi-rdp --ref canary/real-scripts -f scenario=quiesce-and-snapshot -f soak_seconds=0
gh workflow run canary-real-scripts.yml --repo imanpr33trai/pizzabi-rdp --ref canary/real-scripts -f scenario=opencode-integrity -f soak_seconds=0
gh workflow run canary-real-scripts.yml --repo imanpr33trai/pizzabi-rdp --ref canary/real-scripts -f scenario=carry-forward -f soak_seconds=0
gh workflow run canary-real-scripts.yml --repo imanpr33trai/pizzabi-rdp --ref canary/real-scripts -f scenario=hermes-exclusion -f soak_seconds=0
gh workflow run canary-real-scripts.yml --repo imanpr33trai/pizzabi-rdp --ref canary/real-scripts -f scenario=flags-off-regression -f soak_seconds=0
```

Watch each run in the primary repository **before dispatching the next one**.
GitHub concurrency retains only one pending run and cancels intermediate queued
runs when several are dispatched rapidly:

```bash
gh run list --repo imanpr33trai/pizzabi-rdp --workflow canary-real-scripts.yml --limit 10
gh run watch --repo imanpr33trai/pizzabi-rdp RUN_ID --exit-status
```

After the authorized dispatch sequence, restore Singh immediately:

```bash
gh api --method PATCH repos/imanpr33trai/pizzabi-rdp -f default_branch=Singh
```

Do not use `im4npr33trai/pizzabi-rdp`, do not add a push trigger, and do not merge
this branch to Singh without owner approval.

## Verification status

The six drivers have run locally against real Docker containers and synthetic
state, and all six have now passed in GitHub Actions on commit `1160f22`. The
primary repository's default branch was restored to `Singh` after the authorized
dispatches. Level 3 has not been started.

### Local real-container results

| Scenario | Local result | Checks | Elapsed |
|---|---|---:|---:|
| `restore-in-place` | PASS | 5 | 6.1s |
| `quiesce-and-snapshot` | PASS | 5 | 10.6s |
| `opencode-integrity` | PASS | 3 | 5.7s |
| `carry-forward` | PASS | 9 | 13.1s |
| `hermes-exclusion` | PASS | 4 | 4.0s |
| `flags-off-regression` | PASS | 3 | 3.6s |

All 29 scenario checks passed locally. These durations do not include CI
queue/setup time and are not handoff metrics.

### GitHub Actions results

Every scenario passed on `1160f22` with the full canary and existing regression
steps:

| Scenario | Actions run | Result |
|---|---|---|
| `restore-in-place` | [48078080344](https://github.com/imanpr33trai/pizzabi-rdp/actions/runs/48078080344) | PASS |
| `quiesce-and-snapshot` | [48074421186](https://github.com/imanpr33trai/pizzabi-rdp/actions/runs/48074421186) | PASS |
| `opencode-integrity` | [48074886487](https://github.com/imanpr33trai/pizzabi-rdp/actions/runs/48074886487) | PASS |
| `carry-forward` | [48076877676](https://github.com/imanpr33trai/pizzabi-rdp/actions/runs/48076877676) | PASS |
| `hermes-exclusion` | [48074899100](https://github.com/imanpr33trai/pizzabi-rdp/actions/runs/48074899100) | PASS |
| `flags-off-regression` | [48078828407](https://github.com/imanpr33trai/pizzabi-rdp/actions/runs/48078828407) | PASS |

Earlier failures were limited to the intentional token preflight, a quiesce
fixture readiness/ownership issue, and queued-run cancellations. Those were
superseded by the final runs above; no assertion was weakened.

### Deterministic handoff fixture and required tools

A test-only follow-up injects `2026-12-07T17:00:00Z` as the fixed clock for every
concurrency-guard fixture call in `test_runner_handoff.js`. No assertion was
changed; the full handoff JavaScript suite passes under Bun.

`test_required_tools.py` invokes the public canary entrypoint with an isolated
PATH and removes `rsync`, `sqlite3`, or Docker in turn. Each case must exit 1,
print `required tools / Docker` with **FAIL**, emit no **SKIP**, and write a failed
JSON report with `runtime_verified=false`. Thus a missing required tool fails
before the scenario rather than being skipped.

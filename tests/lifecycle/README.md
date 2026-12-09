# Level 3 full-lifecycle canary

`arch-remote-canary.yml` compresses the production lifecycle into a synthetic,
dispatch-only workflow. It is based on Singh commit `0412237` and does not include
the Level 2 canary branch in its ancestry.

## Files added or changed on this canary

- `.github/workflows/arch-remote-canary.yml`
- `.github/runner-persistence.arch-remote-canary.json`
- `tests/lifecycle/preflight.py`
- `tests/lifecycle/lifecycle_common.py`
- `tests/lifecycle/lifecycle_driver.py`
- `tests/lifecycle/gate.js`
- `tests/lifecycle/dispatch.js`
- `tests/lifecycle/writer.py`
- `tests/lifecycle/record_metrics.py`
- `tests/lifecycle/production_parity.py`
- `tests/lifecycle/test_lifecycle.py`
- `tests/lifecycle/test_gate.js`
- `tests/lifecycle/README.md`
- `tests/snapshot/test_runner_handoff.js` (deterministic clock plus helper tests)

The only production-helper change intended for Singh through PR is the optional
`RUNNER_WORKFLOW_PATH` setting. Its default remains `.github/workflows/arch-remote.yml`.
A canary-only `extraInputs` option exists in `dispatch-next-runner.js` so the capped
chain can forward scenario, decremented handoff count, and timing; it is not part
of the helper-only PR.

## Isolation contract

- Runs only in `imanpr33trai/pizzabi-rdp` on `canary/*` branches.
- The first step validates the committed canary config from the dispatch SHA before
  checkout and rejects the production fork, other repositories, non-canary refs,
  cross-repository restore, `SOURCE_REPO_TOKEN`, production Drive scope, invalid
  scenario/timing values, and non-canary artifact scope.
- Synthetic state only: no production workspace, OpenCode data, Hermes data,
  artifacts, Drive folder, secrets, or runner identity.
- `remaining_handoffs` is capped at two. Every handoff decrements it. Only
  `baseline` and `overlap` may chain. All other scenarios require zero.
- Failure mocks exist only for explicit `predecessor-failure`,
  `predecessor-cancel`, and `gate-timeout` scenarios in `tests/lifecycle/gate.js`.
- Real restore, quiesce, staging, audit, manifest, carry-forward, SQLite checks,
  and coverage guards use the unchanged production scripts.
- The container uses `python:3.12-slim`; no Android SDK, Rust, real agents, or
  production proxy binaries are installed.
- Tailscale is optional and default false. Enabling it requires `TS_AUTHKEY`.
- Canary artifact names begin with
  `linux-remote-workspace-pizzabi-canary-lifecycle-`; retention is one day.
  Report artifacts begin with `pizzabi-lifecycle-` and also use one-day retention.
- `production_parity.py` keeps the documented allow-list: production runner files
  and exclusion semantics unchanged; helper workflow-path option; canary identity,
  timing, minimal profile, scenario hooks, and report-only differences.

## Local verification

```bash
python3 -m unittest discover -s tests/lifecycle -v
bun tests/lifecycle/test_gate.js
python3 -m unittest discover -s tests/snapshot -v
python3 -m unittest discover -s docker/ubuntu-remote/state-image/tests -v
bun tests/snapshot/test_runner_handoff.js
bun tests/snapshot/test_artifact_selector.js
python3 -m py_compile $(git ls-files '*.py')
bash -n $(git ls-files '*.sh')
```

Missing Docker, `rsync`, `sqlite3`, `tar`, `gzip`, Git, or Bun is an error, not a skip.

## Scenario expectations

| Scenario | Expected summary |
|---|---|
| `baseline` | Gate opens for declared predecessor when chained; generation increments by one; exact predecessor artifact restores; workspace and SQLite rows continue; valid snapshot uploads; at most two handoffs. |
| `overlap` | Same continuity as baseline; deterministic successor election; early successor is prepared; handoff gap is recorded; no duplicate dispatch. |
| `hermes-exclusion` | With flag on, Hermes-root checkout is excluded from the archive and a prepared checkout survives restore. |
| `inject-workspace-failure` | Workspace archive fails, other components still stage, previous verified workspace is carried forward, manifest marks it carried, following restore returns old workspace. |
| `inject-opencode-failure` | Corrupt/failed OpenCode archive is rejected, other components still stage, verified previous archive is carried forward and restores. |
| `predecessor-failure` | Synthetic failed predecessor produces `RUNNER HANDOFF NOT STARTED`; no restore, services, or snapshot. |
| `predecessor-cancel` | Helper returns `predecessor_cancelled`; no restore, services, or snapshot. |
| `gate-timeout` | Helper returns `predecessor_wait_timeout`; no restore, services, or snapshot. |

The final step must print either `Scenario result: PASS.` or
`Scenario result: PASS (safe no-op, no restore/services/snapshot).`
Any red check must remain red; do not hide or weaken checks.

## Owner-only dispatch

Push the reviewed lifecycle branch, then run one scenario at a time and wait for
each terminal result. GitHub concurrency retains only one pending run and cancels
intermediate queued runs.

GitHub requires a dispatchable workflow to exist on the default branch. With
explicit owner approval, temporarily set only the primary repository default:

```bash
gh api --method PATCH repos/imanpr33trai/pizzabi-rdp -f default_branch=canary/full-lifecycle
```

Dispatch commands:

```bash
gh workflow run arch-remote-canary.yml --repo imanpr33trai/pizzabi-rdp --ref canary/full-lifecycle -f scenario=baseline -f remaining_handoffs=2 -f session_seconds=300 -f early_handoff_lead_seconds=100 -f handoff_gate_cap_seconds=300 -f tailscale_enabled=false
gh workflow run arch-remote-canary.yml --repo imanpr33trai/pizzabi-rdp --ref canary/full-lifecycle -f scenario=overlap -f remaining_handoffs=1 -f session_seconds=300 -f early_handoff_lead_seconds=100 -f handoff_gate_cap_seconds=300 -f tailscale_enabled=false
gh workflow run arch-remote-canary.yml --repo imanpr33trai/pizzabi-rdp --ref canary/full-lifecycle -f scenario=hermes-exclusion -f remaining_handoffs=0 -f session_seconds=300 -f early_handoff_lead_seconds=100 -f handoff_gate_cap_seconds=300 -f tailscale_enabled=false
```

For the two failure-injection scenarios, first obtain a successful canary
predecessor run ID from `baseline`, then dispatch:

```bash
gh workflow run arch-remote-canary.yml --repo imanpr33trai/pizzabi-rdp --ref canary/full-lifecycle -f scenario=inject-workspace-failure -f remaining_handoffs=0 -f predecessor_run_id=PREDECESSOR_RUN_ID -f session_seconds=300 -f early_handoff_lead_seconds=100 -f handoff_gate_cap_seconds=300 -f tailscale_enabled=false
gh workflow run arch-remote-canary.yml --repo imanpr33trai/pizzabi-rdp --ref canary/full-lifecycle -f scenario=inject-opencode-failure -f remaining_handoffs=0 -f predecessor_run_id=PREDECESSOR_RUN_ID -f session_seconds=300 -f early_handoff_lead_seconds=100 -f handoff_gate_cap_seconds=300 -f tailscale_enabled=false
```

For the three synthetic no-op scenarios:

```bash
gh workflow run arch-remote-canary.yml --repo imanpr33trai/pizzabi-rdp --ref canary/full-lifecycle -f scenario=predecessor-failure -f remaining_handoffs=0 -f predecessor_run_id=1 -f handoff_gate_cap_seconds=1 -f session_seconds=300 -f early_handoff_lead_seconds=100 -f tailscale_enabled=false
gh workflow run arch-remote-canary.yml --repo imanpr33trai/pizzabi-rdp --ref canary/full-lifecycle -f scenario=predecessor-cancel -f remaining_handoffs=0 -f predecessor_run_id=1 -f handoff_gate_cap_seconds=1 -f session_seconds=300 -f early_handoff_lead_seconds=100 -f tailscale_enabled=false
gh workflow run arch-remote-canary.yml --repo imanpr33trai/pizzabi-rdp --ref canary/full-lifecycle -f scenario=gate-timeout -f remaining_handoffs=0 -f predecessor_run_id=1 -f handoff_gate_cap_seconds=1 -f session_seconds=300 -f early_handoff_lead_seconds=100 -f tailscale_enabled=false
```

Watch each run:

```bash
gh run list --repo imanpr33trai/pizzabi-rdp --workflow arch-remote-canary.yml --limit 10
gh run watch --repo imanpr33trai/pizzabi-rdp RUN_ID --exit-status
```

Restore the default branch after all authorized dispatches:

```bash
gh api --method PATCH repos/imanpr33trai/pizzabi-rdp -f default_branch=Singh
```

## Verification status

The lifecycle helpers, synthetic state, and two real-container carry-forward paths
pass locally. GitHub-hosted CI status for the pushed branches is recorded separately
in the run report. No Level 3 scenario has been dispatched yet. The helper-only PR
must remain separate from `canary/full-lifecycle`, and nothing may merge to Singh
without owner approval.

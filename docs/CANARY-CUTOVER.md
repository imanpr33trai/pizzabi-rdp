# Canary and rollback procedure (prepare only)

This document prepares a separate canary path. **Nothing in this procedure has been
executed.** Do not use the production runner ID, production Drive folder, production
latest pointer or production retention scope in the canary.

## Isolated canary identity

Use `.github/runner-persistence.canary.example.json` only on a canary branch in the
runtime repository `im4npr33trai/pizzabi-rdp`. It uses:

- Runner ID: `pizzabi-canary-01`
- Drive root folder: `pizzabi-rdp-canary`
- Snapshots folder: `synthetic-snapshots`
- Latest pointer: `canary-latest.json`

Create those folders in the configured rclone remote before the session. The folder
tree must be separate from `pizzabi-rdp/runners/pizzabi-remote-01`. Do not set the
canary config on `Singh` or overwrite the production
`.github/runner-persistence.json`.

## Hermes checkout exclusion lifecycle canary (prepared, not dispatched)

The branch `canary/hermes-exclusion-fix` carries a test-specific profile instead of
the generic canary example. It is isolated from production in every identifier:

- Runner ID `pizzabi-canary-exclusion-01`, display name
  `Pizzabi Hermes exclusion canary`.
- `restore.mode: latest`, `restore.source_repository: imanpr33trai/pizzabi-rdp`,
  and no `github_run_id`, `github_artifact_id`, or `github_artifact_name`. Artifact
  upload, discovery, selection, and both lifecycle runs stay in the primary
  repository; the secondary repository is neither queried nor required.
- Drive storage is disabled. The isolated folder names
  (`pizzabi-rdp-canary-exclusion`, `canary-exclusion-snapshots`,
  `canary-exclusion-latest.json`) are reserved for a later approved Drive run.
- The exclusion rule remains exactly `hermes-data:/hermes-agent`; staging, archive
  creation, and audit share that rule, and restore preserves the prepared checkout
  while replacing all other Hermes state.

### First-run bootstrap

A fresh runner ID has no artifact to restore. The canary profile sets
`restore.allow_empty_initial: true`, which the configuration loader accepts only on
`canary/*` branches and only with `restore.mode: latest`. The selector starts with
an empty workspace exactly once; later runs must select the prior canary artifact.
The bootstrap does not enable a production fallback or read production artifacts.

### Hermes version pin

Both installer call sites pass `--commit 1432f26bd6df5474ce36fb3c77acf4555de283c7`
when running on a `canary/*` branch. That commit is the peeled upstream `v1.0.1`
tag. Production branches keep `HERMES_INSTALL_COMMIT` empty and retain the
installer's normal behavior. Each install path verifies that
`~/.hermes/hermes-agent` HEAD matches the pin before continuing.

### Owner dispatch gates

Do not dispatch until the branch is reviewed and pushed to the primary repository.
The workflow rejects the canary run unless all of the following hold:

- branch is `canary/*` and the repository equals `restore.source_repository`;
- `continue_runner=false`, empty `predecessor_run_id`;
- overlap and early handoff are both disabled;
- Hermes exclusion is enabled, Drive backup is disabled;
- no pinned production run or artifact ID is configured.

Use these owner commands after approval, one at a time, and wait for the first run
to upload its artifact before starting the second:

```bash
gh workflow run arch-remote.yml --repo imanpr33trai/pizzabi-rdp \
  --ref canary/hermes-exclusion-fix \
  -f continue_runner=false -f maintenance_minutes=20
```

The first run logs the synthetic Hermes seed and snapshot sizes. The second run
must log restored Hermes state (the marker's `seed_run_id` must differ), the pinned
checkout HEAD, CLI usability, `hermes-data` in the manifest, and per-component plus
total archive sizes. Neither run starts another runner automatically.

## Copy order to the runtime fork

The primary repository `imanpr33trai/pizzabi-rdp` is the source of reviewed code and CI.
The runtime fork `im4npr33trai/pizzabi-rdp` is the repository that actually executes
`arch-remote.yml`.

1. Create a canary-only branch, for example `canary/restore-safety`, in the runtime fork.
2. Copy the reviewed workflow and helper code from the primary PR branch to that canary
   branch: `.github/workflows/arch-remote.yml`, `.github/workflows/snapshot-tests.yml`,
   all required files under `.github/scripts/`, `tests/snapshot/`, and the canary docs.
   Keep the production `.github/runner-persistence.json` unchanged.
3. On the canary branch only, copy
   `.github/runner-persistence.canary.example.json` to
   `.github/runner-persistence.json`. Verify the canary runner ID and all three Drive
   path fields before any manual run.
4. Run `snapshot-tests.yml` on the canary branch. Then have the owner manually dispatch
   a canary chain. Repository variables can opt in
   `RUNNER_ENABLE_OVERLAP=true` and `RUNNER_ENABLE_EARLY_HANDOFF=true`; those flags
   are honored only on `canary/*` branches. The Hermes checkout exclusion is read from
   the persistence profile instead of a repository variable. The canary profile enables
   it with `features.hermes_checkout_exclusion: true`; the production profile leaves the
   key absent, so the exclusion stays disabled there. Before enabling it, an
   owner-reviewed Hermes inventory must prove credentials, sessions, memories,
   skills, hooks and logs are outside `~/.hermes/hermes-agent`.
5. Populate only synthetic canary state (for example a marker file under
   `/workspace/.canary-fixture/` and a dedicated SQLite WAL fixture under the canary
   OpenCode data directory). Inspect the canary artifact manifest, checksums, component
   list, canary Drive copy and successor restore. Do not copy real workspace or OpenCode
   state into the canary.
6. After the canary owner approves the results, copy the same reviewed code files to the
   runtime fork's production branch **last**. Preserve its current production
   `.github/runner-persistence.json` and Drive configuration. Keep
   `RUNNER_ENABLE_PRODUCTION_FEATURES=false` and all feature flags off until the
   production cutover is explicitly approved.

Repository variables are repository-wide, not branch-specific. The workflow scopes
feature flags to `canary/*` branches. The additional
`RUNNER_ENABLE_PRODUCTION_FEATURES=true` gate is required for any production branch.
Do not enable that production gate during canary testing.

## Protected last-good snapshot (owner approval required)

Before production cutover, the owner should make one read-only-preserving copy of the
chosen last-good snapshot into a folder outside the production retention directory.
This is a preparation instruction only; it has not been run. After verifying the exact
source run/attempt and approving the destination, use a copy (never move, delete, sync,
or prune):

```bash
PROD_ROOT='gdrive:<production-root>/<production-runners>/<production-runner-id>'
PROTECTED='gdrive:<protected-root>/last-good-<run-id>-<attempt>'
SOURCE="$PROD_ROOT/<production-snapshots-folder>/run-<run-id>-<attempt>"
rclone copy "$SOURCE" "$PROTECTED" --immutable --transfers 2 --checkers 4
rclone check "$SOURCE" "$PROTECTED" --one-way
```

The protected destination must not be a child of the production snapshots folder that
the workflow retention code scans. Do not proceed until the owner verifies the copy.

## Rollback

The primary PR's last-known-good base is `Singh` commit
`8aef82f29222277a68fab782ef4372af34b545e5`. Keep the corresponding runtime-fork
baseline separately recorded before copying. Roll back by restoring the runtime fork's
previous `.github/workflows/arch-remote.yml`, required helper files and production
config from that recorded baseline. Do not rely on reverting only the primary repository:
the runtime fork is where production execution occurs.

Do not delete the new artifact or Drive snapshots during rollback. Leave both the
protected last-good copy and any canary evidence intact.

# Runner handoff and stale-session policy

## Default (all new flags off)

The workflow uses the original global `ubuntu-remote-session` concurrency group with
`cancel-in-progress: false`. Manual dispatches queue behind the active run, matching
the last-known-good `Singh` workflow. The legacy post-snapshot sequential dispatch is
used when early handoff is not explicitly enabled.

## Explicit overlap mode

Set `RUNNER_ENABLE_OVERLAP=true` to use predecessor-scoped concurrency groups.
An independent/manual dispatch while a session is active reaches the API guard and
exits as a visible no-op; it is not queued behind an overlap-group session. Wait for
the active session to finish and dispatch again.

When two live successors have the same predecessor marker, the active run with the
lowest numeric GitHub run ID is elected. Completed runs do not participate, and
runs from unrelated workflows do not participate. A non-elected successor exits
without restore, services, or snapshot.

## Stale or hung runs

The default stale warning threshold is 25,200 seconds (7 hours), configurable with
`RUNNER_STALE_SESSION_SECONDS` in the bounded range 3,600–86,400 seconds. A run
older than the threshold is reported as a potential stale/hung blocker, but remains
blocking. The guard never cancels a run or takes over its persistence paths.

The owner must verify that the corresponding Tailscale device, SSH endpoint,
container, and persistence writers are inactive. Only after that verification may
the owner manually resolve/cancel the stale GitHub Actions run and dispatch again.
Do not signal `sshd` or `tailscaled` as part of this recovery.

## No-op outcomes

Guard rejections, duplicate-election losses, predecessor cancellations, and gate
timeouts write an explicit run-summary heading and notice. They do not restore
state, start session services, or publish a snapshot.


## Feature rollout switches

The experimental behaviours are opt-in and default to off:

- `RUNNER_ENABLE_OVERLAP=false`
- `RUNNER_ENABLE_EARLY_HANDOFF=false`
- `RUNNER_ENABLE_PRODUCTION_FEATURES=false` (additional production scope gate)

The two feature variables are honored on `canary/*` branches. On every other branch,
they remain disabled unless the owner separately enables
`RUNNER_ENABLE_PRODUCTION_FEATURES=true`. This prevents setting repository variables
for a canary from changing the production runner on the runtime fork.

The Hermes checkout exclusion is configuration-driven rather than variable-driven. The
persistence profile may set `features.hermes_checkout_exclusion` to `true`; the key is
absent from the production profile, so the exclusion stays disabled there. When the key
is missing the workflow exports `RUNNER_ENABLE_HERMES_EXCLUSION=false`; when the key is
present but not a boolean the run fails before the container starts. Only the root-level
`hermes-agent` checkout is excluded, and only for the `hermes-data` component.

With all feature switches off, the workflow keeps the original global concurrency group,
uses the original sequential post-artifact dispatch, and snapshots/restores the full Hermes
home including legacy `hermes-agent` content. In-place restore and snapshot integrity
checks remain active because they are data-safety fixes, not optional features.

"use strict";

const DEFAULT_WORKFLOW_PATH = ".github/workflows/arch-remote.yml";
function getWorkflowPath() {
  return process.env.RUNNER_WORKFLOW_PATH || DEFAULT_WORKFLOW_PATH;
}
function getWorkflowId() {
  return getWorkflowPath().split("/").pop();
}
const ARTIFACT_PREFIX = "linux-remote-workspace-";

function output(core, key, value) {
  if (core && typeof core.setOutput === "function") core.setOutput(key, value == null ? "" : String(value));
}
function warn(core, message) {
  if (core && typeof core.warning === "function") core.warning(message);
  else if (core && typeof core.notice === "function") core.notice(message);
}
function isRunnerWorkflow(run) {
  return String(run.path || "").split("@", 1)[0] === getWorkflowPath();
}
function branchFromRef(ref) {
  return String(ref || "").replace(/^refs\/heads\//, "");
}

async function recordNoOp(core, heading, message) {
  if (core && core.summary) {
    const summary = core.summary;
    if (typeof summary.addHeading === "function") summary.addHeading(heading, 2);
    if (typeof summary.addRaw === "function") summary.addRaw(message);
    if (typeof summary.addEOL === "function") summary.addEOL();
    if (typeof summary.write === "function") await summary.write();
  }
  if (core && typeof core.notice === "function") core.notice(message);
}

async function guardRunnerSession({
  github, context, core, runnerId, predecessorRunId = "",
  staleAfterSeconds = 25200, overlapEnabled = false, now = () => Date.now(),
}) {
  if (!runnerId) throw new Error("Runner concurrency guard requires runner_id.");
  const predecessor = String(predecessorRunId || "");
  if (predecessor && !/^\d+$/.test(predecessor)) {
    throw new Error("predecessor_run_id must be numeric.");
  }
  if (!Number.isFinite(staleAfterSeconds) ||
      staleAfterSeconds < 3600 || staleAfterSeconds > 86400) {
    throw new Error("Stale-run threshold must be between 3600 and 86400 seconds.");
  }

  const { data } = await github.rest.actions.listWorkflowRuns({
    owner: context.repo.owner,
    repo: context.repo.repo,
    workflow_id: getWorkflowId(),
    per_page: 100,
  });
  const runs = Array.isArray(data.workflow_runs) ? data.workflow_runs : [];
  const active = runs.filter((run) =>
    String(run.id) !== String(context.runId) &&
    run.status !== "completed" &&
    isRunnerWorkflow(run)
  );

  const successorMarker = "Pizzabi handoff from " + predecessor;
  const activeSuccessors = predecessor ? active.filter((run) =>
    run.display_title === successorMarker || run.run_name === successorMarker
  ) : [];
  const successorIds = new Set(activeSuccessors.map((run) => String(run.id)));
  const electionIds = predecessor
    ? [String(context.runId), ...successorIds]
    : [String(context.runId)];
  electionIds.sort((left, right) => {
    const a = BigInt(left), b = BigInt(right);
    return a < b ? -1 : a > b ? 1 : 0;
  });
  const electedSuccessorId = predecessor ? electionIds[0] : "";
  const duplicateLoser = predecessor && electedSuccessorId !== String(context.runId);

  const conflicts = active.filter((run) =>
    String(run.id) !== predecessor && !successorIds.has(String(run.id))
  );
  const allowedParent = active.find((run) => String(run.id) === predecessor);
  const currentTime = now();
  const staleConflicts = conflicts.filter((run) => {
    const timestamp = Date.parse(run.run_started_at || run.created_at || run.updated_at || "");
    return Number.isFinite(timestamp) &&
      currentTime - timestamp >= staleAfterSeconds * 1000;
  });

  const allowed = conflicts.length === 0 && !duplicateLoser;
  const reason = duplicateLoser
    ? "duplicate_successor_not_elected"
    : allowed && electionIds.length > 1
      ? "deterministic_duplicate_successor_winner"
      : allowed
        ? (allowedParent ? "declared_predecessor_overlap" : "no_conflicting_session")
        : (staleConflicts.length ? "active_session_stale" : "independent_session_already_active");

  output(core, "allowed", allowed);
  output(core, "reason", reason);
  output(core, "active_run_ids", active.map((run) => String(run.id)).sort().join(","));
  output(core, "elected_successor_run_id", electedSuccessorId);

  if (!allowed) {
    const ids = conflicts.map((run) => "#" + run.run_number + " (" + run.id + ")").join(", ");
    let message;
    if (duplicateLoser) {
      message = "Duplicate successor run " + context.runId + " did not win deterministic election. " +
        "Run " + electedSuccessorId + " (lowest active run ID) is the only successor allowed to proceed. " +
        "This run will not restore state, start services, or write a snapshot.";
    } else if (staleConflicts.length) {
      const staleIds = staleConflicts.map((run) => "#" + run.run_number + " (" + run.id + ")").join(", ");
      message = "Potential stale/hung runner run(s): " + staleIds + ". They remain blocking; no automatic " +
        "cancellation or takeover will occur. Verify the corresponding Tailscale device, SSH endpoint, " +
        "container and writer processes are inactive. Only then manually resolve the stale GitHub run " +
        "and dispatch again.";
    } else {
      message = "Not starting runner " + runnerId + "; conflicting active workflow run(s): " + ids + ". " +
        (overlapEnabled
          ? "Manual/independent dispatches are rejected while overlap mode is enabled; wait for the active " +
            "session to finish, then dispatch again."
          : "This runner is serialized; a normal manual dispatch should remain queued behind the active run.") +
        " This run will not restore state, start services, or write a snapshot.";
    }
    if (core && typeof core.warning === "function") core.warning(message);
    await recordNoOp(core, "RUNNER SESSION NOT STARTED", message);
  } else if (allowedParent && core && typeof core.notice === "function") {
    core.notice("Allowed overlap with declared predecessor run " + predecessor +
      "; no other active session for this runner was found.");
  } else if (reason === "deterministic_duplicate_successor_winner" &&
             core && typeof core.notice === "function") {
    core.notice("This run won deterministic successor election (lowest active run ID " +
      electedSuccessorId + ").");
  }

  return {
    allowed,
    reason,
    activeRunIds: active.map((run) => String(run.id)),
    electedSuccessorRunId: electedSuccessorId,
    staleRunIds: staleConflicts.map((run) => String(run.id)),
  };
}

function findPredecessorArtifact(artifacts, runnerId, runId) {
  const prefix = ARTIFACT_PREFIX + runnerId + "-" + runId + "-";
  return artifacts.find((artifact) =>
    artifact && !artifact.expired &&
    typeof artifact.name === "string" &&
    artifact.name.startsWith(prefix) &&
    /^\d+$/.test(artifact.name.slice(prefix.length))
  );
}

async function previousSessionEnd(github, owner, repo, runId, core) {
  try {
    const { data } = await github.rest.actions.listJobsForWorkflowRun({
      owner, repo, run_id: Number(runId), per_page: 100,
    });
    for (const job of (Array.isArray(data.jobs) ? data.jobs : [])) {
      const maintain = (Array.isArray(job.steps) ? job.steps : [])
        .find((step) => step.name === "Maintain Remote Linux Session");
      if (maintain && maintain.completed_at) return maintain.completed_at;
    }
  } catch (error) {
    warn(core, "Could not read predecessor session-end timestamp: " + error.message);
  }
  return "";
}

async function waitForPredecessor({
  github, context, core, runnerId, predecessorRunId = "",
  waitCapSeconds = 1800, pollSeconds = 15,
  now = () => Date.now(),
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
}) {
  const predecessor = String(predecessorRunId || "");
  if (!predecessor) {
    const gateOpenedAt = new Date(now()).toISOString();
    output(core, "proceed", true);
    output(core, "reason", "manual_dispatch");
    output(core, "gate_opened_at", gateOpenedAt);
    output(core, "predecessor_session_ended_at", "");
    return { proceed: true, reason: "manual_dispatch", gateOpenedAt, predecessorSessionEndedAt: "" };
  }
  if (!/^\d+$/.test(predecessor)) throw new Error("predecessor_run_id must be numeric.");
  if (!runnerId) throw new Error("Handoff gate requires runner_id.");
  if (!Number.isFinite(waitCapSeconds) || waitCapSeconds < 1 || waitCapSeconds > 3600) {
    throw new Error("Handoff gate timeout must be between 1 and 3600 seconds.");
  }

  const owner = context.repo.owner;
  const repo = context.repo.repo;
  const deadline = now() + waitCapSeconds * 1000;
  const startedAt = now();
  const pollMs = Math.max(1000, pollSeconds * 1000);
  let lastLogAt = 0;
  if (core && typeof core.notice === "function") {
    core.notice("Handoff gate waiting for predecessor " + predecessor +
      "; hard cap=" + waitCapSeconds + "s; runner=" + runnerId + ".");
  }

  while (true) {
    const runResponse = await github.rest.actions.getWorkflowRun({
      owner, repo, run_id: Number(predecessor),
    });
    const run = runResponse.data || {};
    if (!isRunnerWorkflow(run) || run.head_branch !== branchFromRef(context.ref)) {
      throw new Error("Declared predecessor is not an arch-remote run on the same branch.");
    }

    // A manual cancellation is authoritative even if an artifact had appeared.
    if (run.status === "completed" && run.conclusion === "cancelled") {
      const gateOpenedAt = new Date(now()).toISOString();
      output(core, "proceed", false);
      output(core, "reason", "predecessor_cancelled");
      output(core, "gate_opened_at", gateOpenedAt);
      output(core, "predecessor_session_ended_at", "");
      const message = "Predecessor " + predecessor +
        " was manually cancelled. This successor exits without restore, services, or snapshot; " +
        "the owner must restart the chain with a manual arch-remote.yml dispatch.";
      await recordNoOp(core, "RUNNER HANDOFF CANCELLED", message);
      return { proceed: false, reason: "predecessor_cancelled", gateOpenedAt, predecessorSessionEndedAt: "" };
    }

    let artifacts = [];
    try {
      const artifactResponse = await github.rest.actions.listWorkflowRunArtifacts({
        owner, repo, run_id: Number(predecessor), per_page: 100,
      });
      artifacts = Array.isArray(artifactResponse.data.artifacts)
        ? artifactResponse.data.artifacts : [];
    } catch (error) {
      warn(core, "Could not list predecessor artifacts yet: " + error.message);
    }
    const artifact = findPredecessorArtifact(artifacts, runnerId, predecessor);
    if (artifact) {
      const sessionEndedAt = await previousSessionEnd(github, owner, repo, predecessor, core);
      const gateOpenedAt = new Date(now()).toISOString();
      output(core, "proceed", true);
      output(core, "reason", "predecessor_snapshot_uploaded");
      output(core, "artifact_id", artifact.id);
      output(core, "artifact_name", artifact.name);
      output(core, "gate_opened_at", gateOpenedAt);
      output(core, "predecessor_session_ended_at", sessionEndedAt);
      if (core && typeof core.notice === "function") {
        core.notice("Handoff gate opened at " + gateOpenedAt + " on uploaded predecessor artifact " +
          artifact.name + " (ID " + artifact.id + "); predecessor status=" + run.status +
          "/" + (run.conclusion || "pending") + ".");
      }
      return { proceed: true, reason: "predecessor_snapshot_uploaded",
        artifact, gateOpenedAt, predecessorSessionEndedAt: sessionEndedAt };
    }

    if (run.status === "completed") {
      const failed = run.conclusion !== "success";
      const reason = failed
        ? "predecessor_failed_without_snapshot_fallback"
        : "predecessor_completed_without_snapshot_fallback";
      const gateOpenedAt = new Date(now()).toISOString();
      output(core, "proceed", true);
      output(core, "reason", reason);
      output(core, "artifact_id", "");
      output(core, "artifact_name", "");
      output(core, "gate_opened_at", gateOpenedAt);
      output(core, "predecessor_session_ended_at", "");
      warn(core, "Predecessor " + predecessor + " concluded " +
        (run.conclusion || "without a conclusion") +
        " without its own snapshot. Opening gate; existing latest-artifact selection and fallback will recover state.");
      return { proceed: true, reason, gateOpenedAt, predecessorSessionEndedAt: "" };
    }

    const current = now();
    if (current >= deadline) {
      const elapsed = Math.round((current - startedAt) / 1000);
      output(core, "proceed", false);
      output(core, "reason", "predecessor_wait_timeout");
      output(core, "gate_opened_at", new Date(current).toISOString());
      const message = "HANDOFF NOT STARTED: predecessor " + predecessor +
        " remained " + run.status + " after " + elapsed + "s (gate cap " +
        waitCapSeconds + "s). No restore, session services, or snapshot ran. " +
        "After confirming the predecessor is no longer active and its state is safe, " +
        "restart the chain with a manual arch-remote.yml dispatch.";
      warn(core, message);
      await recordNoOp(core, "RUNNER HANDOFF NOT STARTED", message);
      return {
        proceed: false,
        reason: "predecessor_wait_timeout",
        gateOpenedAt: new Date(current).toISOString(),
        predecessorSessionEndedAt: "",
      };
    }

    if (current - lastLogAt >= 60000) {
      lastLogAt = current;
      if (core && typeof core.info === "function") {
        core.info("Handoff gate remains closed; predecessor status=" + run.status +
          ", elapsed=" + Math.floor((current - startedAt) / 1000) + "s.");
      }
    }
    await sleep(Math.min(pollMs, deadline - current));
  }
}

module.exports = {
  WORKFLOW_PATH: DEFAULT_WORKFLOW_PATH,
  DEFAULT_WORKFLOW_PATH,
  getWorkflowPath,
  getWorkflowId,
  branchFromRef,
  findPredecessorArtifact,
  guardRunnerSession,
  waitForPredecessor,
};

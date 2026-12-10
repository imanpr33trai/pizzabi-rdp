"use strict";

const { guardRunnerSession, waitForPredecessor } = require(
  "../../.github/scripts/runner-handoff.js"
);

function fakeGithub(scenario) {
  const headBranch = process.env.GITHUB_REF_NAME ||
    process.env.GITHUB_REF.replace(/^refs\/heads\//, "");
  if (scenario === "predecessor-failure") {
    return { rest: { actions: {
      getWorkflowRun: async () => ({ data: {
        id: Number(process.env.PREDECESSOR_RUN_ID), status: "completed", conclusion: "failure",
        path: process.env.RUNNER_WORKFLOW_PATH, head_branch: headBranch,
      }}),
      listWorkflowRunArtifacts: async () => ({ data: { artifacts: [] } }),
      listJobsForWorkflowRun: async () => ({ data: { jobs: [] } }),
    }}};
  }
  if (scenario === "predecessor-cancel") {
    return { rest: { actions: {
      getWorkflowRun: async () => ({ data: {
        id: Number(process.env.PREDECESSOR_RUN_ID), status: "completed", conclusion: "cancelled",
        path: process.env.RUNNER_WORKFLOW_PATH, head_branch: headBranch,
      }}),
      listWorkflowRunArtifacts: async () => ({ data: { artifacts: [] } }),
      listJobsForWorkflowRun: async () => ({ data: { jobs: [] } }),
    }}};
  }
  if (scenario === "gate-timeout") {
    return { rest: { actions: {
      getWorkflowRun: async () => ({ data: {
        id: Number(process.env.PREDECESSOR_RUN_ID), status: "in_progress", conclusion: null,
        path: process.env.RUNNER_WORKFLOW_PATH, head_branch: headBranch,
      }}),
      listWorkflowRunArtifacts: async () => ({ data: { artifacts: [] } }),
      listJobsForWorkflowRun: async () => ({ data: { jobs: [] } }),
    }}};
  }
  throw new Error("Synthetic gate is only used for explicit predecessor failure scenarios.");
}

async function realGate({ github, context, core, scenario }) {
  const predecessor = process.env.PREDECESSOR_RUN_ID || "";
  const guard = await guardRunnerSession({
    github,
    context,
    core,
    predecessorRunId: predecessor,
    runnerId: process.env.RUNNER_ID,
    overlapEnabled: true,
    staleAfterSeconds: 25200,
  });
  if (!guard.allowed) {
    return {
      proceed: false,
      reason: guard.reason,
      gateOpenedAt: new Date().toISOString(),
      predecessorSessionEndedAt: "",
    };
  }
  return await waitForPredecessor({
    github,
    context,
    core,
    predecessorRunId: predecessor,
    runnerId: process.env.RUNNER_ID,
    waitCapSeconds: Number(process.env.HANDOFF_GATE_CAP_SECONDS),
    pollSeconds: 5,
  });
}

async function syntheticGate({ core, scenario }) {
  const [owner, repo] = process.env.GITHUB_REPOSITORY.split("/");
  const context = {
    repo: { owner, repo },
    ref: process.env.GITHUB_REF,
    runId: Number(process.env.GITHUB_RUN_ID),
  };
  return await waitForPredecessor({
    github: fakeGithub(scenario),
    context,
    core,
    runnerId: process.env.RUNNER_ID,
    predecessorRunId: process.env.PREDECESSOR_RUN_ID,
    waitCapSeconds: Number(process.env.HANDOFF_GATE_CAP_SECONDS),
    pollSeconds: 1,
    now: () => Date.now(),
    sleep: async () => {},
  });
}

module.exports = async function lifecycleGate({ github, context, core }) {
  const scenario = process.env.SCENARIO;
  let result;
  if (["predecessor-failure", "predecessor-cancel", "gate-timeout"].includes(scenario)) {
    result = await syntheticGate({ core, scenario });
    if (scenario === "predecessor-failure" && (
        result.reason === "predecessor_completed_without_snapshot_fallback" ||
        result.reason === "predecessor_failed_without_snapshot_fallback")) {
      result = {
        proceed: false,
        reason: "predecessor_failed",
        gateOpenedAt: new Date().toISOString(),
        predecessorSessionEndedAt: "",
      };
      if (core && core.summary) {
        core.summary.addHeading("RUNNER HANDOFF NOT STARTED", 2);
        core.summary.addRaw(
          "The declared canary predecessor failed without a snapshot. " +
          "No restore, services, or snapshot will run; restart with a manual " +
          "arch-remote-canary.yml dispatch."
        );
        core.summary.addEOL();
      }
    }
  } else {
    result = await realGate({ github, context, core, scenario });
  }

  const metrics = {
    scenario,
    proceed: Boolean(result.proceed),
    reason: result.reason,
    gate_opened_at: result.gateOpenedAt || "",
    predecessor_session_ended_at: result.predecessorSessionEndedAt || "",
  };
  core.setOutput("proceed", String(metrics.proceed));
  core.setOutput("reason", metrics.reason);
  core.setOutput("gate_opened_at", metrics.gate_opened_at);
  core.setOutput("predecessor_session_ended_at", metrics.predecessor_session_ended_at);
  return metrics;
};

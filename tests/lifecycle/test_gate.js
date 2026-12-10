"use strict";

const assert = require("node:assert/strict");
const lifecycleGate = require("./gate.js");

function makeCore() {
  const outputs = {};
  return {
    outputs,
    setOutput(key, value) { outputs[key] = String(value); },
    notice() {},
    warning() {},
    summary: {
      addHeading() { return this; },
      addRaw() { return this; },
      addEOL() { return this; },
      async write() {},
    },
  };
}

async function runSynthetic(scenario) {
  process.env.SCENARIO = scenario;
  process.env.PREDECESSOR_RUN_ID = "1";
  process.env.RUNNER_ID = "pizzabi-canary-lifecycle";
  process.env.GITHUB_REPOSITORY = "imanpr33trai/pizzabi-rdp";
  process.env.GITHUB_REF = "refs/heads/canary/full-lifecycle";
  process.env.GITHUB_RUN_ID = "900";
  process.env.RUNNER_WORKFLOW_PATH = ".github/workflows/arch-remote-canary.yml";
  process.env.HANDOFF_GATE_CAP_SECONDS = "1";
  return await lifecycleGate({
    github: {},
    context: { repo: { owner: "imanpr33trai", repo: "pizzabi-rdp" }, runId: 900 },
    core: makeCore(),
  });
}


async function runRealSuccessor() {
  process.env.SCENARIO = "baseline";
  process.env.PREDECESSOR_RUN_ID = "123";
  process.env.RUNNER_ID = "pizzabi-canary-lifecycle";
  process.env.GITHUB_REPOSITORY = "imanpr33trai/pizzabi-rdp";
  process.env.GITHUB_REF = "refs/heads/canary/full-lifecycle";
  process.env.GITHUB_RUN_ID = "900";
  process.env.RUNNER_WORKFLOW_PATH = ".github/workflows/arch-remote-canary.yml";
  process.env.HANDOFF_GATE_CAP_SECONDS = "1";
  const github = { rest: { actions: {
    listWorkflowRuns: async () => ({ data: { workflow_runs: [] } }),
    getWorkflowRun: async () => ({ data: {
      id: 123,
      status: "completed",
      conclusion: "success",
      path: ".github/workflows/arch-remote-canary.yml",
      head_branch: "canary/full-lifecycle",
    }}),
    listWorkflowRunArtifacts: async () => ({ data: { artifacts: [{
      id: 456,
      name: "linux-remote-workspace-pizzabi-canary-lifecycle-123-1",
      expired: false,
    }] } }),
    listJobsForWorkflowRun: async () => ({ data: { jobs: [] } }),
  } } };
  return await lifecycleGate({
    github,
    context: {
      repo: { owner: "imanpr33trai", repo: "pizzabi-rdp" },
      ref: "refs/heads/canary/full-lifecycle",
      runId: 900,
    },
    core: makeCore(),
  });
}
\n(async () => {
  const realSuccessor = await runRealSuccessor();\n  assert.equal(realSuccessor.proceed, true);\n  assert.equal(realSuccessor.reason, "predecessor_snapshot_uploaded");\n\n  const failed = await runSynthetic("predecessor-failure");
  assert.equal(failed.proceed, false);
  assert.equal(failed.reason, "predecessor_failed");

  const cancelled = await runSynthetic("predecessor-cancel");
  assert.equal(cancelled.proceed, false);
  assert.equal(cancelled.reason, "predecessor_cancelled");

  const timeout = await runSynthetic("gate-timeout");
  assert.equal(timeout.proceed, false);
  assert.equal(timeout.reason, "predecessor_wait_timeout");

  process.stdout.write("Lifecycle synthetic gate tests passed.\n");
})().catch((error) => {
  process.stderr.write(String(error.stack || error) + "\n");
  process.exitCode = 1;
});

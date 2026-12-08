"use strict";

const assert = require("node:assert/strict");
const select = require("../../.github/scripts/select-previous-runner-artifact.js");

const canaryName = "pizzabi-canary-real-scripts-restore-2-1";
const productionName = "linux-remote-workspace-pizzabi-remote-01-3-1";
const runs = [
  {
    id: 1, run_number: 1, run_attempt: 1,
    path: ".github/workflows/canary-real-scripts.yml",
    status: "completed", conclusion: "success", created_at: "2026-01-03T00:00:00Z",
  },
  {
    id: 2, run_number: 2, run_attempt: 1,
    path: ".github/workflows/arch-remote.yml",
    status: "completed", conclusion: "success", created_at: "2026-01-02T00:00:00Z",
  },
  {
    id: 3, run_number: 3, run_attempt: 1,
    path: ".github/workflows/arch-remote.yml",
    status: "completed", conclusion: "success", created_at: "2026-01-01T00:00:00Z",
  },
];
const artifacts = {
  1: [{ id: 11, name: canaryName, created_at: "2026-01-03T00:00:00Z", expired: false }],
  2: [{ id: 22, name: canaryName, created_at: "2026-01-02T00:00:00Z", expired: false }],
  3: [{ id: 33, name: productionName, created_at: "2026-01-01T00:00:00Z", expired: false }],
};
const api = {
  rest: {
    actions: {
      async listWorkflowRuns() {
        return { data: { workflow_runs: runs } };
      },
      async listWorkflowRunArtifacts({ run_id }) {
        return { data: { artifacts: artifacts[run_id] || [] } };
      },
    },
  },
};

(async () => {
  Object.assign(process.env, {
    RESTORE_MODE: "latest",
    RUNNER_ID: "pizzabi-remote-01",
    DRIVE_RESTORED: "false",
    DRIVE_RESTORE_INCOMPLETE: "false",
    SOURCE_REPOSITORY: "imanpr33trai/pizzabi-rdp",
    TARGET_BRANCH: "Singh",
    PREDECESSOR_RUN_ID: "",
  });
  const outputs = {};
  await select({
    github: api,
    sourceGithub: api,
    context: { repo: { owner: "imanpr33trai", repo: "pizzabi-rdp" }, runId: 999 },
    core: { setOutput(key, value) { outputs[key] = value; }, notice() {}, warning() {} },
  });
  const candidates = JSON.parse(outputs.candidates);
  assert.deepEqual(candidates.map(item => item.run_id), ["3"]);
  assert.equal(candidates[0].artifact_name, productionName);
  assert.equal(candidates.some(item => item.artifact_name.includes("pizzabi-canary-")), false);
  process.stdout.write("Production selector ignored canary workflow paths and canary-prefixed artifacts.\n");
})().catch(error => {
  process.stderr.write(String(error.stack || error) + "\n");
  process.exitCode = 1;
});

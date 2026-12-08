"use strict";

const assert = require("node:assert/strict");
const DEFAULT_WORKFLOW_PATH = ".github/workflows/arch-remote.yml";
const select = require("../../.github/scripts/select-previous-runner-artifact.js");

function makeApi(repository, runIds) {
  return {
    rest: {
      actions: {
        async getWorkflowRun({ run_id }) {
          if (String(run_id) === String(process.env.PREDECESSOR_RUN_ID)) {
            return { data: {
              id: Number(run_id), run_number: 130, path: process.env.RUNNER_WORKFLOW_PATH || DEFAULT_WORKFLOW_PATH,
              status: "in_progress", conclusion: null, run_attempt: 1,
              head_sha: "predecessor-sha", head_branch: "Singh"
            }};
          }
          return { data: {
            id: Number(process.env.SOURCE_RUN_ID), run_number: 55, path: ".github/workflows/arch-remote.yml",
            status: "completed", conclusion: "success", run_attempt: 1,
            head_sha: "pinned-sha", head_branch: "Singh"
          }};
        },
        async listWorkflowRuns({ workflow_id }) {
          assert.equal(workflow_id, (process.env.RUNNER_WORKFLOW_PATH || DEFAULT_WORKFLOW_PATH).split("/").pop());
          return { data: { workflow_runs: runIds.map(id => ({
            id, run_number: id, path: process.env.RUNNER_WORKFLOW_PATH || DEFAULT_WORKFLOW_PATH,
            status: "completed", conclusion: "success", run_attempt: 1,
            created_at: new Date(id * 1000).toISOString(),
            head_sha: "sha-" + id, head_branch: "Singh"
          })) }};
        },
        async listWorkflowRunArtifacts({ run_id }) {
          const id = Number(run_id);
          const name = id === 55
            ? "linux-remote-workspace-pizzabi-remote-01-47467788256-1"
            : "linux-remote-workspace-pizzabi-remote-01-" + id + "-1";
          return { data: { artifacts: [{
            id: id === Number(process.env.SOURCE_RUN_ID) ? 550 : id * 10, name, created_at: new Date(id * 1000).toISOString(), expired: false
          }]}};
        }
      }
    }
  };
}

async function run(mode, predecessor = "", workflowPath = "") {
  if (workflowPath) process.env.RUNNER_WORKFLOW_PATH = workflowPath;
  else delete process.env.RUNNER_WORKFLOW_PATH;
  process.env.RESTORE_MODE = mode;
  process.env.RUNNER_ID = "pizzabi-remote-01";
  process.env.SOURCE_REPOSITORY = "im4npr33trai/pizzabi-rdp";
  process.env.SOURCE_RUN_ID = "47467788256";
  process.env.SOURCE_RUN_NUMBER = "55";
  process.env.SOURCE_ARTIFACT_ID = "550";
  process.env.SOURCE_ARTIFACT_NAME =
    "linux-remote-workspace-pizzabi-remote-01-47467788256-1";
  process.env.SOURCE_WORKFLOW_PATH = ".github/workflows/arch-remote.yml";
  process.env.TARGET_BRANCH = "Singh";
  process.env.DRIVE_RESTORED = "false";
  process.env.DRIVE_RESTORE_INCOMPLETE = "false";
  process.env.PREDECESSOR_RUN_ID = predecessor;
  process.env.PREDECESSOR_ARTIFACT_ID = predecessor ? "1300" : "";
  process.env.PREDECESSOR_ARTIFACT_NAME = predecessor
    ? "linux-remote-workspace-pizzabi-remote-01-" + predecessor + "-1" : "";
  const outputs = {};
  const core = {
    setOutput(key, value) { outputs[key] = value; },
    notice() {},
    warning() {}
  };
  const github = makeApi("imanpr33trai/pizzabi-rdp", [130, 120, 110, 100]);
  const sourceGithub = makeApi("im4npr33trai/pizzabi-rdp", [125, 115, 105, 95]);
  await select({
    github, sourceGithub,
    context: { repo: { owner: "imanpr33trai", repo: "pizzabi-rdp" }, runId: 9999 },
    core
  });
  return JSON.parse(outputs.candidates);
}

(async () => {
  const pinnedThenLatest = await run("pinned_then_latest");
  assert.equal(pinnedThenLatest.length, 3);
  assert.equal(pinnedThenLatest[0].run_id, "47467788256");
  assert.equal(pinnedThenLatest[0].selection_reason, "configured pinned recovery artifact");
  assert.deepEqual(pinnedThenLatest.slice(1).map(item => item.run_id), ["130", "125"]);

  const latest = await run("latest");
  assert.deepEqual(latest.map(item => item.run_id), ["130", "125", "120"]);

  const handoffLatest = await run("latest", "130");
  assert.equal(handoffLatest[0].run_id, "130");
  assert.equal(handoffLatest[0].selection_reason, "predecessor artifact uploaded for handoff");
  assert.deepEqual(handoffLatest.slice(1).map(item => item.run_id), ["125", "120"]);

  const pinned = await run("pinned");
  assert.equal(pinned.length, 1);
  assert.equal(pinned[0].run_id, "47467788256");
  const canary = await run("latest", "", ".github/workflows/arch-remote-canary.yml");
  assert.deepEqual(canary.map(item => item.run_id), ["130", "125", "120"]);
  process.stdout.write("Artifact selector default and canary workflow-path tests passed.\n");
})().catch(error => {
  process.stderr.write(String(error.stack || error) + "\n");
  process.exitCode = 1;
});

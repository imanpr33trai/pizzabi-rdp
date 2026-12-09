"use strict";

const DEFAULT_WORKFLOW_PATH = ".github/workflows/arch-remote.yml";
function getWorkflowPath() {
  return process.env.RUNNER_WORKFLOW_PATH || DEFAULT_WORKFLOW_PATH;
}
function getWorkflowId() {
  return getWorkflowPath().split("/").pop();
}
const HANDOFF_PREFIX = "Pizzabi handoff from ";

async function dispatchNextRunner({
  fetchImpl = globalThis.fetch,
  apiUrl = "https://api.github.com",
  token, owner, repo, branch, parentRunId,
  continueRunner = true,
  extraInputs = {},
}) {
  if (String(continueRunner).toLowerCase() !== "true") {
    return { dispatched: false, reason: "continue_runner_disabled" };
  }
  if (!fetchImpl || !token || !owner || !repo || !branch || !/^\d+$/.test(String(parentRunId))) {
    throw new Error("Early dispatch requires token, repository, branch, and numeric parentRunId.");
  }
  const base = apiUrl.replace(/\/$/, "");
  const workflowId = getWorkflowId();
  const headers = {
    Authorization: "Bearer " + token,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "Content-Type": "application/json",
  };
  const marker = HANDOFF_PREFIX + String(parentRunId);
  if (typeof extraInputs !== "object" || Array.isArray(extraInputs) || extraInputs === null) {
    throw new Error("extraInputs must be an object.");
  }
  if (Object.keys(extraInputs).some((key) => key in { continue_runner: true, predecessor_run_id: true })) {
    throw new Error("extraInputs cannot override dispatch defaults.");
  }
  const listUrl = base + "/repos/" + encodeURIComponent(owner) + "/" +
    encodeURIComponent(repo) + "/actions/workflows/" + encodeURIComponent(workflowId) +
    "/runs?branch=" + encodeURIComponent(branch) + "&per_page=100";
  const listed = await fetchImpl(listUrl, { method: "GET", headers });
  if (!listed.ok) throw new Error("Could not check for an existing successor (HTTP " + listed.status + ").");
  const payload = await listed.json();
  const runs = Array.isArray(payload.workflow_runs) ? payload.workflow_runs : [];
  // Only a live successor is a duplicate. A completed historical run must
  // not block a later, deliberately restarted chain.
  const existing = runs.find((run) =>
    run && run.status !== "completed" &&
    (run.display_title === marker || run.run_name === marker)
  );
  if (existing) {
    return { dispatched: false, reason: "successor_already_exists",
      successorRunId: existing.id, marker };
  }

  const dispatchUrl = base + "/repos/" + encodeURIComponent(owner) + "/" +
    encodeURIComponent(repo) + "/actions/workflows/" + encodeURIComponent(workflowId) + "/dispatches";
  const created = await fetchImpl(dispatchUrl, {
    method: "POST",
    headers,
    body: JSON.stringify({
      ref: branch,
      inputs: {
        continue_runner: String(continueRunner).toLowerCase(),
        predecessor_run_id: String(parentRunId),
        ...extraInputs,
      },
    }),
  });
  if (!created.ok) throw new Error("Workflow dispatch failed (HTTP " + created.status + ").");
  return { dispatched: true, reason: "successor_dispatched", marker };
}

async function main() {
  const [owner, repo] = String(process.env.GITHUB_REPOSITORY || "").split("/");
  const result = await dispatchNextRunner({
    token: process.env.GITHUB_TOKEN,
    owner, repo,
    branch: process.env.GITHUB_REF_NAME,
    parentRunId: process.env.GITHUB_RUN_ID,
    continueRunner: process.env.CONTINUE_RUNNER,
  });
  console.log(result.dispatched
    ? "[handoff] Early successor dispatched: " + result.marker
    : "[handoff] Dispatch skipped: " + result.reason +
      (result.successorRunId ? " (run " + result.successorRunId + ")" : ""));
}
if (require.main === module) {
  main().catch((error) => {
    console.error("[handoff] Early dispatch failed: " + error.message);
    process.exitCode = 1;
  });
}
module.exports = { dispatchNextRunner };

"use strict";

const { dispatchNextRunner } = require("../../.github/scripts/dispatch-next-runner.js");

function extraInputs() {
  const raw = process.env.RUNNER_CANARY_EXTRA_INPUTS || "{}";
  const parsed = JSON.parse(raw);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("RUNNER_CANARY_EXTRA_INPUTS must contain a JSON object.");
  }
  return parsed;
}

async function main() {
  const [owner, repo] = String(process.env.GITHUB_REPOSITORY || "").split("/");
  const result = await dispatchNextRunner({
    token: process.env.GITHUB_TOKEN,
    owner, repo,
    branch: process.env.GITHUB_REF_NAME,
    parentRunId: process.env.GITHUB_RUN_ID,
    continueRunner: true,
    extraInputs: extraInputs(),
  });
  const output = process.env.GITHUB_OUTPUT;
  if (output) {
    require("node:fs").appendFileSync(output, [
      `dispatched=${result.dispatched}`,
      `reason=${result.reason || ""}`,
      `successor_run_id=${result.successorRunId || ""}`,
      `marker=${result.marker || ""}`,
    ].join("\n") + "\n");
  }
  console.log(JSON.stringify(result));
}

main().catch((error) => {
  console.error(error.stack || String(error));
  process.exitCode = 1;
});

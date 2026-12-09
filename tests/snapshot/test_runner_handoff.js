"use strict";
const assert = require("node:assert/strict");
const { guardRunnerSession, waitForPredecessor, getWorkflowPath, getWorkflowId } = require("../../.github/scripts/runner-handoff");
const { dispatchNextRunner } = require("../../.github/scripts/dispatch-next-runner");

const context = { repo: { owner: "owner", repo: "repo" }, ref: "refs/heads/Singh", runId: 900 };
const artifact = { id: 777, name: "linux-remote-workspace-pizzabi-remote-01-123-1", expired: false };
function githubFor(run, artifacts = []) {
  return { rest: { actions: {
    getWorkflowRun: async () => ({ data: run }),
    listWorkflowRunArtifacts: async () => ({ data: { artifacts } }),
    listJobsForWorkflowRun: async () => ({ data: { jobs: [{ steps: [
      { name: "Maintain Remote Linux Session", completed_at: "2026-12-07T10:00:00Z" },
    ] }] } }),
    listWorkflowRuns: async () => ({ data: { workflow_runs: [] } }),
  } } };
}
async function testWorkflowPathConfiguration() {
  delete process.env.RUNNER_WORKFLOW_PATH;
  assert.equal(getWorkflowPath(), ".github/workflows/arch-remote.yml");
  assert.equal(getWorkflowId(), "arch-remote.yml");
  let defaultWorkflow = "";
  const defaultApi = githubFor({});
  defaultApi.rest.actions.listWorkflowRuns = async (args) => {
    defaultWorkflow = args.workflow_id;
    return { data: { workflow_runs: [] } };
  };
  await guardRunnerSession({
    github: defaultApi, context,
    core: { setOutput() {}, notice() {}, warning() {} },
    runnerId: "default-fixture",
  });
  assert.equal(defaultWorkflow, "arch-remote.yml");

  process.env.RUNNER_WORKFLOW_PATH = ".github/workflows/arch-remote-canary.yml";
  assert.equal(getWorkflowPath(), ".github/workflows/arch-remote-canary.yml");
  assert.equal(getWorkflowId(), "arch-remote-canary.yml");
  let requestedWorkflow = "";
  const api = githubFor({});
  api.rest.actions.listWorkflowRuns = async (args) => {
    requestedWorkflow = args.workflow_id;
    return { data: { workflow_runs: [] } };
  };
  await guardRunnerSession({
    github: api, context, core: { setOutput() {}, notice() {}, warning() {} },
    runnerId: "canary-fixture",
  });
  assert.equal(requestedWorkflow, "arch-remote-canary.yml");

  const canaryGate = await waitForPredecessor({
    github: githubFor({ id: 123, status: "in_progress", conclusion: null,
      path: ".github/workflows/arch-remote-canary.yml", head_branch: "canary/full-lifecycle" }, [artifact]),
    context: { ...context, ref: "refs/heads/canary/full-lifecycle" },
    core: { setOutput() {}, notice() {}, warning() {} },
    runnerId: "pizzabi-remote-01", predecessorRunId: "123",
    waitCapSeconds: 5, now: () => 1000, sleep: async () => {},
  });
  assert.equal(canaryGate.proceed, true);
  delete process.env.RUNNER_WORKFLOW_PATH;
}
async function testGateOutcomes() {
  let output = {};
  const core = { setOutput: (k,v) => { output[k] = v; }, notice() {}, warning() {}, info() {} };
  const success = await waitForPredecessor({
    github: githubFor({ id: 123, status: "in_progress", conclusion: null, path: ".github/workflows/arch-remote.yml", head_branch: "Singh" }, [artifact]),
    context, core, runnerId: "pizzabi-remote-01", predecessorRunId: "123",
    waitCapSeconds: 5, now: () => 1000, sleep: async () => {},
  });
  assert.equal(success.proceed, true);
  assert.equal(success.reason, "predecessor_snapshot_uploaded");
  assert.equal(output.artifact_id, "777");
  assert.equal(output.predecessor_session_ended_at, "2026-12-07T10:00:00Z");

  const completedSuccess = await waitForPredecessor({
    github: githubFor({
      id: 123, status: "completed", conclusion: "success",
      path: ".github/workflows/arch-remote.yml", head_branch: "Singh",
    }, [artifact]),
    context, core, runnerId: "pizzabi-remote-01", predecessorRunId: "123",
    waitCapSeconds: 5, now: () => 1500, sleep: async () => {},
  });
  assert.equal(completedSuccess.proceed, true);
  assert.equal(completedSuccess.reason, "predecessor_snapshot_uploaded");

  const successfulWithoutArtifact = await waitForPredecessor({
    github: githubFor({
      id: 123, status: "completed", conclusion: "success",
      path: ".github/workflows/arch-remote.yml", head_branch: "Singh",
    }),
    context, core, runnerId: "pizzabi-remote-01", predecessorRunId: "123",
    waitCapSeconds: 5, now: () => 1750, sleep: async () => {},
  });
  assert.equal(successfulWithoutArtifact.proceed, true);
  assert.equal(successfulWithoutArtifact.reason, "predecessor_completed_without_snapshot_fallback");

  const failed = await waitForPredecessor({
    github: githubFor({ id: 123, status: "completed", conclusion: "failure", path: ".github/workflows/arch-remote.yml", head_branch: "Singh" }),
    context, core, runnerId: "pizzabi-remote-01", predecessorRunId: "123",
    waitCapSeconds: 5, now: () => 2000, sleep: async () => {},
  });
  assert.equal(failed.proceed, true);
  assert.equal(failed.reason, "predecessor_failed_without_snapshot_fallback");

  output = {};
  const cancelled = await waitForPredecessor({
    github: githubFor({ id: 123, status: "completed", conclusion: "cancelled", path: ".github/workflows/arch-remote.yml", head_branch: "Singh" }, [artifact]),
    context, core, runnerId: "pizzabi-remote-01", predecessorRunId: "123",
    waitCapSeconds: 5, now: () => 3000, sleep: async () => {},
  });
  assert.equal(cancelled.proceed, false);
  assert.equal(cancelled.reason, "predecessor_cancelled");
  assert.equal(output.proceed, "false");

  let clock = 0;
  let noOpSummary = "";
  const timeoutCore = {
    setOutput: (k,v) => { output[k] = v; },
    warning() {},
    notice(message) { noOpSummary += message; },
    summary: {
      addHeading(value) { noOpSummary += value + "\\n"; return this; },
      addRaw(value) { noOpSummary += value; return this; },
      addEOL() { return this; },
      async write() {},
    },
  };
  const timedOut = await waitForPredecessor({
    github: githubFor({ id: 123, status: "in_progress", conclusion: null, path: ".github/workflows/arch-remote.yml", head_branch: "Singh" }),
    context, core: timeoutCore, runnerId: "pizzabi-remote-01", predecessorRunId: "123",
    waitCapSeconds: 2, pollSeconds: 1,
    now: () => clock, sleep: async (ms) => { clock += ms; },
  });
  assert.equal(timedOut.proceed, false);
  assert.equal(timedOut.reason, "predecessor_wait_timeout");
  assert.equal(output.proceed, "false");
  assert.match(noOpSummary, /HANDOFF NOT STARTED/);
  assert.match(noOpSummary, /No restore, session services, or snapshot ran/);
  assert.ok(noOpSummary.includes("manual arch-remote.yml dispatch"));
}
async function testConcurrencyGuard() {
  let output = {};
  let visibleSummary = "";
  const core = {
    setOutput: (k,v) => { output[k] = v; },
    notice(message) { visibleSummary += message + "\\n"; },
    warning(message) { visibleSummary += message + "\\n"; },
    summary: {
      addHeading(value) { visibleSummary += value + "\\n"; return this; },
      addRaw(value) { visibleSummary += value; return this; },
      addEOL() { return this; },
      async write() {},
    },
  };
  const active = (id, extra = {}) => ({
    id, run_number: id, status: "in_progress",
    path: ".github/workflows/arch-remote.yml",
    created_at: "2026-12-07T16:00:00.000Z",
    ...extra,
  });
  const api = githubFor({});
  const contextFor = (runId) => ({ ...context, runId });
  const nowMs = Date.parse("2026-12-07T17:00:00.000Z");

  // Manual dispatch conflicts with a live session and is visibly rejected when
  // overlap mode is enabled. With overlap disabled GitHub concurrency queues it.
  api.rest.actions.listWorkflowRuns = async () => ({ data: { workflow_runs: [active(101)] } });
  const manual = await guardRunnerSession({
    github: api, context: contextFor(900), core, runnerId: "pizzabi-remote-01",
    overlapEnabled: true, now: () => nowMs,
  });
  assert.equal(manual.allowed, false);
  assert.equal(manual.reason, "independent_session_already_active");
  assert.match(visibleSummary, /Manual\/independent dispatches are rejected/);
  assert.equal(output.allowed, "false");

  // Ignore completed duplicate markers and unrelated workflows. The declared
  // predecessor may remain active while its deterministic child is prepared.
  visibleSummary = "";
  api.rest.actions.listWorkflowRuns = async () => ({ data: { workflow_runs: [
    { id: 80, status: "completed", path: ".github/workflows/arch-remote.yml",
      display_title: "Pizzabi handoff from 123" },
    { id: 81, status: "in_progress", path: ".github/workflows/unrelated.yml",
      display_title: "Pizzabi handoff from 123" },
    active(123),
  ] } });
  const child = await guardRunnerSession({
    github: api, context: contextFor(900), core, runnerId: "pizzabi-remote-01",
    predecessorRunId: "123", now: () => nowMs,
  });
  assert.equal(child.allowed, true);
  assert.equal(child.reason, "declared_predecessor_overlap");

  // Two simultaneous active successors are resolved by lowest numeric run ID.
  const siblingRuns = [
    active(123),
    active(205, { display_title: "Pizzabi handoff from 123" }),
    active(204, { run_name: "Pizzabi handoff from 123" }),
    { id: 190, status: "completed", path: ".github/workflows/arch-remote.yml",
      display_title: "Pizzabi handoff from 123" },
    { id: 203, status: "in_progress", path: ".github/workflows/unrelated.yml",
      display_title: "Pizzabi handoff from 123" },
  ];
  api.rest.actions.listWorkflowRuns = async () => ({ data: { workflow_runs: siblingRuns } });
  const winner = await guardRunnerSession({
    github: api, context: contextFor(204), core, runnerId: "pizzabi-remote-01",
    predecessorRunId: "123", now: () => nowMs,
  });
  assert.equal(winner.allowed, true);
  assert.equal(winner.reason, "deterministic_duplicate_successor_winner");
  assert.equal(winner.electedSuccessorRunId, "204");

  visibleSummary = "";
  const loser = await guardRunnerSession({
    github: api, context: contextFor(205), core, runnerId: "pizzabi-remote-01",
    predecessorRunId: "123", now: () => nowMs,
  });
  assert.equal(loser.allowed, false);
  assert.equal(loser.reason, "duplicate_successor_not_elected");
  assert.equal(loser.electedSuccessorRunId, "204");
  assert.match(visibleSummary, /lowest active run ID/);

  // A run older than the stale threshold remains blocked but gets actionable
  // visibility. The guard never calls cancelWorkflowRun or bypasses the lock.
  visibleSummary = "";
  api.rest.actions.listWorkflowRuns = async () => ({ data: { workflow_runs: [
    active(111, { created_at: "2026-12-07T08:00:00.000Z" }),
  ] } });
  const stale = await guardRunnerSession({
    github: api, context: contextFor(900), core, runnerId: "pizzabi-remote-01",
    staleAfterSeconds: 3600, now: () => nowMs,
  });
  assert.equal(stale.allowed, false);
  assert.equal(stale.reason, "active_session_stale");
  assert.deepEqual(stale.staleRunIds, ["111"]);
  assert.match(visibleSummary, /no automatic cancellation or takeover/);
  assert.match(visibleSummary, /manually resolve the stale GitHub run/);
}
async function testDispatchWorkflowPathConfiguration() {
  process.env.RUNNER_WORKFLOW_PATH = ".github/workflows/arch-remote-canary.yml";
  const urls = [];
  const fetchImpl = async (url, options = {}) => {
    urls.push(url);
    return options.method === "POST"
      ? { ok: true, status: 204 }
      : { ok: true, status: 200, json: async () => ({ workflow_runs: [] }) };
  };
  const result = await dispatchNextRunner({
    fetchImpl, token: "test", owner: "owner", repo: "repo", branch: "canary/full-lifecycle",
    parentRunId: "123", continueRunner: true,
  });
  assert.equal(result.dispatched, true);
  assert.ok(urls.every(url => url.includes("/actions/workflows/arch-remote-canary.yml/")));
  delete process.env.RUNNER_WORKFLOW_PATH;
}

async function testDispatchExtraInputs() {
  let body;
  const fetchImpl = async (_url, options = {}) => {
    if (options.method === "POST") {
      body = JSON.parse(options.body).inputs;
      return { ok: true, status: 204 };
    }
    return { ok: true, status: 200, json: async () => ({ workflow_runs: [] }) };
  };
  const result = await dispatchNextRunner({
    fetchImpl, token: "test", owner: "owner", repo: "repo", branch: "canary/full-lifecycle",
    parentRunId: "123", continueRunner: true,
    extraInputs: { scenario: "baseline", remaining_handoffs: "1" },
  });
  assert.equal(result.dispatched, true);
  assert.deepEqual(body, {
    continue_runner: "true",
    predecessor_run_id: "123",
    scenario: "baseline",
    remaining_handoffs: "1",
  });
  await assert.rejects(
    dispatchNextRunner({
      fetchImpl, token: "test", owner: "owner", repo: "repo", branch: "Singh",
      parentRunId: "123", continueRunner: true,
      extraInputs: { continue_runner: "false" },
    })
  );
}
async function testDispatchIdempotency() {
  const marker = "Pizzabi handoff from 123";
  let posts = 0;
  let successorVisible = false;
  const requestedUrls = [];
  const createFetch = async (url, options = {}) => {
    requestedUrls.push(url);
    if (options.method === "POST") {
      posts += 1;
      const input = JSON.parse(options.body).inputs;
      assert.equal(input.predecessor_run_id, "123");
      assert.equal(input.continue_runner, "true");
      successorVisible = true;
      return { ok: true, status: 204 };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        workflow_runs: successorVisible
          ? [{ id: 456, display_title: marker }]
          : [],
      }),
    };
  };

  const first = await dispatchNextRunner({
    fetchImpl: createFetch, token: "test", owner: "owner", repo: "repo",
    branch: "Singh", parentRunId: "123", continueRunner: true,
  });
  assert.equal(first.dispatched, true);
  assert.equal(posts, 1);
  assert.ok(requestedUrls.every(url => url.includes("/actions/workflows/arch-remote.yml/")));

  const second = await dispatchNextRunner({
    fetchImpl: createFetch, token: "test", owner: "owner", repo: "repo",
    branch: "Singh", parentRunId: "123", continueRunner: true,
  });
  assert.equal(second.dispatched, false);
  assert.equal(second.reason, "successor_already_exists");
  assert.equal(posts, 1);

  const disabled = await dispatchNextRunner({
    fetchImpl: createFetch, token: "test", owner: "owner", repo: "repo",
    branch: "Singh", parentRunId: "123", continueRunner: false,
  });
  assert.equal(disabled.dispatched, false);
  assert.equal(disabled.reason, "continue_runner_disabled");
  assert.equal(posts, 1);
}
async function testCompletedSuccessorDoesNotBlockDispatch() {
  const marker = "Pizzabi handoff from 123";
  let posts = 0;
  const fetchWithCompletedRun = async (_url, options = {}) => {
    if (options.method === "POST") {
      posts += 1;
      return { ok: true, status: 204 };
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        workflow_runs: [
          { id: 456, status: "completed", display_title: marker },
          { id: 450, status: "completed", display_title: "Pizzabi handoff from 999" },
        ],
      }),
    };
  };
  const result = await dispatchNextRunner({
    fetchImpl: fetchWithCompletedRun, token: "test", owner: "owner", repo: "repo",
    branch: "Singh", parentRunId: "123", continueRunner: true,
  });
  assert.equal(result.dispatched, true);
  assert.equal(posts, 1);
}

(async () => {
  await testWorkflowPathConfiguration();
  await testGateOutcomes();
  await testConcurrencyGuard();
  await testDispatchWorkflowPathConfiguration();
  await testDispatchExtraInputs();
  await testDispatchIdempotency();
  await testCompletedSuccessorDoesNotBlockDispatch();
  console.log("Runner handoff unit tests passed.");
})().catch((error) => { console.error(error); process.exitCode = 1; });

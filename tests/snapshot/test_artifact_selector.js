"use strict";

const assert = require("node:assert/strict");
const select = require("../../.github/scripts/select-previous-runner-artifact.js");

const DEFAULT_WORKFLOW_PATH = ".github/workflows/arch-remote.yml";
const CURRENT_REPOSITORY = "imanpr33trai/pizzabi-rdp";
const SOURCE_REPOSITORY = "im4npr33trai/pizzabi-rdp";
const RUNNER_ID = "pizzabi-remote-01";
const PINNED_RUN_ID = 47467788256;
const PINNED_ARTIFACT_ID = 550;

function httpError(status, message) {
  const error = new Error(message || "HTTP " + status);
  error.status = status;
  return error;
}

function syntheticTime(id) {
  // Keep synthetic runs in December 2026 so ordering is not dominated by the
  // small fixture IDs or by the older pinned run.
  return new Date(
    Date.UTC(2026, 11, 10, 12, 0, 0) + (Number(id) % 100000) * 1000
  ).toISOString();
}

function makeRun({
  id,
  runNumber = id,
  path = DEFAULT_WORKFLOW_PATH,
  status = "completed",
  conclusion = "success",
  branch = "Singh",
  attempt = 1,
  createdAt = syntheticTime(id),
} = {}) {
  return {
    id: Number(id),
    run_number: runNumber,
    run_attempt: attempt,
    path,
    status,
    conclusion,
    head_branch: branch,
    head_sha: "sha-" + id,
    created_at: createdAt,
  };
}

function makeArtifact({
  id,
  runId,
  name = "linux-remote-workspace-" + RUNNER_ID + "-" + runId + "-1",
  expired = false,
  createdAt = syntheticTime(runId),
} = {}) {
  return {
    id,
    name,
    created_at: createdAt,
    expired,
  };
}

function createApi({ repository, runs = [], artifacts = {}, failures = {} }) {
  const calls = [];
  const findRun = (id) => runs.find((run) => String(run.id) === String(id));
  return {
    repository,
    calls,
    rest: {
      actions: {
        async getWorkflowRun(params) {
          calls.push(["getWorkflowRun", params]);
          if (failures.getWorkflowRun) throw failures.getWorkflowRun;
          const run = findRun(params.run_id);
          if (!run) throw httpError(404, "Not Found");
          return { data: run };
        },
        async listWorkflowRuns(params) {
          calls.push(["listWorkflowRuns", params]);
          if (failures.listWorkflowRuns) throw failures.listWorkflowRuns;
          return { data: { workflow_runs: runs } };
        },
        async listWorkflowRunArtifacts(params) {
          calls.push(["listWorkflowRunArtifacts", params]);
          if (failures.listWorkflowRunArtifacts) throw failures.listWorkflowRunArtifacts;
          return { data: { artifacts: artifacts[String(params.run_id)] || [] } };
        },
      },
    },
  };
}

function makeWorld({
  currentRuns = [130, 120, 110, 100].map((id) => makeRun({ id })),
  sourceRuns,
  currentArtifacts = {},
  sourceArtifacts,
  currentFailures = {},
  sourceFailures = {},
} = {}) {
  const pinnedRun = makeRun({
    id: PINNED_RUN_ID,
    runNumber: 55,
    createdAt: "2026-12-05T08:11:29Z",
  });
  const defaultCurrentArtifacts = {};
  for (const run of currentRuns) {
    defaultCurrentArtifacts[String(run.id)] = [
      makeArtifact({ id: run.id * 10, runId: run.id, createdAt: run.created_at }),
    ];
  }
  const rollingSourceRuns = sourceRuns || [
    pinnedRun,
    ...[125, 115, 105, 95].map((id) => makeRun({ id })),
  ];
  const defaultSourceArtifacts = {};
  for (const run of rollingSourceRuns) {
    const id = run.id === PINNED_RUN_ID ? PINNED_ARTIFACT_ID : run.id * 10;
    defaultSourceArtifacts[String(run.id)] = [
      makeArtifact({ id, runId: run.id, createdAt: run.created_at }),
    ];
  }
  return {
    currentApi: createApi({
      repository: CURRENT_REPOSITORY,
      runs: currentRuns,
      artifacts: { ...defaultCurrentArtifacts, ...currentArtifacts },
      failures: currentFailures,
    }),
    sourceApi: createApi({
      repository: SOURCE_REPOSITORY,
      runs: rollingSourceRuns,
      artifacts: { ...defaultSourceArtifacts, ...sourceArtifacts },
      failures: sourceFailures,
    }),
  };
}

function setEnvironment({
  mode = "latest",
  sourceRepository = SOURCE_REPOSITORY,
  runnerId = RUNNER_ID,
  targetBranch = "Singh",
  workflowPath = "",
  driveRestored = "false",
  driveRestoreIncomplete = "false",
  driveRestoredRunId = "",
  allowEmptyInitial = "false",
  predecessorRunId = "",
  predecessorArtifactId = "",
  predecessorArtifactName = "",
} = {}) {
  process.env.RESTORE_MODE = mode;
  process.env.RUNNER_ID = runnerId;
  process.env.SOURCE_REPOSITORY = sourceRepository;
  process.env.SOURCE_RUN_ID = String(PINNED_RUN_ID);
  process.env.SOURCE_RUN_NUMBER = "55";
  process.env.SOURCE_ARTIFACT_ID = String(PINNED_ARTIFACT_ID);
  process.env.SOURCE_ARTIFACT_NAME =
    "linux-remote-workspace-" + RUNNER_ID + "-" + PINNED_RUN_ID + "-1";
  process.env.SOURCE_WORKFLOW_PATH = DEFAULT_WORKFLOW_PATH;
  process.env.TARGET_BRANCH = targetBranch;
  process.env.DRIVE_RESTORED = driveRestored;
  process.env.DRIVE_RESTORE_INCOMPLETE = driveRestoreIncomplete;
  process.env.DRIVE_RESTORED_RUN_ID = driveRestoredRunId;
  process.env.ALLOW_EMPTY_INITIAL = allowEmptyInitial;
  process.env.PREDECESSOR_RUN_ID = predecessorRunId;
  process.env.PREDECESSOR_ARTIFACT_ID = predecessorArtifactId;
  process.env.PREDECESSOR_ARTIFACT_NAME = predecessorArtifactName;
  if (workflowPath) process.env.RUNNER_WORKFLOW_PATH = workflowPath;
  else delete process.env.RUNNER_WORKFLOW_PATH;
}

async function runSelector({
  world = makeWorld(),
  mode = "latest",
  sourceRepository = SOURCE_REPOSITORY,
  runnerId = RUNNER_ID,
  targetBranch = "Singh",
  workflowPath = "",
  driveRestored = "false",
  driveRestoreIncomplete = "false",
  driveRestoredRunId = "",
  allowEmptyInitial = "false",
  predecessorRunId = "",
  predecessorArtifactId = "",
  predecessorArtifactName = "",
  includeSourceClient = true,
} = {}) {
  setEnvironment({
    mode,
    sourceRepository,
    runnerId,
    targetBranch,
    workflowPath,
    driveRestored,
    driveRestoreIncomplete,
    driveRestoredRunId,
    allowEmptyInitial,
    predecessorRunId,
    predecessorArtifactId,
    predecessorArtifactName,
  });
  const outputs = {};
  const notices = [];
  const warnings = [];
  const core = {
    setOutput(key, value) {
      outputs[key] = value;
    },
    notice(message) {
      notices.push(message);
    },
    warning(message) {
      warnings.push(message);
    },
  };
  let error = null;
  try {
    await select({
      github: world.currentApi,
      sourceGithub: includeSourceClient ? world.sourceApi : null,
      context: {
        repo: { owner: "imanpr33trai", repo: "pizzabi-rdp" },
        runId: 9999,
      },
      core,
    });
  } catch (caught) {
    error = caught;
  }
  return {
    outputs,
    candidates: JSON.parse(outputs.candidates || "[]"),
    notices,
    warnings,
    error,
  };
}

function expectNoError(result) {
  assert.equal(result.error, null, result.error && result.error.stack);
}

function expectError(result, pattern) {
  assert.ok(result.error, "expected the selector to fail closed");
  assert.match(result.error.message, pattern);
  assert.deepEqual(result.candidates, []);
}

(async () => {
  {
    // Same-repository restores keep the primary client and never touch the
    // secondary client, even when a separate client object was supplied.
    const world = makeWorld();
    const result = await runSelector({
      world,
      sourceRepository: CURRENT_REPOSITORY,
    });
    expectNoError(result);
    assert.equal(result.candidates.length, 3);
    assert.ok(result.candidates.every((item) => item.repository === CURRENT_REPOSITORY));
    assert.deepEqual(result.candidates.map((item) => item.run_id), ["130", "120", "110"]);
    assert.equal(world.sourceApi.calls.length, 0);
  }

  {
    // Cross-repository selection uses the secondary authenticated client for
    // the source repository and the primary client for the current repository.
    const world = makeWorld();
    const result = await runSelector({ world });
    expectNoError(result);
    assert.deepEqual(result.candidates.map((item) => item.run_id), ["130", "125", "120"]);
    assert.deepEqual(result.candidates.map((item) => item.repository), [
      CURRENT_REPOSITORY,
      SOURCE_REPOSITORY,
      CURRENT_REPOSITORY,
    ]);
    assert.ok(
      world.sourceApi.calls.some(
        ([method, params]) =>
          method === "listWorkflowRuns" &&
          params.owner === "im4npr33trai" &&
          params.repo === "pizzabi-rdp"
      ),
      "source repository must be queried through the source client"
    );
    assert.ok(
      world.currentApi.calls.every(([, params]) => params.owner === "imanpr33trai"),
      "the primary client must not be used for the source repository"
    );
    const sourceListing = world.sourceApi.calls.find(
      ([method]) => method === "listWorkflowRuns"
    );
    assert.equal(sourceListing[1].branch, "Singh");
    assert.equal(sourceListing[1].status, "completed");
    assert.equal(sourceListing[1].workflow_id, "arch-remote.yml");
    assert.equal(sourceListing[1].per_page, 100);
  }

  {
    // Pinned restore is preferred, then bounded fallback fills the remaining
    // slots with the newest eligible successful snapshots.
    const result = await runSelector({ mode: "pinned_then_latest" });
    expectNoError(result);
    assert.equal(result.candidates.length, 3);
    assert.equal(result.candidates[0].run_id, String(PINNED_RUN_ID));
    assert.equal(
      result.candidates[0].selection_reason,
      "configured pinned recovery artifact"
    );
    assert.deepEqual(
      result.candidates.slice(1).map((item) => item.run_id),
      ["130", "125"]
    );
  }

  {
    // Pinned mode is strict: exactly one verified configured artifact.
    const result = await runSelector({ mode: "pinned" });
    expectNoError(result);
    assert.equal(result.candidates.length, 1);
    assert.equal(result.candidates[0].run_id, String(PINNED_RUN_ID));
    assert.equal(result.candidates[0].artifact_id, String(PINNED_ARTIFACT_ID));
  }

  {
    // Missing pinned artifact falls back only when the mode permits it.
    const world = makeWorld({ sourceArtifacts: { [PINNED_RUN_ID]: [] } });
    const fallback = await runSelector({ world, mode: "pinned_then_latest" });
    expectNoError(fallback);
    assert.deepEqual(
      fallback.candidates.map((item) => item.run_id),
      ["130", "125", "120"]
    );
    assert.ok(
      fallback.warnings.some((message) => message.includes("Pinned recovery artifact")),
      "missing pinned artifact must be reported"
    );

    const strictWorld = makeWorld({ sourceArtifacts: { [PINNED_RUN_ID]: [] } });
    const strict = await runSelector({ world: strictWorld, mode: "pinned" });
    expectError(strict, /No eligible successful snapshot artifacts/);
  }

  {
    // Expired pinned artifacts are never selected.
    const world = makeWorld({
      sourceArtifacts: {
        [PINNED_RUN_ID]: [
          makeArtifact({
            id: PINNED_ARTIFACT_ID,
            runId: PINNED_RUN_ID,
            expired: true,
          }),
        ],
      },
    });
    const result = await runSelector({ world, mode: "pinned" });
    expectError(result, /No eligible successful snapshot artifacts/);
  }

  {
    // A configured source token that cannot read the source repository fails
    // closed. It must not be silently replaced by a same-repository result.
    const world = makeWorld({
      sourceFailures: { listWorkflowRuns: httpError(403, "Resource not accessible") },
    });
    const result = await runSelector({ world });
    expectError(result, /configured source repository/);
    assert.match(result.error.message, /SOURCE_REPO_TOKEN/);
    assert.doesNotMatch(result.error.message, /No eligible successful/);
  }

  {
    // Authentication failures while validating a pinned artifact also fail
    // closed instead of falling back to the current repository.
    const world = makeWorld({
      sourceFailures: { getWorkflowRun: httpError(401, "Bad credentials") },
    });
    const result = await runSelector({ world, mode: "pinned_then_latest" });
    expectError(result, /configured source repository/);
    assert.match(result.error.message, /401/);
  }

  {
    // A caller that forgets to provide the secondary client cannot
    // accidentally query the source repository with the primary client.
    const world = makeWorld();
    const result = await runSelector({ world, includeSourceClient: false });
    expectError(result, /authenticated source client/);
  }

  {
    // Unreachable or incorrectly named source repositories fail explicitly.
    const world = makeWorld({
      sourceFailures: { listWorkflowRuns: httpError(404, "Not Found") },
    });
    const result = await runSelector({ world });
    expectError(result, /configured source repository/);
    assert.match(result.error.message, /404/);
  }

  {
    // Wrong workflow paths are never eligible.
    const wrongPath = ".github/workflows/arch-remote-canary.yml";
    const world = makeWorld({
      currentRuns: [130, 120].map((id) => makeRun({ id, path: wrongPath })),
      sourceRuns: [125, 115].map((id) => makeRun({ id, path: wrongPath })),
    });
    const result = await runSelector({ world });
    expectError(result, /No eligible successful snapshot artifacts/);
  }

  {
    // Wrong runner IDs and artifact names are never eligible.
    const world = makeWorld({
      currentRuns: [130].map((id) => makeRun({ id })),
      sourceRuns: [125].map((id) => makeRun({ id })),
      currentArtifacts: {
        130: [makeArtifact({ id: 1300, runId: 130, name: "linux-remote-workspace-other-runner-130-1" })],
      },
      sourceArtifacts: {
        125: [makeArtifact({ id: 1250, runId: 125, name: "linux-remote-workspace-other-runner-125-1" })],
      },
    });
    const wrongRunner = await runSelector({ world });
    expectError(wrongRunner, /No eligible successful snapshot artifacts/);

    const wrongArtifactWorld = makeWorld({
      currentRuns: [130].map((id) => makeRun({ id })),
      sourceRuns: [125].map((id) => makeRun({ id })),
      currentArtifacts: {
        130: [makeArtifact({ id: 1300, runId: 130, name: "wrong-artifact-name" })],
      },
      sourceArtifacts: {
        125: [makeArtifact({ id: 1250, runId: 125, name: "wrong-artifact-name" })],
      },
    });
    const wrongName = await runSelector({ world: wrongArtifactWorld });
    expectError(wrongName, /No eligible successful snapshot artifacts/);
  }

  {
    // Runs that are not completed successful runs are not candidates.
    const world = makeWorld({
      currentRuns: [
        makeRun({ id: 130, conclusion: "failure" }),
        makeRun({ id: 120, status: "in_progress", conclusion: null }),
      ],
      sourceRuns: [
        makeRun({ id: 125, conclusion: "cancelled" }),
        makeRun({ id: 115, status: "queued", conclusion: null }),
      ],
    });
    const result = await runSelector({ world });
    expectError(result, /No eligible successful snapshot artifacts/);
  }

  {
    // Incorrect pinned run metadata is rejected rather than trusted.
    const world = makeWorld({
      sourceRuns: [
        makeRun({
          id: PINNED_RUN_ID,
          runNumber: 55,
          path: ".github/workflows/wrong.yml",
          createdAt: "2026-12-05T08:11:29Z",
        }),
        ...[130, 120].map((id) => makeRun({ id })),
      ],
    });
    const strict = await runSelector({ world, mode: "pinned" });
    expectError(strict, /No eligible successful snapshot artifacts/);
    const fallbackWorld = makeWorld({
      sourceRuns: [
        makeRun({
          id: PINNED_RUN_ID,
          runNumber: 55,
          path: ".github/workflows/wrong.yml",
          createdAt: "2026-12-05T08:11:29Z",
        }),
        ...[130, 120].map((id) => makeRun({ id })),
      ],
    });
    const fallback = await runSelector({ world: fallbackWorld, mode: "pinned_then_latest" });
    expectNoError(fallback);
    assert.deepEqual(
      fallback.candidates.slice(0, 2).map((item) => item.run_id),
      ["130", "120"]
    );
  }

  {
    // A completely restored Drive snapshot short-circuits artifact selection.
    const world = makeWorld();
    const result = await runSelector({
      world,
      driveRestored: "true",
      driveRestoreIncomplete: "false",
    });
    expectNoError(result);
    assert.deepEqual(result.candidates, []);
    assert.equal(world.currentApi.calls.length, 0);
    assert.equal(world.sourceApi.calls.length, 0);
  }

  {
    // Predecessor artifacts keep priority without duplicating the same
    // artifact later in the rolling candidate list.
    const world = makeWorld();
    world.currentApi.rest.actions.listWorkflowRunArtifacts = (params) => {
      world.currentApi.calls.push(["listWorkflowRunArtifacts", params]);
      if (String(params.run_id) === "130") {
        return Promise.resolve({
          data: {
            artifacts: [
              makeArtifact({
                id: 1300,
                runId: 130,
                name: "linux-remote-workspace-" + RUNNER_ID + "-130-1",
              }),
            ],
          },
        });
      }
      return Promise.resolve({
        data: {
          artifacts: [
            makeArtifact({ id: Number(params.run_id) * 10, runId: params.run_id }),
          ],
        },
      });
    };
    const result = await runSelector({
      world,
      predecessorRunId: "130",
      predecessorArtifactId: "1300",
      predecessorArtifactName: "linux-remote-workspace-" + RUNNER_ID + "-130-1",
    });
    expectNoError(result);
    assert.equal(result.candidates[0].run_id, "130");
    assert.equal(
      result.candidates[0].selection_reason,
      "predecessor artifact uploaded for handoff"
    );
    assert.deepEqual(
      result.candidates.slice(1).map((item) => item.run_id),
      ["125", "120"]
    );
  }

  {
    // A failed predecessor artifact must not bypass the successful-run
    // requirement applied to rolling and pinned restore candidates.
    const world = makeWorld({
      currentRuns: [
        makeRun({ id: 130, conclusion: "failure" }),
        makeRun({ id: 120 }),
        makeRun({ id: 110 }),
      ],
      sourceRuns: [],
    });
    const result = await runSelector({
      world,
      sourceRepository: CURRENT_REPOSITORY,
      predecessorRunId: "130",
      predecessorArtifactId: "1300",
      predecessorArtifactName: "linux-remote-workspace-" + RUNNER_ID + "-130-1",
    });
    expectNoError(result);
    assert.deepEqual(result.candidates.map((item) => item.run_id), ["120", "110"]);
    assert.ok(
      result.warnings.some((message) => message.includes("successful completed run")),
      "an unsuccessful predecessor must be rejected with a warning"
    );
  }

  {
    // The Hermes exclusion canary is same-repository only. Its unique runner
    // ID, canary branch, and primary repository select a primary artifact
    // without ever calling the secondary client.
    const branch = "canary/hermes-exclusion-fix";
    const canaryRunner = "pizzabi-canary-exclusion-01";
    const world = makeWorld({
      currentRuns: [130, 120].map((id) => makeRun({ id, branch })),
      currentArtifacts: {
        130: [makeArtifact({
          id: 1300,
          runId: 130,
          name: "linux-remote-workspace-" + canaryRunner + "-130-1",
        })],
        120: [makeArtifact({
          id: 1200,
          runId: 120,
          name: "linux-remote-workspace-" + canaryRunner + "-120-1",
        })],
      },
    });
    const result = await runSelector({
      world,
      sourceRepository: CURRENT_REPOSITORY,
      runnerId: canaryRunner,
      targetBranch: branch,
    });
    expectNoError(result);
    assert.deepEqual(result.candidates.map((item) => item.run_id), ["130", "120"]);
    assert.ok(result.candidates.every((item) => item.repository === CURRENT_REPOSITORY));
    assert.equal(world.sourceApi.calls.length, 0);
    const listing = world.currentApi.calls.find(([method]) => method === "listWorkflowRuns");
    assert.equal(listing[1].owner, "imanpr33trai");
    assert.equal(listing[1].branch, branch);
  }

  {
    // A canary run with an explicitly approved empty-initial bootstrap may
    // start with no snapshot. Selection must stay empty instead of throwing.
    const result = await runSelector({
      world: makeWorld({ currentRuns: [], sourceRuns: [] }),
      allowEmptyInitial: "true",
      targetBranch: "canary/hermes-exclusion-fix",
    });
    expectNoError(result);
    assert.deepEqual(result.candidates, []);
    assert.equal(result.outputs.artifact_id, "");
    assert.ok(
      result.notices.some((message) => message.includes("empty-initial bootstrap")),
      "the empty-initial bootstrap must be reported"
    );
  }

  {
    // Empty-initial bootstrap is never honored outside canary branches.
    const result = await runSelector({
      world: makeWorld({ currentRuns: [], sourceRuns: [] }),
      allowEmptyInitial: "true",
      targetBranch: "Singh",
    });
    expectError(result, /only supported on canary/);
  }

  {
    // Empty-initial bootstrap cannot be combined with pinned restore modes.
    const result = await runSelector({
      world: makeWorld({ currentRuns: [], sourceRuns: [] }),
      mode: "pinned",
      allowEmptyInitial: "true",
      targetBranch: "canary/hermes-exclusion-fix",
    });
    expectError(result, /restore mode latest/);
  }

  {
    // A source permission failure must still fail closed even when the
    // empty-initial bootstrap is approved.
    const world = makeWorld({
      currentRuns: [],
      sourceRuns: [],
      sourceFailures: { listWorkflowRuns: httpError(403, "Resource not accessible") },
    });
    const result = await runSelector({
      world,
      allowEmptyInitial: "true",
      targetBranch: "canary/hermes-exclusion-fix",
    });
    expectError(result, /configured source repository/);
  }

  {
    // A transient listing failure must not be treated as "no previous
    // snapshot". The bootstrap is only valid when the history is readable.
    const world = makeWorld({
      currentRuns: [],
      sourceRuns: [],
      currentFailures: { listWorkflowRuns: httpError(500, "Server Error") },
    });
    const result = await runSelector({
      world,
      allowEmptyInitial: "true",
      targetBranch: "canary/hermes-exclusion-fix",
    });
    expectError(result, /listing failure/);
  }

  {
    // A previous successful canary snapshot that expired is not a fresh
    // install; fail closed instead of silently starting empty.
    const branch = "canary/hermes-exclusion-fix";
    const world = makeWorld({
      currentRuns: [130].map((id) => makeRun({ id, branch })),
      sourceRuns: [],
      currentArtifacts: {
        130: [makeArtifact({ id: 1300, runId: 130, expired: true })],
      },
    });
    const result = await runSelector({
      world,
      allowEmptyInitial: "true",
      targetBranch: branch,
    });
    expectError(result, /previous successful canary run/);
  }

  {
    // A different runner's artifacts on the same canary branch do not block
    // the first bootstrap for this isolated runner ID.
    const branch = "canary/hermes-exclusion-fix";
    const world = makeWorld({
      currentRuns: [130].map((id) => makeRun({ id, branch })),
      sourceRuns: [],
      currentArtifacts: {
        130: [makeArtifact({
          id: 1300,
          runId: 130,
          name: "linux-remote-workspace-other-runner-130-1",
        })],
      },
    });
    const result = await runSelector({
      world,
      allowEmptyInitial: "true",
      targetBranch: branch,
    });
    expectNoError(result);
    assert.deepEqual(result.candidates, []);
  }

  {
    // An incomplete Drive restore must not be discarded by an empty start.
    const result = await runSelector({
      world: makeWorld({ currentRuns: [], sourceRuns: [] }),
      allowEmptyInitial: "true",
      targetBranch: "canary/hermes-exclusion-fix",
      driveRestored: "true",
      driveRestoreIncomplete: "true",
    });
    expectError(result, /Drive restore/);
  }

  {
    // The bootstrap flag must not disturb normal selection once a canary
    // snapshot exists.
    const branch = "canary/hermes-exclusion-fix";
    const world = makeWorld({
      currentRuns: [130].map((id) => makeRun({ id, branch })),
      sourceRuns: [],
    });
    const result = await runSelector({
      world,
      allowEmptyInitial: "true",
      targetBranch: branch,
    });
    expectNoError(result);
    assert.deepEqual(result.candidates.map((item) => item.run_id), ["130"]);
  }

  process.stdout.write("Artifact selector regression tests passed.\n");
})().catch((error) => {
  process.stderr.write(String(error.stack || error) + "\n");
  process.exitCode = 1;
});

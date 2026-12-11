"use strict";

const DEFAULT_WORKFLOW_PATH = ".github/workflows/arch-remote.yml";

module.exports = async function selectPreviousRunnerArtifacts({ github, context, core, sourceGithub }) {
  const workflowPath = process.env.RUNNER_WORKFLOW_PATH || DEFAULT_WORKFLOW_PATH;
  const workflowId = workflowPath.split("/").pop();
  const mode = process.env.RESTORE_MODE;
  const runnerId = process.env.RUNNER_ID;
  const driveRestored = process.env.DRIVE_RESTORED === "true";
  const driveRestoreIncomplete = process.env.DRIVE_RESTORE_INCOMPLETE === "true";
  const driveRunId = Number(process.env.DRIVE_RESTORED_RUN_ID || 0);
  const allowEmptyInitial = process.env.ALLOW_EMPTY_INITIAL === "true";
  const targetBranch = String(process.env.TARGET_BRANCH || "");
  const currentRepository = context.repo.owner + "/" + context.repo.repo;
  const sourceRepository = process.env.SOURCE_REPOSITORY || currentRepository;
  const sourceApi = sourceRepository === currentRepository ? github : sourceGithub;

  function hasActionsApi(client) {
    return Boolean(
      client &&
        client.rest &&
        client.rest.actions &&
        typeof client.rest.actions.getWorkflowRun === "function" &&
        typeof client.rest.actions.listWorkflowRuns === "function" &&
        typeof client.rest.actions.listWorkflowRunArtifacts === "function"
    );
  }

  function isPermissionError(error) {
    return Boolean(error && (error.status === 401 || error.status === 403));
  }

  function describeSourceFailure(error) {
    const detail = error && error.message ? error.message : String(error);
    const status = error && error.status ? " (HTTP " + error.status + ")" : "";
    const tokenHint = sourceRepository === currentRepository
      ? "Verify the workflow token can read this repository."
      : "Verify SOURCE_REPO_TOKEN is valid and has Actions read access to the source repository.";
    return new Error(
      "Could not query configured source repository " + sourceRepository +
        ": " + detail + status + ". " + tokenHint +
        " Refusing to continue with an unverified restore source."
    );
  }

  if (sourceRepository !== currentRepository && !hasActionsApi(sourceApi)) {
    throw new Error(
      "A cross-repository restore source is configured, but no authenticated " +
        "source client was provided. Refusing to query the current repository " +
        "as a substitute."
    );
  }

  function clearSelection() {
    core.setOutput("candidates", "[]");
    for (const key of ["repository", "run_id", "artifact_id", "artifact_name",
      "artifact_created_at", "run_number", "run_attempt", "head_sha", "head_branch"]) {
      core.setOutput(key, "");
    }
  }

  function setCandidates(candidates) {
    const selected = candidates.slice(0, 3);
    core.setOutput("candidates", JSON.stringify(selected));
    if (selected.length) {
      const first = selected[0];
      for (const [key, value] of Object.entries({
        repository: first.repository, run_id: first.run_id, artifact_id: first.artifact_id,
        artifact_name: first.artifact_name, artifact_created_at: first.artifact_created_at,
        run_number: first.run_number, run_attempt: first.run_attempt,
        head_sha: first.head_sha, head_branch: first.head_branch
      })) core.setOutput(key, String(value || ""));
    } else clearSelection();
  }

  if (mode === "pinned" && driveRestored) {
    clearSelection();
    core.notice(driveRestoreIncomplete
      ? "Pinned mode: retaining successfully restored Drive components; artifact fallback is disabled."
      : "Google Drive snapshot is valid; keeping the restored Drive state.");
    return;
  }
  if (!["latest", "pinned", "pinned_then_latest"].includes(mode)) {
    throw new Error("Unsupported restore mode: " + mode);
  }
  if (allowEmptyInitial) {
    if (mode !== "latest") {
      throw new Error("Empty-initial restore is only supported with restore mode latest.");
    }
    if (!targetBranch.startsWith("canary/")) {
      throw new Error("Empty-initial restore is only supported on canary/* branches.");
    }
  }
  if (driveRestored && !driveRestoreIncomplete) {
    clearSelection();
    core.notice("Google Drive snapshot restored completely; no artifact restore is needed.");
    return;
  }

  const repositories = [
    { name: currentRepository, api: github },
    { name: sourceRepository, api: sourceApi }
  ].filter((item, index, all) => all.findIndex(other => other.name === item.name) === index);

  const candidates = [];
  const seenArtifacts = new Set();
  let listingFailure = null;
  let sawMatchingSnapshotRun = false;

  async function addPinned() {
    if (!["pinned", "pinned_then_latest"].includes(mode)) return;
    const [owner, repo] = sourceRepository.split("/");
    const runId = Number(process.env.SOURCE_RUN_ID);
    const runNumber = Number(process.env.SOURCE_RUN_NUMBER);
    const artifactId = Number(process.env.SOURCE_ARTIFACT_ID);
    try {
      const response = await sourceApi.rest.actions.getWorkflowRun({ owner, repo, run_id: runId });
      const run = response.data;
      if (Number(run.run_number) !== runNumber ||
          run.path !== process.env.SOURCE_WORKFLOW_PATH ||
          run.status !== "completed" || run.conclusion !== "success") {
        core.warning("Pinned recovery run is not a successful completed workflow run.");
        return;
      }
      const artifacts = await sourceApi.rest.actions.listWorkflowRunArtifacts({
        owner, repo, run_id: runId, per_page: 100
      });
      const artifact = artifacts.data.artifacts.find(item =>
        String(item.id) === String(artifactId) &&
        item.name === process.env.SOURCE_ARTIFACT_NAME && item.expired !== true
      );
      if (!artifact) {
        core.warning("Pinned recovery artifact is missing or expired.");
        return;
      }
      candidates.push({
        repository: sourceRepository, run_id: String(run.id), artifact_id: String(artifact.id),
        artifact_name: artifact.name, artifact_created_at: artifact.created_at,
        run_number: String(run.run_number), run_attempt: String(run.run_attempt || 1),
        head_sha: run.head_sha || "", head_branch: run.head_branch || "",
        selection_reason: "configured pinned recovery artifact"
      });
      seenArtifacts.add(String(artifact.id));
    } catch (error) {
      if (isPermissionError(error)) throw describeSourceFailure(error);
      core.warning("Could not validate pinned recovery artifact: " + (error.message || String(error)));
    }
  }

  async function addPredecessorArtifact() {
    const predecessorRunId = String(process.env.PREDECESSOR_RUN_ID || "");
    const predecessorArtifactId = String(process.env.PREDECESSOR_ARTIFACT_ID || "");
    const predecessorArtifactName = String(process.env.PREDECESSOR_ARTIFACT_NAME || "");
    if (mode === "pinned" || !/^\d+$/.test(predecessorRunId) ||
        !/^\d+$/.test(predecessorArtifactId) || !predecessorArtifactName) return;

    const [owner, repo] = currentRepository.split("/");
    try {
      const runResponse = await github.rest.actions.getWorkflowRun({
        owner, repo, run_id: Number(predecessorRunId)
      });
      const run = runResponse.data;
      const attempt = Number(run.run_attempt || 1);
      const expectedName = "linux-remote-workspace-" + runnerId + "-" +
        predecessorRunId + "-" + attempt;
      if (run.path !== workflowPath ||
          run.head_branch !== process.env.TARGET_BRANCH ||
          run.status !== "completed" ||
          run.conclusion !== "success" ||
          predecessorArtifactName !== expectedName) {
        core.warning("Predecessor artifact metadata does not match this runner workflow/branch or is not a successful completed run.");
        return;
      }
      const artifactResponse = await github.rest.actions.listWorkflowRunArtifacts({
        owner, repo, run_id: Number(predecessorRunId), per_page: 100
      });
      const artifact = artifactResponse.data.artifacts.find(item =>
        String(item.id) === predecessorArtifactId &&
        item.name === expectedName &&
        item.expired !== true
      );
      if (!artifact) {
        core.warning("The handoff predecessor artifact disappeared or expired before restore selection.");
        return;
      }
      candidates.push({
        repository: currentRepository,
        run_id: String(run.id),
        artifact_id: String(artifact.id),
        artifact_name: artifact.name,
        artifact_created_at: artifact.created_at,
        run_number: String(run.run_number),
        run_attempt: String(attempt),
        head_sha: run.head_sha || "",
        head_branch: run.head_branch || "",
        selection_reason: "predecessor artifact uploaded for handoff"
      });
      seenArtifacts.add(String(artifact.id));
      core.notice("Prioritizing uploaded predecessor artifact " + artifact.name +
        " before older completed snapshots.");
    } catch (error) {
      core.warning("Could not revalidate the uploaded predecessor artifact: " +
        (error.message || String(error)));
    }
  }

  await addPinned();
  await addPredecessorArtifact();

  if (mode !== "pinned") {
    const rolling = [];
    for (const entry of repositories) {
      const [owner, repo] = entry.name.split("/");
      let runs;
      try {
        runs = await entry.api.rest.actions.listWorkflowRuns({
          owner, repo, workflow_id: workflowId,
          branch: process.env.TARGET_BRANCH, status: "completed",
          sort: "created", direction: "desc", per_page: 100
        });
      } catch (error) {
        if (entry.name === sourceRepository && entry.name !== currentRepository) {
          throw describeSourceFailure(error);
        }
        listingFailure = listingFailure || error;
        core.warning("Could not list workflow runs in " + entry.name + ": " + (error.message || String(error)));
        continue;
      }
      for (const run of runs.data.workflow_runs) {
        if (String(run.id) === String(context.runId) ||
            run.path !== workflowPath ||
            (process.env.TARGET_BRANCH && run.head_branch &&
              run.head_branch !== process.env.TARGET_BRANCH) ||
            run.status !== "completed" || run.conclusion !== "success") continue;
        if (driveRestored && (Number(run.id) < driveRunId ||
            (Number(run.id) === driveRunId && !driveRestoreIncomplete))) continue;
        const attempt = Number(run.run_attempt || 1);
        const expectedName = "linux-remote-workspace-" + runnerId + "-" + run.id + "-" + attempt;
        let artifacts;
        try {
          artifacts = await entry.api.rest.actions.listWorkflowRunArtifacts({
            owner, repo, run_id: run.id, per_page: 100
          });
        } catch (error) {
          if (entry.name === sourceRepository && entry.name !== currentRepository) {
            throw describeSourceFailure(error);
          }
          listingFailure = listingFailure || error;
          core.warning("Could not list artifacts for " + entry.name + " run #" +
            run.run_number + ": " + (error.message || String(error)));
          continue;
        }
        const artifact = artifacts.data.artifacts.find(item =>
          item.name === expectedName
        );
        if (artifact) sawMatchingSnapshotRun = true;
        if (!artifact || artifact.expired === true || seenArtifacts.has(String(artifact.id))) continue;
        rolling.push({
          repository: entry.name, run_id: String(run.id), artifact_id: String(artifact.id),
          artifact_name: artifact.name, artifact_created_at: artifact.created_at,
          run_number: String(run.run_number), run_attempt: String(attempt),
          head_sha: run.head_sha || "", head_branch: run.head_branch || "",
          selection_reason: "newest successful artifact for runner " + runnerId
        });
        seenArtifacts.add(String(artifact.id));
      }
    }
    rolling.sort((a, b) =>
      Date.parse(b.artifact_created_at) - Date.parse(a.artifact_created_at) ||
      Number(b.run_id) - Number(a.run_id)
    );
    candidates.push(...rolling);
  }

  if (driveRestored && driveRestoreIncomplete) {
    // A same-run artifact is useful only to fill components omitted by Drive;
    // later successful snapshots are also valid recovery candidates.
    core.notice("Drive restore was partial; candidate artifacts will skip components already restored from the matching Drive run.");
  }

  if (mode === "pinned" && candidates.length > 1) candidates.splice(1);
  const selected = candidates.slice(0, 3);
  if (!selected.length && driveRestored && !driveRestoreIncomplete) {
    clearSelection();
    core.notice("No artifact candidate is needed; the Drive snapshot restored completely.");
    return;
  }
  if (!selected.length && allowEmptyInitial) {
    if (listingFailure) {
      throw new Error(
        "Refusing the empty-initial canary bootstrap after a snapshot listing failure: " +
          (listingFailure.message || String(listingFailure))
      );
    }
    if (sawMatchingSnapshotRun) {
      throw new Error(
        "Refusing the empty-initial canary bootstrap: a previous successful canary run " +
          "exists for " + runnerId + " but no usable snapshot artifact was found."
      );
    }
    if (driveRestored || driveRestoreIncomplete) {
      throw new Error(
        "Empty-initial restore cannot follow a Drive restore; refusing to discard restored state."
      );
    }
    clearSelection();
    core.notice(
      "No previous snapshot exists for " + runnerId +
        "; allowing the approved canary empty-initial bootstrap."
    );
    return;
  }
  if (!selected.length) {
    throw new Error("No eligible successful snapshot artifacts found for " + runnerId +
      "; refusing to start with an empty workspace.");
  }
  setCandidates(selected);
  core.notice("Selected " + selected.length + " eligible snapshot restore candidate(s): " +
    selected.map(item => item.repository + " run #" + item.run_number +
      " artifact " + item.artifact_name + " (" + item.selection_reason + ")").join("; "));
};

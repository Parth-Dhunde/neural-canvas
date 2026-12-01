// API outage vs browser offline vs worker outage vs real pipeline failure.
import assert from "node:assert/strict";
import { test } from "node:test";
import { explainError, safeDetail } from "@/lib/friendlyErrors";
import { connectivityNotice, workerOfflineNotice, type ConnectivityInput } from "@/lib/jobRecovery";
import type { Job, WorkerStatus } from "@/types";

const NOW = Date.parse("2026-12-01T12:00:00Z");
const online: WorkerStatus = {
  known: true,
  online: true,
  lastSeen: "2026-12-01T11:59:50Z",
  queuedJobs: 0,
  runningJobs: 1,
  checkedAt: null,
};
const offline: WorkerStatus = { ...online, online: false, lastSeen: "2026-12-01T11:40:00Z" };

const job = (status: Job["status"], cloud?: Partial<NonNullable<Job["cloud"]>>) =>
  ({
    id: "job_000042",
    status,
    cloud: cloud
      ? {
          waitingForWorker: false,
          workerDisconnects: 0,
          leaseExpiresAt: null,
          attempt: 1,
          ...cloud,
        }
      : undefined,
  }) as Pick<Job, "id" | "status" | "cloud">;

const notice = (overrides: Partial<ConnectivityInput>) =>
  connectivityNotice({
    job: job("running", { leaseExpiresAt: "2026-12-01T12:04:00Z" }),
    backendStatus: "connected",
    worker: online,
    cloudMode: true,
    now: NOW,
    ...overrides,
  });

test("a healthy running job shows no notice", () => {
  assert.equal(notice({}), null);
});

test("API unavailable during a job: not a failure, keeps the job, marks progress stale", () => {
  const n = notice({ backendStatus: "disconnected", lastConnectedAt: "2026-12-01T11:58:00Z" });
  assert.equal(n?.kind, "api-offline");
  assert.equal(n?.title, "The NeuralCanvas API cannot be reached");
  assert.match(n?.detail ?? "", /Last connected at .*Reconnecting automatically/);
  assert.match(n?.detail ?? "", /job_000042 keeps its place/);
  assert.match(n?.detail ?? "", /has not failed/);
  assert.equal(n?.stale, true);
});

test("API unavailable before submission: a notice without a job", () => {
  const n = notice({ job: null, backendStatus: "disconnected" });
  assert.equal(n?.kind, "api-offline");
  assert.equal(n?.stale, false);
  assert.doesNotMatch(n?.detail ?? "", /has not failed/);
});

test("the browser being offline is reported as such", () => {
  const n = notice({ backendStatus: "disconnected", offlineCause: "browser-offline" });
  assert.equal(n?.kind, "browser-offline");
  assert.equal(n?.title, "You are offline");
});

test("local mode names the local backend", () => {
  assert.equal(
    notice({ backendStatus: "disconnected", cloudMode: false })?.title,
    "The local backend cannot be reached",
  );
});

test("worker disconnects during execution: paused, not failed", () => {
  const n = notice({ worker: offline });
  assert.equal(n?.kind, "worker-not-responding");
  assert.equal(n?.title, "Paused — worker disconnected");
  assert.equal(n?.stale, true);
  // Also when the lease has run out even though the worker was seen recently.
  const lapsed = notice({ job: job("running", { leaseExpiresAt: "2026-12-01T11:59:00Z" }) });
  assert.equal(lapsed?.kind, "worker-not-responding");
});

test("job requeued after the worker vanished: waiting for the workstation", () => {
  const n = notice({ job: job("queued", { waitingForWorker: true, workerDisconnects: 1 }) });
  assert.equal(n?.kind, "waiting-for-worker");
  assert.match(n?.detail ?? "", /completed stages are kept/);
});

test("queued while the worker is offline; worker reconnects and the notice goes", () => {
  assert.equal(notice({ job: job("queued", {}), worker: offline })?.kind, "worker-offline-queued");
  assert.equal(notice({ job: job("queued", {}), worker: online }), null);
  // Unknown worker state (not checked yet) is not reported as offline.
  assert.equal(notice({ job: job("queued", {}), worker: { ...offline, known: false } }), null);
});

test("a real pipeline failure is not dressed up as a connectivity problem", () => {
  assert.equal(notice({ job: job("failed", {}) }), null);
  assert.equal(notice({ job: job("failed", {}), worker: offline }), null);
});

test("global worker banner only when work is waiting", () => {
  assert.equal(workerOfflineNotice(online, true), null);
  assert.equal(workerOfflineNotice({ ...offline, queuedJobs: 0, runningJobs: 0 }, true), null);
  assert.match(
    workerOfflineNotice({ ...offline, queuedJobs: 2, runningJobs: 0 }, true) ?? "",
    /2 jobs will wait in the queue.*API itself is online/,
  );
  assert.equal(workerOfflineNotice(offline, false), null);
});

// ---------------------------------------------------------------- friendly errors
test("pipeline errors get concise, actionable explanations", () => {
  const cases: [string, number | null, string][] = [
    ["This job has 3 photos; at least 6 are needed.", null, "Not enough photos"],
    [
      "COLMAP registered too few images for a reliable reconstruction: 2/9 eligible images (22%)",
      3,
      "Not enough matching photos",
    ],
    [
      "COLMAP failed to produce a valid camera reconstruction: no good initial image pair found.",
      3,
      "Not enough matching photos",
    ],
    ["Instant-NGP finished without producing snapshot.msgpack.", 4, "Training failed"],
    ["Instant-NGP mesh extraction failed.", 5, "Mesh generation failed"],
    ["Taubin smoothing produced non-finite vertex coordinates", 6, "Mesh cleanup failed"],
    ["GLB export failed: disk full", 7, "Export failed"],
    ["The worker stopped responding (lease expired).", null, "The workstation stopped responding"],
    ["The cloud storage quota is full. Delete jobs to free space.", null, "Cloud storage is full"],
    ["Owner authentication required.", null, "Not authorised"],
    [
      "The backend could not be reached, so the request did not complete.",
      null,
      "Connection problem",
    ],
    ["HEIC/HEIF photos are not supported.", null, "Unsupported photo format"],
    ["Something odd", 4, "Reconstruction failed"],
    ["Something odd", null, "Something went wrong"],
  ];
  for (const [message, stage, title] of cases) {
    assert.equal(explainError(message, stage).title, title, message);
  }
});

test("details shown in the UI never carry tokens, signed URLs or host paths", () => {
  const raw =
    "Bearer abc.def failed for nct_0123456789abcdefgh at https://s3.example.com/b/k?X-Amz-Signature=secret " +
    "reading /home/user/NeRF/jobs/job_1/x.ply";
  const safe = safeDetail(raw);
  assert.doesNotMatch(safe, /abc\.def|nct_0123|X-Amz-Signature|secret|\/home\/user/);
  assert.match(safe, /https:\/\/s3\.example\.com/);
  assert.equal(safeDetail("x".repeat(500)).length, 300);
});

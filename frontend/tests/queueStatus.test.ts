// GPU queue wording: positions, worker state, estimates and outages.
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  approximateRange,
  describeQueue,
  estimateText,
  mapQueueFromApi,
  nextQueuePollMs,
  type QueueInput,
} from "@/lib/queueStatus";
import type { Job } from "@/types";

const api = (overrides: Record<string, unknown> = {}) => ({
  job_id: "job_000042",
  status: "queued",
  in_queue: true,
  position: 3,
  ahead: 2,
  waiting: 4,
  gpu_busy: true,
  running_is_this_job: false,
  worker_online: true,
  worker_last_seen: "2026-12-02T10:00:00Z",
  estimate: {
    available: true,
    starting_soon: false,
    low_seconds: 1500,
    high_seconds: 3800,
    based_on: 6,
    approximate: true,
  },
  checked_at: "2026-12-02T10:00:05Z",
  poll_after_seconds: 10,
  ...overrides,
});
const job = (status: Job["status"] = "queued", cloud?: Partial<NonNullable<Job["cloud"]>>) =>
  ({
    id: "job_000042",
    status,
    cloud: {
      waitingForWorker: false,
      workerDisconnects: 0,
      leaseExpiresAt: null,
      attempt: 0,
      ...cloud,
    },
  }) as Pick<Job, "id" | "status" | "cloud">;
const describe = (overrides: Partial<QueueInput> = {}) =>
  describeQueue({
    job: job(),
    queue: mapQueueFromApi(api()),
    backendStatus: "connected",
    cloudMode: true,
    ...overrides,
  });

test("a queued job with others ahead: position, ahead, waiting, GPU and worker state", () => {
  const d = describe();
  assert.equal(d.headline, "You're #3 in the queue.");
  assert.equal(d.chip, "#3 in queue");
  assert.deepEqual(d.details, [
    "2 jobs are ahead of yours.",
    "4 jobs waiting in total.",
    "Another job is using the GPU right now.",
    "The GPU workstation is online.",
  ]);
  assert.match(
    d.estimate ?? "",
    /^Estimated wait: about 25 min–1 h \(approximate, based on 6 recent jobs; not a start time\)\.$/,
  );
});

test("first in line with a free GPU", () => {
  const d = describe({
    queue: mapQueueFromApi(
      api({
        position: 1,
        ahead: 0,
        waiting: 1,
        gpu_busy: false,
        estimate: {
          available: true,
          starting_soon: true,
          low_seconds: 0,
          high_seconds: 0,
          based_on: 3,
        },
      }),
    ),
  });
  assert.equal(d.headline, "You're #1 in the queue.");
  assert.equal(d.details[0], "No jobs are ahead of yours.");
  assert.equal(d.details[1], "1 job waiting in total.");
  assert.equal(d.details[2], "The GPU is free.");
  assert.equal(d.estimate, "Should start shortly (approximate).");
});

test("one job ahead uses the singular", () => {
  assert.equal(
    describe({ queue: mapQueueFromApi(api({ position: 2, ahead: 1 })) }).details[0],
    "1 job is ahead of yours.",
  );
});

test("worker offline: the job is safely waiting, no estimate is invented", () => {
  const d = describe({
    queue: mapQueueFromApi(
      api({ worker_online: false, estimate: { available: false, reason: "worker_offline" } }),
    ),
  });
  assert.equal(d.tone, "warning");
  assert.equal(d.chip, "#3 · worker offline");
  assert.match(d.details.join(" "), /safely waiting and starts automatically when it reconnects/);
  assert.match(d.estimate ?? "", /No wait estimate while the workstation is offline/);
});

test("worker reconnects: the next answer shows it online again", () => {
  const back = describe({ queue: mapQueueFromApi(api({ worker_online: true })) });
  assert.equal(back.tone, "waiting");
  assert.match(back.details.at(-1) ?? "", /online/);
});

test("not enough history: an honest message instead of a guess", () => {
  const text = estimateText(
    mapQueueFromApi(
      api({ estimate: { available: false, reason: "not_enough_history", based_on: 1 } }),
    ).estimate,
  );
  assert.equal(text, "No wait estimate yet: not enough completed jobs to base one on.");
});

test("a job requeued after its worker vanished says its stages are kept", () => {
  const d = describe({ job: job("queued", { waitingForWorker: true, workerDisconnects: 1 }) });
  assert.match(d.details[0], /completed stages are kept/);
});

test("browser offline, API offline and a real failure are told apart", () => {
  assert.equal(
    describe({ backendStatus: "disconnected", offlineCause: "browser-offline" }).chip,
    "You're offline",
  );
  const api_ = describe({ backendStatus: "disconnected" });
  assert.equal(api_.chip, "Reconnecting");
  assert.match(api_.details[0], /keeps its place/);
  const failed = describe({ job: job("failed") });
  assert.equal(failed.chip, "Failed");
  assert.equal(failed.tone, "danger");
});

test("running, completed and cancelled states, and local mode", () => {
  assert.equal(
    describe({
      job: job("running"),
      queue: mapQueueFromApi(
        api({ status: "running", in_queue: false, position: null, ahead: null }),
      ),
    }).chip,
    "Running",
  );
  assert.equal(
    describe({
      job: job("running"),
      queue: mapQueueFromApi(api({ status: "running", position: null, worker_online: false })),
    }).headline,
    "Paused — worker disconnected",
  );
  assert.equal(describe({ job: job("completed") }).chip, "Completed");
  assert.equal(describe({ job: job("cancelled") }).chip, "Cancelled");
  assert.equal(
    describe({ job: job("running"), cloudMode: false }).headline,
    "Running on this computer",
  );
  assert.equal(describe({ job: null }).chip, "No active job");
});

test("an answer about another job is never shown for this one", () => {
  const d = describe({ queue: mapQueueFromApi(api({ job_id: "job_000099" })) });
  assert.equal(d.headline, "Queued for the GPU workstation");
  assert.deepEqual(d.details, ["Checking the queue…"]);
});

test("clients reading the same server answer show the same thing", () => {
  const a = describe({ queue: mapQueueFromApi(api()) });
  const b = describe({ queue: mapQueueFromApi(JSON.parse(JSON.stringify(api()))) });
  assert.deepEqual(a, b);
});

test("ranges are rounded so they never look exact", () => {
  assert.equal(approximateRange(100, 400), "about 2–7 min");
  assert.equal(approximateRange(1500, 3800), "about 25 min–1 h");
  assert.equal(approximateRange(5400, 9000), "about 1.5–2.5 h");
  assert.equal(approximateRange(3600, 3600), "about 1 h");
});

test("polling follows the server's interval with jitter and bounds", () => {
  assert.equal(
    nextQueuePollMs(10, () => 0),
    8000,
  );
  assert.equal(
    nextQueuePollMs(10, () => 1),
    12000,
  );
  assert.equal(
    nextQueuePollMs(1, () => 0.5),
    5000,
  ); // never faster than every 5 s
  assert.equal(
    nextQueuePollMs(10_000, () => 0.5),
    300_000,
  );
});

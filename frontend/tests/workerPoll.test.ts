// Worker-status checks: no overlapping runs, no writes after disposal, no stale engine data.
import assert from "node:assert/strict";
import { test } from "node:test";
import { createWorkerPoll, type WorkerApi } from "@/lib/workerPoll";
import type { SystemEnginesResponse, SystemHealthSummary, WorkerStatus } from "@/types";

const READY = {
  workspace: { found: true, ready: true },
  instant_ngp: { installed: true, compiled: true, python_bindings: true, ready: true },
  backend: { ready: true },
} as unknown as SystemEnginesResponse;
const ONLINE: WorkerApi = {
  online: true,
  state: "online",
  last_seen: "2026-12-02T10:00:00Z",
  queued_jobs: 0,
  running_jobs: 0,
};
const OFFLINE: WorkerApi = { ...ONLINE, online: false, state: "offline" };
const WAITING_SYSTEM: SystemHealthSummary = {
  workspace: "ready",
  instantNgp: "waiting",
  backend: "ready",
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** A fake store plus controllable API answers. */
function harness(initial: Partial<WorkerStatus> = {}) {
  const state = {
    worker: {
      known: true,
      online: false,
      state: "offline",
      message: null,
      hardware: null,
      lastSeen: null,
      queuedJobs: 0,
      runningJobs: 0,
      checkedAt: null,
      ...initial,
    } as WorkerStatus,
    system: WAITING_SYSTEM as SystemHealthSummary | undefined,
  };
  const workerAnswers: ReturnType<typeof deferred<WorkerApi>>[] = [];
  const engineAnswers: ReturnType<typeof deferred<SystemEnginesResponse | null>>[] = [];
  const calls = { worker: 0, engines: 0, setSystem: 0 };
  const poll = createWorkerPoll({
    fetchWorker: () => {
      calls.worker += 1;
      const d = deferred<WorkerApi>();
      workerAnswers.push(d);
      return d.promise;
    },
    fetchEngines: () => {
      calls.engines += 1;
      const d = deferred<SystemEnginesResponse | null>();
      engineAnswers.push(d);
      return d.promise;
    },
    getWorker: () => state.worker,
    getSystem: () => state.system,
    setWorker: (w) => {
      state.worker = w;
    },
    setSystem: (s) => {
      calls.setSystem += 1;
      state.system = s;
    },
    now: () => "2026-12-02T10:00:30Z",
  });
  const tick = () => new Promise((r) => setImmediate(r));
  return { state, poll, workerAnswers, engineAnswers, calls, tick };
}

test("overlapping checks share one run: one worker request, one engine refresh", async () => {
  const h = harness();
  const first = h.poll.check();
  const second = h.poll.check(); // e.g. the tab became visible mid-check
  assert.equal(first, second);
  assert.equal(h.poll.inFlight, true);
  h.workerAnswers[0].resolve(ONLINE);
  await h.tick();
  assert.equal(h.poll.check(), first, "still the same run while the engine refresh is pending");
  h.engineAnswers[0].resolve(READY);
  await Promise.all([first, second]);
  assert.deepEqual(h.calls, { worker: 1, engines: 1, setSystem: 1 });
  assert.equal(h.state.system?.instantNgp, "ready");
  assert.equal(h.poll.inFlight, false);
  const next = h.poll.check(); // the next scheduled check is a fresh run
  assert.notEqual(next, first);
  assert.equal(h.calls.worker, 2);
  h.workerAnswers[1].resolve(ONLINE);
  await next;
  assert.equal(h.calls.engines, 1, "no second engine refresh once real data is shown");
});

test("disposal (API lost) during the worker request: nothing is written", async () => {
  const h = harness();
  const run = h.poll.check();
  h.poll.dispose();
  h.workerAnswers[0].resolve(ONLINE);
  await run;
  assert.equal(h.state.worker.online, false);
  assert.equal(h.calls.engines, 0);
  await h.poll.check();
  assert.equal(h.calls.worker, 1, "a disposed poll never starts another request");
});

test("disposal during the engine refresh: the late Ready answer is dropped", async () => {
  const h = harness();
  const run = h.poll.check();
  h.workerAnswers[0].resolve(ONLINE);
  await h.tick();
  assert.equal(h.calls.engines, 1);
  h.poll.dispose();
  h.engineAnswers[0].resolve(READY);
  await run;
  assert.equal(h.calls.setSystem, 0);
  assert.equal(h.state.system?.instantNgp, "waiting");
});

test("workstation goes offline before the engine answer arrives: stale Ready is not stored", async () => {
  const h = harness();
  const run = h.poll.check();
  h.workerAnswers[0].resolve(ONLINE);
  await h.tick();
  // Newer state arrives from elsewhere while the engine request is still pending.
  h.state.worker = { ...h.state.worker, online: false, state: "offline" };
  h.engineAnswers[0].resolve(READY);
  await run;
  assert.equal(h.calls.setSystem, 0);
  assert.equal(h.state.system?.instantNgp, "waiting");
});

test("reconnection: a new poll after disposal refreshes the engines again", async () => {
  const old = harness();
  const pending = old.poll.check();
  old.poll.dispose(); // API dropped
  old.workerAnswers[0].resolve(ONLINE);
  await pending;

  const h = harness({ known: false }); // the API is back: a fresh effect, worker unknown
  const run = h.poll.check();
  h.workerAnswers[0].resolve(ONLINE);
  await h.tick();
  h.engineAnswers[0].resolve(READY);
  await run;
  assert.equal(h.state.system?.instantNgp, "ready");
  assert.equal(old.calls.setSystem, 0);
});

test("errors keep the last state and free the poll for the next check", async () => {
  const h = harness();
  const run = h.poll.check();
  h.workerAnswers[0].reject(new Error("502"));
  await run; // never rejects
  assert.equal(h.poll.inFlight, false);
  assert.equal(h.state.worker.state, "offline");
  const next = h.poll.check();
  h.workerAnswers[1].resolve(OFFLINE);
  await next;
  assert.equal(h.calls.engines, 0, "no engine refresh while the workstation is offline");
});

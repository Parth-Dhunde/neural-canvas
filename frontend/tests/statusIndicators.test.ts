// API vs GPU workstation indicators, and hardware rows that never invent values.
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  apiIndicator,
  hardwareView,
  telemetryValue,
  workerIndicator,
  type HardwareInput,
} from "@/lib/statusIndicators";
import { INITIAL_HARDWARE } from "@/lib/initialState/hardware";
import type { WorkerStatus } from "@/types";

const HW = {
  status: "CPU 7% · GPU 0%",
  gpu: "NVIDIA GeForce RTX 2050",
  driver: "610.43.02",
  cuda: "13.3",
  memory: "5.8/15.4 GB RAM",
  temperature: null,
};
const worker = (overrides: Partial<WorkerStatus> = {}): WorkerStatus => ({
  known: true,
  online: true,
  state: "online",
  message: null,
  hardware: HW,
  lastSeen: "2026-12-02T10:00:00Z",
  queuedJobs: 0,
  runningJobs: 0,
  checkedAt: null,
  ...overrides,
});
const offline = worker({ online: false, state: "offline", hardware: null });
const view = (overrides: Partial<HardwareInput> = {}) =>
  hardwareView({
    cloudMode: true,
    apiStatus: "connected",
    localHardware: INITIAL_HARDWARE,
    worker: worker(),
    ...overrides,
  });
const row = (v: ReturnType<typeof view>, key: string) => v.rows.find((r) => r.key === key)!;

// ---------------------------------------------------------------- API
test("API: green only after a successful health check, amber while connecting, red when down", () => {
  assert.deepEqual(
    [
      apiIndicator({ status: "connected" }, true).tone,
      apiIndicator({ status: "connected" }, true).label,
    ],
    ["ok", "API connected"],
  );
  const initial = apiIndicator({ status: "connecting", lastConnectedAt: null }, true);
  assert.deepEqual([initial.tone, initial.label], ["pending", "Connecting…"]); // initial load
  const retry = apiIndicator(
    { status: "connecting", lastConnectedAt: "2026-12-02T10:00:00Z" },
    true,
  );
  assert.deepEqual([retry.tone, retry.label], ["pending", "Reconnecting…"]); // transient error / timeout
  const down = apiIndicator({ status: "disconnected", offlineCause: "backend-unreachable" }, true);
  assert.deepEqual([down.tone, down.label], ["error", "API disconnected"]);
  const noNet = apiIndicator({ status: "disconnected", offlineCause: "browser-offline" }, true);
  assert.deepEqual([noNet.tone, noNet.label], ["error", "You're offline"]);
  assert.equal(apiIndicator({ status: "connected" }, false).label, "Backend connected"); // local mode
  for (const i of [initial, down, noNet]) assert.ok(i.short && i.detail); // never colour alone
});

// ---------------------------------------------------------------- worker
test("worker: online, waiting, offline and error are separate from the API state", () => {
  assert.deepEqual(
    [
      workerIndicator(worker(), "connected", true)!.tone,
      workerIndicator(worker(), "connected", true)!.label,
    ],
    ["ok", "Worker online"],
  );
  const away = workerIndicator(offline, "connected", true)!;
  assert.deepEqual([away.tone, away.label], ["pending", "Waiting for workstation"]);
  const busy = workerIndicator(
    worker({ state: "waiting", message: "A local job is using the GPU." }),
    "connected",
    true,
  )!;
  assert.deepEqual(
    [busy.tone, busy.label, busy.detail],
    ["pending", "Workstation busy", "A local job is using the GPU."],
  );
  const broken = workerIndicator(
    worker({ state: "error", message: "Less than 10 GB free" }),
    "connected",
    true,
  )!;
  assert.deepEqual(
    [broken.tone, broken.label, broken.detail],
    ["error", "Worker error", "Less than 10 GB free"],
  );
  // An offline worker never turns the API red.
  assert.equal(apiIndicator({ status: "connected" }, true).tone, "ok");
});

test("worker: unknown while the API is down, checking before the first answer, absent in local mode", () => {
  assert.deepEqual(
    [
      workerIndicator(worker(), "disconnected", true)!.tone,
      workerIndicator(worker(), "disconnected", true)!.label,
    ],
    ["neutral", "Workstation unknown"],
  );
  assert.equal(
    workerIndicator(worker({ known: false }), "connected", true)!.label,
    "Checking workstation…",
  );
  assert.equal(workerIndicator(worker(), "connected", false), null);
});

// ---------------------------------------------------------------- hardware
test("hardware: real values when the worker reports them, missing fields marked as such", () => {
  const v = view({ lastSeenLabel: "10:00:00" });
  assert.equal(row(v, "gpu").value, "NVIDIA GeForce RTX 2050");
  assert.equal(row(v, "gpu").kind, "value");
  assert.deepEqual(
    [row(v, "temperature").value, row(v, "temperature").kind],
    ["Not reported", "muted"],
  );
  assert.equal(v.summary.memory, "5.8/15.4 GB RAM");
  assert.match(v.note, /Reported by the GPU workstation · last report 10:00:00/);
});

test("hardware: worker offline shows waiting / unavailable, never old or invented values", () => {
  const v = view({ worker: { ...offline, hardware: HW } }); // stale data in the store is ignored
  assert.equal(row(v, "gpu").value, "Waiting for workstation");
  assert.equal(row(v, "status").value, "Workstation offline");
  for (const key of ["driver", "cuda", "memory", "temperature"])
    assert.equal(row(v, key).value, "Unavailable");
  assert.ok(v.rows.every((r) => r.kind === "muted"));
  assert.match(v.note, /appear automatically when the GPU workstation reconnects/);
});

test("hardware: API disconnected or connecting", () => {
  const down = view({ apiStatus: "disconnected" });
  assert.ok(down.rows.every((r) => r.value === "Unavailable" && r.kind === "muted"));
  assert.match(down.note, /not connected right now/);
  assert.ok(view({ apiStatus: "connecting" }).rows.every((r) => r.value === "Connecting…"));
});

test("hardware: worker error and busy states, and a worker that has not reported hardware", () => {
  const err = view({ worker: worker({ state: "error", message: "Less than 10 GB free" }) });
  assert.equal(row(err, "status").value, "Worker error: Less than 10 GB free");
  assert.equal(row(err, "gpu").value, "NVIDIA GeForce RTX 2050"); // still real data
  assert.equal(
    row(view({ worker: worker({ state: "waiting", message: "Local job running" }) }), "status")
      .value,
    "Local job running",
  );
  const none = view({ worker: worker({ hardware: null }) });
  assert.ok(none.rows.every((r) => r.value === "Not reported"));
  assert.match(none.note, /has not reported its hardware yet/);
});

test("hardware: recovery — the next report replaces the waiting messages", () => {
  const before = view({ worker: offline });
  const after = view({ worker: worker() });
  assert.equal(row(before, "driver").value, "Unavailable");
  assert.equal(row(after, "driver").value, "610.43.02");
});

test("local mode: live /api/hardware values; the initial N/A placeholders are not telemetry", () => {
  const local = view({
    cloudMode: false,
    localHardware: { ...INITIAL_HARDWARE, gpu: "RTX 2050 · 3%" },
  });
  assert.equal(row(local, "gpu").value, "RTX 2050 · 3%");
  assert.equal(row(local, "driver").value, "Not reported");
  assert.equal(telemetryValue("N/A"), null);
  assert.equal(telemetryValue("  "), null);
  assert.equal(telemetryValue(undefined), null);
  assert.equal(telemetryValue("13.3"), "13.3");
});

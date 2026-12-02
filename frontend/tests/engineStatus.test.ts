// Cloud engine readiness: "waiting" until the workstation reports, refreshed on reconnect.
import assert from "node:assert/strict";
import { test } from "node:test";
import { effectiveSystemHealth, shouldRefreshEngines } from "@/lib/statusIndicators";
import { isWorkstationFallback, mapSystemHealth } from "@/services/system";
import type { SystemEnginesResponse, WorkerStatus } from "@/types";

// Shape of app/cloud/views.py offline_engines(): nothing installed, nulls for unknown fields.
const FALLBACK = {
  instant_ngp: {
    installed: false,
    compiled: null,
    python_bindings: null,
    ready: false,
    message: "No GPU worker has connected recently.",
  },
  workspace: { found: true, ready: true },
  backend: { ready: true },
} as unknown as SystemEnginesResponse;
// A real worker report always carries booleans.
const READY = {
  instant_ngp: { installed: true, compiled: true, python_bindings: true, ready: true },
  workspace: { found: true, ready: true },
  backend: { ready: true },
} as unknown as SystemEnginesResponse;
const NOT_BUILT = {
  instant_ngp: { installed: false, compiled: false, python_bindings: false, ready: false },
  workspace: { found: true, ready: true },
  backend: { ready: true },
} as unknown as SystemEnginesResponse;

const worker = (overrides: Partial<WorkerStatus> = {}): WorkerStatus => ({
  known: true,
  online: true,
  state: "online",
  message: null,
  hardware: null,
  lastSeen: "2026-12-02T10:00:00Z",
  queuedJobs: 0,
  runningJobs: 0,
  checkedAt: null,
  ...overrides,
});
const unknown = worker({ known: false, online: false, state: undefined });
const offline = worker({ online: false, state: "offline" });
const cloud = (payload: SystemEnginesResponse) =>
  mapSystemHealth(payload, true, { cloudMode: true });
const shown = (payload: SystemEnginesResponse, w: WorkerStatus, api = "connected" as const) =>
  effectiveSystemHealth(cloud(payload), w, api, true)!.instantNgp;

test("fallback is recognised only by its null fields", () => {
  assert.equal(isWorkstationFallback(FALLBACK), true);
  assert.equal(isWorkstationFallback(READY), false);
  assert.equal(isWorkstationFallback(NOT_BUILT), false); // a real 'not built' report stays missing
  assert.equal(isWorkstationFallback(null), false);
  assert.equal(cloud(FALLBACK).instantNgp, "waiting");
  assert.equal(cloud(NOT_BUILT).instantNgp, "missing");
});

test("initial load with the workstation offline: waiting, not missing, and no refresh", () => {
  assert.equal(shown(FALLBACK, unknown), "waiting");
  assert.equal(shown(FALLBACK, offline), "waiting");
  assert.equal(shouldRefreshEngines(unknown, offline, cloud(FALLBACK)), false);
  assert.equal(shouldRefreshEngines(offline, offline, cloud(FALLBACK)), false); // no extra polling
});

test("workstation connects after page load: one refresh, Instant-NGP goes Waiting → Ready", () => {
  let system = cloud(FALLBACK);
  assert.equal(effectiveSystemHealth(system, offline, "connected", true)!.instantNgp, "waiting");
  assert.equal(shouldRefreshEngines(offline, worker(), system), true);
  system = cloud(READY); // result of the single /api/system/engines refresh
  assert.equal(effectiveSystemHealth(system, worker(), "connected", true)!.instantNgp, "ready");
  assert.equal(shouldRefreshEngines(worker(), worker(), system), false); // later polls: nothing
  // Busy or erroring workstations are reporting too.
  assert.equal(shouldRefreshEngines(offline, worker({ state: "waiting" }), cloud(FALLBACK)), true);
  assert.equal(shouldRefreshEngines(offline, worker({ state: "error" }), cloud(FALLBACK)), true);
});

test("first poll after page load: refresh only if engines are still the fallback", () => {
  assert.equal(shouldRefreshEngines(unknown, worker(), cloud(FALLBACK)), true);
  assert.equal(shouldRefreshEngines(unknown, worker(), cloud(READY)), false); // no duplicate
  assert.equal(shouldRefreshEngines(unknown, worker(), undefined), true);
});

test("workstation disconnects again: ready is not kept as stale, it waits", () => {
  const system = cloud(READY);
  assert.equal(effectiveSystemHealth(system, offline, "connected", true)!.instantNgp, "waiting");
  assert.equal(shouldRefreshEngines(worker(), offline, system), false);
  // and comes back: refreshed again
  assert.equal(shouldRefreshEngines(offline, worker(), system), true);
});

test("API outage and recovery: everything disconnected, then real readiness again", () => {
  const down = effectiveSystemHealth(cloud(READY), unknown, "disconnected", true)!;
  assert.deepEqual(down, {
    workspace: "disconnected",
    instantNgp: "disconnected",
    backend: "disconnected",
  });
  assert.equal(
    effectiveSystemHealth(cloud(READY), worker(), "connecting", true)!.instantNgp,
    "disconnected",
  );
  // Reconnect reloaded real engines → the first worker poll does not fetch them again.
  assert.equal(shouldRefreshEngines(unknown, worker(), cloud(READY)), false);
  assert.equal(shown(READY, worker()), "ready");
  // Reconnect happened while the workstation was away → fallback → refresh when it reports.
  assert.equal(shouldRefreshEngines(unknown, worker(), cloud(FALLBACK)), true);
});

test("local mode is unaffected", () => {
  const local = mapSystemHealth(FALLBACK, true); // no cloudMode: old mapping
  assert.equal(local.instantNgp, "missing");
  assert.equal(mapSystemHealth(READY, true).instantNgp, "ready");
  assert.equal(effectiveSystemHealth(local, unknown, "connected", false), local);
  assert.equal(effectiveSystemHealth(local, unknown, "disconnected", false), local);
  assert.equal(effectiveSystemHealth(undefined, worker(), "connected", false), undefined);
});

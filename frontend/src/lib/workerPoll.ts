// One worker-status check (and, when the workstation has just come back, one engine refresh),
// with no overlapping runs and no late writes. Dependencies are injected so it is unit-tested
// with node --test; useWorkerStatus (hooks/useBackendRules.ts) owns the timer and the store.

import { shouldRefreshEngines, workerReporting } from "@/lib/statusIndicators";
import { mapSystemHealth } from "@/services/system";
import type { SystemEnginesResponse, SystemHealthSummary, WorkerStatus } from "@/types";

/** GET /api/cloud/worker */
export interface WorkerApi {
  online: boolean;
  state?: "online" | "waiting" | "offline" | "error";
  message?: string | null;
  hardware?: Record<string, string | null> | null;
  last_seen: string | null;
  queued_jobs: number;
  running_jobs: number;
}

export interface WorkerPollDeps {
  fetchWorker: () => Promise<WorkerApi>;
  fetchEngines: () => Promise<SystemEnginesResponse | null>;
  getWorker: () => WorkerStatus;
  getSystem: () => SystemHealthSummary | undefined;
  setWorker: (worker: WorkerStatus) => void;
  setSystem: (system: SystemHealthSummary) => void;
  now?: () => string;
}

export interface WorkerPoll {
  /** Runs one check; while one is in flight, returns that run instead of starting another. */
  check: () => Promise<void>;
  /** After this, nothing in flight writes to the store. */
  dispose: () => void;
  readonly inFlight: boolean;
}

export function workerStatusFromApi(data: WorkerApi, checkedAt: string): WorkerStatus {
  return {
    known: true,
    online: Boolean(data.online),
    state: data.state ?? (data.online ? "online" : "offline"),
    message: data.message ?? null,
    hardware: data.online ? (data.hardware ?? null) : null,
    lastSeen: data.last_seen ?? null,
    queuedJobs: data.queued_jobs ?? 0,
    runningJobs: data.running_jobs ?? 0,
    checkedAt,
  };
}

export function createWorkerPoll(deps: WorkerPollDeps): WorkerPoll {
  let disposed = false;
  let current: Promise<void> | null = null;
  const now = deps.now ?? (() => new Date().toISOString());

  const run = async () => {
    const data = await deps.fetchWorker();
    if (disposed) return;
    const previous = deps.getWorker();
    const next = workerStatusFromApi(data, now());
    deps.setWorker(next);
    // The workstation came back (or reported for the first time): its engine readiness is now
    // in the API, so replace the "waiting" / fallback view once. No extra polling.
    if (!shouldRefreshEngines(previous, next, deps.getSystem())) return;
    const engines = await deps.fetchEngines();
    // Drop the answer if the poll was torn down (API lost, URL changed, unmounted) or the
    // workstation is no longer reporting by the time it arrives: it would describe the past.
    if (disposed || !engines || !workerReporting(deps.getWorker())) return;
    deps.setSystem(mapSystemHealth(engines, true, { cloudMode: true }));
  };

  return {
    check() {
      if (disposed) return Promise.resolve();
      if (!current) {
        current = run()
          .catch(() => {
            // An older API without the route, or a transient error: keep the last known state.
          })
          .finally(() => {
            current = null;
          });
      }
      return current;
    },
    dispose() {
      disposed = true;
    },
    get inFlight() {
      return current !== null;
    },
  };
}

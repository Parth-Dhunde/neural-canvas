// Backend availability state machine. Runtime-import free so it can run under node --test.
//
// A single failed health check never marks the backend offline: the indicator switches to
// "checking" and retries quickly; only `failuresBeforeOffline` consecutive failures confirm
// that the backend is offline. One success always restores "connected".
//
// While offline, checks back off exponentially with jitter (each wait is between half and all of
// the current interval), so many open tabs do not retry in step and the API is not flooded.

export type HealthPhase = "checking" | "connected" | "disconnected";

export interface HealthTracker {
  phase: HealthPhase;
  consecutiveFailures: number;
}

export const HEALTH_TIMING = {
  /** Recheck interval while connected. */
  connectedIntervalMs: 15_000,
  /** Quick retry after a failure, before offline is confirmed. */
  retryIntervalMs: 2_500,
  /** First recheck interval once offline; doubles up to the maximum, with jitter. */
  offlineIntervalMs: 5_000,
  offlineMaxIntervalMs: 60_000,
  /** Consecutive failures needed to confirm the backend is offline. */
  failuresBeforeOffline: 3,
  /** Per-request timeout for GET /health. */
  requestTimeoutMs: 5_000,
} as const;

export function initialHealthTracker(): HealthTracker {
  return { phase: "checking", consecutiveFailures: 0 };
}

export function recordHealthResult(
  tracker: HealthTracker,
  ok: boolean,
  timing: typeof HEALTH_TIMING = HEALTH_TIMING,
): HealthTracker {
  if (ok) return { phase: "connected", consecutiveFailures: 0 };
  const consecutiveFailures = tracker.consecutiveFailures + 1;
  const phase: HealthPhase =
    tracker.phase === "disconnected" || consecutiveFailures >= timing.failuresBeforeOffline
      ? "disconnected"
      : "checking";
  return { phase, consecutiveFailures };
}

/** Ceiling of the next offline wait, before jitter. */
export function offlineCeilingMs(
  tracker: HealthTracker,
  timing: typeof HEALTH_TIMING = HEALTH_TIMING,
): number {
  const extra = Math.max(0, tracker.consecutiveFailures - timing.failuresBeforeOffline);
  return Math.min(timing.offlineIntervalMs * 2 ** Math.min(extra, 20), timing.offlineMaxIntervalMs);
}

/** Delay before the next health check. `random` is injectable for tests. */
export function nextHealthDelayMs(
  tracker: HealthTracker,
  timing: typeof HEALTH_TIMING = HEALTH_TIMING,
  random: () => number = Math.random,
): number {
  if (tracker.phase === "connected") return timing.connectedIntervalMs;
  if (tracker.phase === "checking") return timing.retryIntervalMs;
  const ceiling = offlineCeilingMs(tracker, timing);
  return Math.round(ceiling / 2 + random() * (ceiling / 2));
}

/** Why requests are failing, as far as the browser can tell. */
export type OfflineCause = "browser-offline" | "backend-unreachable";

export function offlineCause(navigatorOnline: boolean | undefined): OfflineCause {
  return navigatorOnline === false ? "browser-offline" : "backend-unreachable";
}

// What to tell the user about a job when something between the browser and the GPU is down.
// Runtime-import free (pure) so it is unit-tested with node --test.
//
// Four different situations, never presented as a pipeline failure:
//   1. the browser is offline;
//   2. the NeuralCanvas API (Render in cloud mode, the local backend otherwise) is unreachable;
//   3. the GPU workstation's worker is offline while the job waits in the queue;
//   4. the worker stopped responding while running the job (its lease is running out, or the
//      API already gave the job back to the queue).
// A real pipeline error is a failed job with an error message; see friendlyErrors.ts.

import type { BackendConnectionStatus, Job, WorkerStatus } from "@/types";

export type ConnectivityKind =
  | "browser-offline"
  | "api-offline"
  | "worker-offline-queued"
  | "waiting-for-worker"
  | "worker-not-responding";

export interface ConnectivityNotice {
  kind: ConnectivityKind;
  title: string;
  detail: string;
  /** Shown next to the progress: the visible stage state is not live. */
  stale: boolean;
}

export interface ConnectivityInput {
  job: Pick<Job, "id" | "status" | "cloud"> | null;
  backendStatus: BackendConnectionStatus;
  offlineCause?: "browser-offline" | "backend-unreachable" | null;
  lastConnectedAt?: string | null;
  worker: WorkerStatus;
  cloudMode: boolean;
  now?: number;
}

/** "14:05:09" in the viewer's locale, or null. Client-only data, so no hydration concern. */
export function clockTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

const ACTIVE = new Set(["queued", "running", "paused"]);

export function connectivityNotice(input: ConnectivityInput): ConnectivityNotice | null {
  const { job, backendStatus, offlineCause, lastConnectedAt, worker, cloudMode } = input;
  const now = input.now ?? Date.now();
  const since = clockTime(lastConnectedAt);
  const active = job ? ACTIVE.has(job.status) : false;

  if (backendStatus === "disconnected") {
    const progress = job
      ? ` ${job.id} keeps its place${since ? `; the progress shown is from ${since}` : ""} and is not live.`
      : "";
    const outcome = active
      ? " The job has not failed: its real state appears as soon as the connection is back."
      : "";
    if (offlineCause === "browser-offline") {
      return {
        kind: "browser-offline",
        title: "You are offline",
        detail: `This device has lost its internet connection.${progress}${outcome}`,
        stale: Boolean(job),
      };
    }
    return {
      kind: "api-offline",
      title: cloudMode
        ? "The NeuralCanvas API cannot be reached"
        : "The local backend cannot be reached",
      detail: `${since ? `Last connected at ${since}. ` : ""}Reconnecting automatically.${progress}${outcome}`,
      stale: Boolean(job),
    };
  }

  if (!cloudMode || !job || backendStatus !== "connected") return null;

  if (job.status === "queued" && job.cloud?.waitingForWorker) {
    return {
      kind: "waiting-for-worker",
      title: "Waiting for the workstation",
      detail:
        "The GPU worker stopped responding while this job was running. Its completed stages are " +
        "kept, and the job continues automatically when the worker reconnects.",
      stale: false,
    };
  }

  const workerOffline = worker.known && !worker.online;
  const lastSeen = clockTime(worker.lastSeen);
  if (job.status === "queued" && workerOffline) {
    return {
      kind: "worker-offline-queued",
      title: "Queued — workstation offline",
      detail:
        "Jobs wait in the queue until the GPU workstation is online, then start automatically. " +
        "Nothing is lost while it is offline.",
      stale: false,
    };
  }

  if (job.status === "running") {
    const leaseEnds = job.cloud?.leaseExpiresAt ? Date.parse(job.cloud.leaseExpiresAt) : NaN;
    const leaseRunOut = Number.isFinite(leaseEnds) && leaseEnds < now;
    if (workerOffline || leaseRunOut) {
      return {
        kind: "worker-not-responding",
        title: "Paused — worker disconnected",
        detail:
          `No contact from the GPU workstation${lastSeen ? ` since ${lastSeen}` : ""}. If it ` +
          "reconnects soon the job carries on; otherwise it returns to the queue and resumes from " +
          "its completed stages. The progress shown is the last reported.",
        stale: true,
      };
    }
  }
  return null;
}

/** Cloud mode, no particular job: the workstation is offline while work is waiting. */
export function workerOfflineNotice(worker: WorkerStatus, cloudMode: boolean): string | null {
  if (!cloudMode || !worker.known || worker.online) return null;
  if (worker.queuedJobs + worker.runningJobs === 0) return null;
  const lastSeen = clockTime(worker.lastSeen);
  const waiting = worker.queuedJobs + worker.runningJobs;
  return (
    `The GPU workstation is offline${lastSeen ? ` (last seen ${lastSeen})` : ""}. ` +
    `${waiting} job${waiting === 1 ? "" : "s"} will wait in the queue and start automatically ` +
    "when it reconnects. The NeuralCanvas API itself is online."
  );
}

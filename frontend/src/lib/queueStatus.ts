// Wording for the GPU queue: the header indicator and the dashboard queue panel.
// Runtime-import free (pure) so it is unit-tested with node --test. The numbers come from the
// cloud API, which computes them with the same rules the worker uses to pick the next job.

import type { BackendConnectionStatus, Job, JobQueue, JobStatus, QueueEstimate } from "@/types";

export type QueueTone = "idle" | "active" | "waiting" | "warning" | "danger" | "success";

export interface QueueDisplay {
  /** Few words for the header chip, e.g. "#3 in queue" or "Running". */
  chip: string;
  tone: QueueTone;
  headline: string;
  details: string[];
  /** "About 20–45 min (approximate)", or an honest reason there is no estimate. */
  estimate: string | null;
}

export interface QueueInput {
  job: Pick<Job, "id" | "status" | "cloud"> | null;
  queue: JobQueue | null;
  backendStatus: BackendConnectionStatus;
  offlineCause?: "browser-offline" | "backend-unreachable" | null;
  cloudMode: boolean;
}

/** Map the API's snake_case response. */
export function mapQueueFromApi(api: Record<string, unknown>): JobQueue {
  const e = api.estimate as Record<string, unknown> | null | undefined;
  const estimate: QueueEstimate | null = !e
    ? null
    : e.available
      ? {
          available: true,
          startingSoon: Boolean(e.starting_soon),
          lowSeconds: Number(e.low_seconds ?? 0),
          highSeconds: Number(e.high_seconds ?? 0),
          basedOn: Number(e.based_on ?? 0),
        }
      : {
          available: false,
          reason: String(e.reason ?? "unknown"),
          basedOn: typeof e.based_on === "number" ? e.based_on : undefined,
        };
  return {
    jobId: String(api.job_id),
    status: api.status as JobStatus,
    inQueue: Boolean(api.in_queue),
    position: typeof api.position === "number" ? api.position : null,
    ahead: typeof api.ahead === "number" ? api.ahead : null,
    waiting: Number(api.waiting ?? 0),
    gpuBusy: Boolean(api.gpu_busy),
    runningIsThisJob: Boolean(api.running_is_this_job),
    workerOnline: Boolean(api.worker_online),
    workerLastSeen: (api.worker_last_seen as string | null) ?? null,
    estimate,
    checkedAt: String(api.checked_at ?? ""),
    pollAfterSeconds: Number(api.poll_after_seconds ?? 30),
  };
}

/** "about 20–45 min" style ranges, rounded so they never look precise. */
export function approximateRange(lowSeconds: number, highSeconds: number): string {
  const round = (seconds: number) => {
    const minutes = seconds / 60;
    if (minutes < 10) return Math.max(1, Math.round(minutes));
    if (minutes < 60) return Math.round(minutes / 5) * 5;
    return Math.round(minutes / 15) * 15;
  };
  const low = round(lowSeconds);
  const high = Math.max(low, round(highSeconds));
  const format = (minutes: number) =>
    minutes < 60
      ? `${minutes} min`
      : `${(minutes / 60).toFixed(minutes % 60 === 0 ? 0 : 1).replace(/\.0$/, "")} h`;
  if (low === high) return `about ${format(low)}`;
  if (high < 60) return `about ${low}–${high} min`; // one unit: "about 2–7 min"
  if (low >= 60) return `about ${format(low).replace(" h", "")}–${format(high)}`;
  return `about ${format(low)}–${format(high)}`;
}

export function estimateText(estimate: QueueEstimate | null): string | null {
  if (!estimate) return null;
  if (estimate.available) {
    if (estimate.startingSoon) return "Should start shortly (approximate).";
    return (
      `Estimated wait: ${approximateRange(estimate.lowSeconds, estimate.highSeconds)} ` +
      `(approximate, based on ${estimate.basedOn} recent job${estimate.basedOn === 1 ? "" : "s"}; not a start time).`
    );
  }
  if (estimate.reason === "worker_offline")
    return "No wait estimate while the workstation is offline: the job starts when it reconnects.";
  if (estimate.reason === "not_enough_history")
    return "No wait estimate yet: not enough completed jobs to base one on.";
  return null;
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function describeQueue(input: QueueInput): QueueDisplay {
  const { job, queue, backendStatus, offlineCause, cloudMode } = input;
  if (!job) {
    return {
      chip: "No active job",
      tone: "idle",
      headline: "No active job",
      details: [],
      estimate: null,
    };
  }
  if (backendStatus === "disconnected") {
    return {
      chip: offlineCause === "browser-offline" ? "You're offline" : "Reconnecting",
      tone: "warning",
      headline:
        offlineCause === "browser-offline"
          ? "You are offline"
          : "Queue status unavailable while the API cannot be reached",
      details: ["The job keeps its place; the queue position updates when the connection is back."],
      estimate: null,
    };
  }
  const status = job.status;
  if (status === "failed") {
    return {
      chip: "Failed",
      tone: "danger",
      headline: "This job failed",
      details: [],
      estimate: null,
    };
  }
  if (status === "completed")
    return {
      chip: "Completed",
      tone: "success",
      headline: "Completed",
      details: [],
      estimate: null,
    };
  if (status === "cancelled")
    return { chip: "Cancelled", tone: "idle", headline: "Cancelled", details: [], estimate: null };

  if (!cloudMode) {
    // Local mode runs a job as soon as it is started; there is no shared queue.
    return status === "running"
      ? {
          chip: "Running",
          tone: "active",
          headline: "Running on this computer",
          details: [],
          estimate: null,
        }
      : { chip: "Ready", tone: "idle", headline: "Not started", details: [], estimate: null };
  }

  const fresh = queue && queue.jobId === job.id ? queue : null;
  const workerLine = (online: boolean) =>
    online
      ? "The GPU workstation is online."
      : "The GPU workstation is offline. The job is safely waiting and starts automatically when it reconnects.";

  if (status === "running") {
    const offline = fresh ? !fresh.workerOnline : false;
    return {
      chip: offline ? "Worker offline" : "Running",
      tone: offline ? "warning" : "active",
      headline: offline ? "Paused — worker disconnected" : "Running on the GPU workstation",
      details: fresh ? [workerLine(fresh.workerOnline)] : [],
      estimate: null,
    };
  }

  if (status === "queued") {
    if (!fresh || fresh.position === null) {
      return {
        chip: "Queued",
        tone: "waiting",
        headline: "Queued for the GPU workstation",
        details: ["Checking the queue…"],
        estimate: null,
      };
    }
    const ahead = fresh.ahead ?? 0;
    const details = [
      ahead === 0
        ? "No jobs are ahead of yours."
        : `${plural(ahead, "job")} ${ahead === 1 ? "is" : "are"} ahead of yours.`,
      `${plural(fresh.waiting, "job")} waiting in total.`,
      fresh.gpuBusy ? "Another job is using the GPU right now." : "The GPU is free.",
      workerLine(fresh.workerOnline),
    ];
    if (job.cloud?.waitingForWorker)
      details.unshift("The worker stopped responding during this job; completed stages are kept.");
    return {
      chip: fresh.workerOnline
        ? `#${fresh.position} in queue`
        : `#${fresh.position} · worker offline`,
      tone: fresh.workerOnline ? "waiting" : "warning",
      headline: `You're #${fresh.position} in the queue.`,
      details,
      estimate: estimateText(fresh.estimate),
    };
  }

  return {
    chip: "Not started",
    tone: "idle",
    headline: "Not started",
    details: [],
    estimate: null,
  };
}

/** Next poll delay: the server's suggestion with ±20 % jitter, so clients do not poll in step. */
export function nextQueuePollMs(
  pollAfterSeconds: number,
  random: () => number = Math.random,
): number {
  const base = Math.min(Math.max(pollAfterSeconds, 5), 300) * 1000;
  return Math.round(base * (0.8 + random() * 0.4));
}

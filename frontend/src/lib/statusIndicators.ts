// Header indicators (API and GPU workstation) and the hardware rows, kept apart on purpose:
// a healthy API with an offline workstation is "API connected" + "Waiting for workstation",
// never "disconnected". Runtime-import free (pure) so it is unit-tested with node --test.

import type {
  BackendConnectionStatus,
  HardwareInfo,
  SystemHealthSummary,
  WorkerStatus,
} from "@/types";

export type Tone = "ok" | "pending" | "error" | "neutral";

/** Dot colours: green healthy, amber connecting / waiting, red down or error (always with text). */
export const TONE_DOT: Record<Tone, string> = {
  ok: "bg-success",
  pending: "bg-warning nc-live-dot",
  error: "bg-destructive",
  neutral: "bg-subtle",
};

export interface Indicator {
  tone: Tone;
  /** Full label, e.g. "API connected". */
  label: string;
  /** Two- or three-letter tag for narrow screens, always shown next to the dot. */
  short: string;
  /** One sentence for tooltips and the status popover. */
  detail: string;
}

export interface ApiHealthInput {
  status: BackendConnectionStatus;
  lastConnectedAt?: string | null;
  offlineCause?: "browser-offline" | "backend-unreachable" | null;
}

/** Green only after a successful health check; amber while (re)connecting; red when down. */
export function apiIndicator(health: ApiHealthInput, cloudMode: boolean): Indicator {
  const name = cloudMode ? "API" : "Backend";
  const short = cloudMode ? "API" : "API";
  switch (health.status) {
    case "connected":
      return {
        tone: "ok",
        label: `${name} connected`,
        short,
        detail: `The ${cloudMode ? "NeuralCanvas API" : "local backend"} answered its last health check.`,
      };
    case "connecting":
      return health.lastConnectedAt
        ? {
            tone: "pending",
            label: "Reconnecting…",
            short,
            detail: "A health check failed; retrying.",
          }
        : {
            tone: "pending",
            label: "Connecting…",
            short,
            detail: "Waiting for the first health check.",
          }; // initial load
    case "disconnected":
      return health.offlineCause === "browser-offline"
        ? {
            tone: "error",
            label: "You're offline",
            short,
            detail: "This device has no internet connection.",
          }
        : {
            tone: "error",
            label: `${name} disconnected`,
            short,
            detail: `The ${cloudMode ? "NeuralCanvas API" : "local backend"} did not answer repeated health checks.`,
          };
    default:
      return {
        tone: "error",
        label: `${name} error`,
        short,
        detail: "The health check returned an error.",
      };
  }
}

/** Cloud mode only (local mode has no separate worker). */
export function workerIndicator(
  worker: WorkerStatus,
  apiStatus: BackendConnectionStatus,
  cloudMode: boolean,
): Indicator | null {
  if (!cloudMode) return null;
  const short = "GPU";
  if (apiStatus !== "connected") {
    return {
      tone: "neutral",
      label: "Workstation unknown",
      short,
      detail: "The workstation's status is known only while the API is reachable.",
    };
  }
  if (!worker.known) {
    return {
      tone: "pending",
      label: "Checking workstation…",
      short,
      detail: "Asking the API about the GPU workstation.",
    };
  }
  const state = worker.state ?? (worker.online ? "online" : "offline");
  switch (state) {
    case "online":
      return {
        tone: "ok",
        label: "Worker online",
        short,
        detail: "The GPU workstation is connected and taking jobs.",
      };
    case "waiting":
      return {
        tone: "pending",
        label: "Workstation busy",
        short,
        detail: worker.message ?? "The workstation is connected but not taking jobs right now.",
      };
    case "error":
      return {
        tone: "error",
        label: "Worker error",
        short,
        detail: worker.message ?? "The workstation reported a problem and is not taking jobs.",
      };
    default:
      return {
        tone: "pending",
        label: "Waiting for workstation",
        short,
        detail:
          "The GPU workstation is offline. Jobs wait in the queue and start when it reconnects.",
      };
  }
}

export interface HardwareRow {
  key: keyof HardwareInfo;
  label: string;
  value: string;
  /** "value": real telemetry; "muted": a status message instead of a value. */
  kind: "value" | "muted";
}

export interface HardwareView {
  rows: HardwareRow[];
  /** Short texts for the sidebar tile and the status bar. */
  summary: { gpu: string; status: string; memory: string };
  note: string;
}

const LABELS: [keyof HardwareInfo, string][] = [
  ["status", "Status"],
  ["gpu", "GPU"],
  ["driver", "Driver"],
  ["cuda", "CUDA"],
  ["memory", "Memory"],
  ["temperature", "Temperature"],
];

/** A real reading, or null: empty, "N/A" and "—" are not telemetry. */
export function telemetryValue(value: string | null | undefined): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed && trimmed !== "N/A" && trimmed !== "—" ? trimmed : null;
}

function build(
  values: Partial<Record<keyof HardwareInfo, string | null>>,
  missing: string,
  overrides: Partial<Record<keyof HardwareInfo, string>> = {},
  note: string,
): HardwareView {
  const rows = LABELS.map(([key, label]): HardwareRow => {
    if (overrides[key]) return { key, label, value: overrides[key] as string, kind: "muted" };
    const real = telemetryValue(values[key]);
    return real
      ? { key, label, value: real, kind: "value" }
      : { key, label, value: missing, kind: "muted" };
  });
  const get = (key: keyof HardwareInfo) => rows.find((r) => r.key === key)!.value;
  return { rows, summary: { gpu: get("gpu"), status: get("status"), memory: get("memory") }, note };
}

export interface HardwareInput {
  cloudMode: boolean;
  apiStatus: BackendConnectionStatus;
  /** Local mode: the latest /api/hardware reading. */
  localHardware: HardwareInfo;
  /** Cloud mode: what the API knows about the workstation. */
  worker: WorkerStatus;
  /** Formatted time of the workstation's last report, if any. */
  lastSeenLabel?: string | null;
}

export function hardwareView(input: HardwareInput): HardwareView {
  const { cloudMode, apiStatus, localHardware, worker } = input;
  if (apiStatus !== "connected") {
    const why = apiStatus === "connecting" ? "Connecting…" : "Unavailable";
    return build(
      {},
      why,
      {},
      cloudMode
        ? "Hardware details need the NeuralCanvas API, which is not connected right now."
        : "Hardware details need the local backend, which is not connected right now.",
    );
  }
  if (!cloudMode) {
    return build(
      localHardware,
      "Not reported",
      {},
      "Live telemetry refreshes every 1.5s while the dashboard is open.",
    );
  }
  if (!worker.known) {
    return build({}, "Checking…", {}, "Asking the API about the GPU workstation.");
  }
  const state = worker.state ?? (worker.online ? "online" : "offline");
  if (state === "offline") {
    return build(
      {},
      "Unavailable",
      { status: "Workstation offline", gpu: "Waiting for workstation" },
      "Hardware details appear automatically when the GPU workstation reconnects.",
    );
  }
  const reported = worker.hardware ?? null;
  const seen = input.lastSeenLabel ? ` · last report ${input.lastSeenLabel}` : "";
  if (!reported) {
    return build(
      {},
      "Not reported",
      state === "error"
        ? { status: `Worker error${worker.message ? `: ${worker.message}` : ""}` }
        : {},
      `The workstation is connected but has not reported its hardware yet${seen}.`,
    );
  }
  const overrides: Partial<Record<keyof HardwareInfo, string>> =
    state === "error"
      ? { status: `Worker error${worker.message ? `: ${worker.message}` : ""}` }
      : state === "waiting"
        ? { status: worker.message ?? "Workstation busy" }
        : {};
  return build(reported, "Not reported", overrides, `Reported by the GPU workstation${seen}.`);
}

// ---------------------------------------------------------------- engine readiness (cloud)

/** The workstation is in contact and its reports (engines, hardware) are current. */
export function workerReporting(worker: WorkerStatus): boolean {
  if (!worker.known) return false;
  const state = worker.state ?? (worker.online ? "online" : "offline");
  return state === "online" || state === "waiting" || state === "error";
}

/**
 * Whether to fetch /api/system/engines again after a worker-status poll: when the workstation
 * has just come back (it was known to be offline), or when it is reporting but the engines on
 * screen are still the "no workstation yet" fallback. The first poll after an API reconnect does
 * not re-fetch if the reconnect already loaded real engine data (no duplicate request).
 */
export function shouldRefreshEngines(
  previous: WorkerStatus,
  next: WorkerStatus,
  system: SystemHealthSummary | undefined,
): boolean {
  if (!workerReporting(next)) return false;
  if (previous.known && !workerReporting(previous)) return true;
  return !system || system.instantNgp === "waiting" || system.instantNgp === "disconnected";
}

/**
 * Engine readiness to display. Cloud mode: nothing is known about the engines while the API is
 * unreachable, and Instant-NGP is "waiting" while the workstation is not reporting (instead of a
 * stale or fallback "missing"). Local mode is shown as reported.
 */
export function effectiveSystemHealth(
  system: SystemHealthSummary | undefined,
  worker: WorkerStatus,
  apiStatus: BackendConnectionStatus,
  cloudMode: boolean,
): SystemHealthSummary | undefined {
  if (!system || !cloudMode) return system;
  if (apiStatus !== "connected") {
    return { workspace: "disconnected", instantNgp: "disconnected", backend: "disconnected" };
  }
  return workerReporting(worker) ? system : { ...system, instantNgp: "waiting" };
}

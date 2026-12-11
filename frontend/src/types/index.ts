export type JobStatus =
  "waiting" | "queued" | "running" | "completed" | "failed" | "paused" | "cancelled";

export type PipelineStepStatus =
  "waiting" | "queued" | "running" | "completed" | "failed" | "cancelled";

export type EngineId = "Instant-NGP";

export type BackendConnectionStatus = "connected" | "connecting" | "disconnected" | "error";

export type LogLevel = "info" | "warn" | "error" | "ok";

export interface LogEntry {
  time: string;
  level: LogLevel;
  msg: string;
  /** "job" lines come from the backend pipeline log; "ui" lines from dashboard actions. */
  source?: "job" | "ui";
  jobId?: string;
  seq?: number;
  stageId?: number | null;
}

export type PipelineExecutionStatus = "idle" | "running" | "paused" | "cancelled";

export interface PipelineExecution {
  status: PipelineExecutionStatus;
  currentStageId: number | null;
  lastError: string | null;
}

/** State of the dashboard's live pipeline log polling. */
export interface LogStreamState {
  status: "no-job" | "loading" | "live" | "idle" | "disconnected" | "error";
  jobId: string | null;
  error: string | null;
  /** Older entries were dropped from the backend memory buffer (full history is on disk). */
  truncated: boolean;
}

export interface MeshInfo {
  url?: string;
  format?: string;
  vertices?: number;
  faces?: number;
  size?: string;
  boundingBox?: string;
}

export interface Metric {
  label: string;
  value: string;
  hint?: string;
  tone?: "bronze" | "success" | "warning" | "default";
}

/** Stage 4 training measurements; null fields were not recorded for this job. */
export interface TrainingMetrics {
  finalLoss: number | null;
  lastLoggedStep: number | null;
  totalSteps: number | null;
  meanStepsPerSecond: number | null;
  checkpointCount: number | null;
  peakVramMib: number | null;
  /** "pipeline": recorded while training; "training_log": read back from an older log. */
  source: string | null;
}

export interface JobOutputs {
  mesh: boolean;
  cleanedMesh: boolean;
  exports: Record<string, string[]>;
}

/** Cloud mode: original uploads that have not finished (in flight, or awaiting a retry). */
export interface UploadsUnfinished {
  count: number;
  /** Up to 50 names; `truncated` when there are more. */
  files: string[];
  truncated: boolean;
}

/**
 * Stage 6 statuses recorded in the job's `mesh_cleanup.status` by the backend:
 * - "succeeded": the cleaned mesh passed the topology safety gate and is exported;
 * - "rejected": cleanup ran but the safety gate rejected it (new holes or non-manifold edges),
 *   so the original Stage 5 mesh is exported;
 * - "failed": cleanup could not complete, so the original Stage 5 mesh is exported.
 */
export type MeshCleanupStatus = "succeeded" | "rejected" | "failed";

export interface MeshCleanupInfo {
  status: MeshCleanupStatus;
  /** Job-relative Stage 5 run directory the cleanup ran on (succeeded/rejected). */
  sourceDir: string | null;
  /** Job-relative Stage 5 mesh path a failed cleanup ran on. */
  sourceMeshPath: string | null;
  /** Failure message (failed). */
  error: string | null;
  /** Safety-gate rejection reasons (rejected); technical, shown only on request. */
  gateReasons: string[];
}

export interface Job {
  id: string;
  name: string;
  engine: EngineId;
  jobType?: string;
  /** Backend-derived lifecycle status (authoritative). */
  status: JobStatus;
  progress: number;
  createdAt: string;
  startedAt?: string | null;
  completedAt?: string | null;
  trainingDurationSeconds?: number | null;
  pipelineDurationSeconds?: number | null;
  trainingMetrics?: TrainingMetrics | null;
  /** Failing stage and persisted error message, when the job stopped on an error. */
  failedStage?: { id: number; name: string } | null;
  lastError?: string | null;
  psnrDb?: number | null;
  jobOutputs?: JobOutputs;
  /** Formatted training duration, shown in job tables. */
  duration?: string;
  imageCount?: number;
  uploadedAt?: string | null;
  imageFilenames?: string[];
  /** Cloud mode only: queue and worker state from the cloud API. */
  cloud?: CloudJobState;
  /** Job-relative Stage 5 GLB path, when a mesh has been generated. */
  meshPath?: string | null;
  /** Stage 6 outcome; null when cleanup has not run (or reported a status this UI does not know). */
  meshCleanupStatus?: MeshCleanupStatus | null;
  /** Cloud mode: uploads the backend has not finished; the job cannot start while any remain. */
  uploadsUnfinished?: UploadsUnfinished | null;
  /** Stage 6 details used to explain which mesh was exported; null when cleanup has not run. */
  meshCleanup?: MeshCleanupInfo | null;
  vertexCount?: number;
  triangleCount?: number;
  images?: number;
  owner?: string;
  logs: LogEntry[];
  outputs: MeshInfo[];
  metrics: Metric[];
  previewMesh?: MeshInfo;
}

export interface CloudJobState {
  /** The GPU worker stopped responding during this job; it is queued and resumes later. */
  waitingForWorker: boolean;
  workerDisconnects: number;
  /** While running: when the worker's lease runs out unless it checks in again. */
  leaseExpiresAt: string | null;
  attempt: number;
}

export interface PipelineStep {
  id: number;
  name: string;
  status: PipelineStepStatus;
  progress: number;
  duration: string;
  logs: LogEntry[];
}

export interface HardwareInfo {
  status: string;
  gpu: string;
  driver: string;
  cuda: string;
  memory: string;
  temperature: string;
}

/** "waiting": cloud mode, no workstation has reported its engines (offline or not started). */
export type ComponentStatus =
  "ready" | "missing" | "compiling" | "unavailable" | "disconnected" | "waiting";

export interface EngineStatusInfo {
  installed: boolean;
  /** null in the cloud API's fallback, when no workstation has reported (never in a real report). */
  compiled?: boolean | null;
  python_bindings?: boolean | null;
  ready?: boolean;
  python_version_match?: boolean;
  message?: string | null;
  errors?: string[];
}

export interface SystemEnginesResponse {
  workspace: { found: boolean; ready?: boolean };
  instant_ngp: EngineStatusInfo;
  backend: { ready: boolean };
}

export interface SystemHealthSummary {
  workspace: ComponentStatus;
  instantNgp: ComponentStatus;
  backend: ComponentStatus;
}

export interface BackendHealth {
  status: BackendConnectionStatus;
  url: string;
  lastHeartbeat: string | null;
  /** Last successful contact; kept while disconnected so the UI can say when it was. */
  lastConnectedAt?: string | null;
  /** While disconnected: the browser itself is offline, or the backend cannot be reached. */
  offlineCause?: "browser-offline" | "backend-unreachable" | null;
  apiVersion: string | null;
  endpoints: string[];
  system?: SystemHealthSummary;
}

export type ViewerDisplayState = "empty" | "loading" | "loaded" | "error";

export type ViewerImageSource = "model" | "original" | "masked";

export interface ViewerState {
  selectedJobId: string | null;
  wireframe: boolean;
  showStats: boolean;
  displayState: ViewerDisplayState;
  imageSource: ViewerImageSource;
}

export interface TerminalState {
  lines: LogEntry[];
  autoScroll: boolean;
  searchQuery: string;
  open: boolean;
  height: number;
}

export interface AppSettings {
  /** Engine new jobs are created with; only available engines are allowed. */
  defaultEngine: EngineId;
  /** Open the integrated terminal when the app loads. */
  terminalOnLaunch: boolean;
  /** Compact row height on the Jobs table. */
  denseTables: boolean;
  backendUrl: string;
}

export type UploadStatus = "idle" | "uploading" | "success" | "error";

export interface UploadState {
  status: UploadStatus;
  progress: number;
  error: string | null;
  /** Photos in the current upload, how many reached the backend, and how many failed. */
  total?: number;
  uploaded?: number;
  failed?: number;
}

/** Photo rules reported by the backend (cloud capabilities or local /api/system/config). */
export interface PhotoRules {
  minPhotos: number;
  /** Per-job photo count limit, or null when the backend sets none. */
  maxPhotosPerJob: number | null;
  /** Per-job upload size limit in bytes, or null when the backend sets none. */
  maxJobBytes: number | null;
  maxFileBytes: number;
}

/** Approximate wait for a queued job, or why none is given (cloud API, /api/jobs/{id}/queue). */
export type QueueEstimate =
  | {
      available: true;
      startingSoon: boolean;
      lowSeconds: number;
      highSeconds: number;
      basedOn: number;
    }
  | {
      available: false;
      reason: "worker_offline" | "not_enough_history" | string;
      basedOn?: number;
    };

/** One job's place in the GPU queue: its own position and counts only. */
export interface JobQueue {
  jobId: string;
  status: JobStatus;
  inQueue: boolean;
  position: number | null;
  ahead: number | null;
  waiting: number;
  gpuBusy: boolean;
  runningIsThisJob: boolean;
  workerOnline: boolean;
  workerLastSeen: string | null;
  estimate: QueueEstimate | null;
  checkedAt: string;
  pollAfterSeconds: number;
}

/** Cloud mode: whether the GPU workstation is in contact with the cloud API. */
export interface WorkerStatus {
  /** False until the first successful check. */
  known: boolean;
  online: boolean;
  /** online (recent contact), waiting (online but not taking jobs, e.g. GPU busy locally),
   * offline (stale or no contact), error (online and reporting a problem). */
  state?: "online" | "waiting" | "offline" | "error";
  /** The worker's own explanation for waiting or error. */
  message?: string | null;
  /** Hardware as reported by the workstation, only while it is online; null fields are missing. */
  hardware?: Partial<Record<keyof HardwareInfo, string | null>> | null;
  lastSeen: string | null;
  queuedJobs: number;
  runningJobs: number;
  checkedAt: string | null;
}

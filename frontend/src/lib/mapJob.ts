import { formatDuration } from "@/lib/dashboardStats";
import type {
  EngineId,
  Job,
  JobStatus,
  MeshCleanupInfo,
  MeshCleanupStatus,
  TrainingMetrics,
  UploadsUnfinished,
} from "@/types";

export interface TrainingMetricsApi {
  final_loss?: number | null;
  last_logged_step?: number | null;
  total_steps?: number | null;
  mean_steps_per_second?: number | null;
  checkpoint_count?: number | null;
  peak_vram_mib?: number | null;
  source?: string | null;
}

/** Cloud API only: queue and worker state overlaid on the job view. */
export interface CloudJobApi {
  status?: string;
  attempt?: number;
  waiting_for_worker?: boolean;
  worker_disconnects?: number;
  lease_expires_at?: string | null;
}

export interface JobApiResponse {
  id: string;
  cloud?: CloudJobApi;
  name: string;
  engine: string;
  job_type?: string;
  status: string;
  progress: number;
  created_at: string;
  started_at?: string | null;
  completed_at?: string | null;
  training_duration_seconds?: number | null;
  pipeline_duration_seconds?: number | null;
  training_metrics?: TrainingMetricsApi | null;
  psnr_db?: number | null;
  failed_stage?: { id: number; name: string } | null;
  last_error?: string | null;
  outputs?: { mesh?: boolean; cleaned_mesh?: boolean; exports?: Record<string, string[]> };
  image_count?: number;
  uploaded_at?: string | null;
  image_filenames?: string[];
  mesh_path?: string | null;
  mesh_cleanup?: MeshCleanupApi | null;
  uploads_unfinished?: { count?: number; files?: string[]; truncated?: boolean } | null;
  vertex_count?: number;
  triangle_count?: number;
  /** Single-job responses only (GET /api/jobs/{id}); see lib/jobMetrics.ts. */
  metrics?: unknown;
}

/** The job's `mesh_cleanup` summary (only the fields the UI reads). */
export interface MeshCleanupApi {
  status?: string;
  error?: string | null;
  source?: { dir?: string | null } | null;
  source_mesh_path?: string | null;
  safety_gate?: { decision?: string | null; reasons?: string[] | null } | null;
  fallback?: { variant?: string | null; reason?: string | null } | null;
}

const CLEANUP_STATUSES: readonly MeshCleanupStatus[] = ["succeeded", "rejected", "failed"];

/** Map the backend cleanup summary; unknown statuses are treated as "not run" (null). */
export function mapMeshCleanup(api: MeshCleanupApi | null | undefined): MeshCleanupInfo | null {
  const status = CLEANUP_STATUSES.find((s) => s === api?.status);
  if (!api || !status) return null;
  return {
    status,
    sourceDir: api.source?.dir ?? null,
    sourceMeshPath: api.source_mesh_path ?? null,
    error: api.error ?? null,
    gateReasons: (api.safety_gate?.reasons ?? []).filter((r): r is string => typeof r === "string"),
  };
}

/** Cloud mode's `uploads_unfinished`; null when absent (local mode) or nothing is unfinished. */
export function mapUploadsUnfinished(
  api: JobApiResponse["uploads_unfinished"],
): UploadsUnfinished | null {
  const count = Math.max(0, Math.floor(Number(api?.count ?? 0)) || 0);
  if (!api || count === 0) return null;
  const files = (api.files ?? []).filter((f): f is string => typeof f === "string");
  return { count, files, truncated: Boolean(api.truncated) || files.length < count };
}

export interface JobListApiResponse {
  jobs: JobApiResponse[];
  total: number;
}

export interface UploadApiResponse {
  job_id: string;
  uploaded: string[];
  image_count: number;
  uploaded_at: string;
  previews: string[];
}

function num(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function mapTrainingMetrics(
  api: TrainingMetricsApi | null | undefined,
): TrainingMetrics | null {
  if (!api) return null;
  return {
    finalLoss: num(api.final_loss),
    lastLoggedStep: num(api.last_logged_step),
    totalSteps: num(api.total_steps),
    meanStepsPerSecond: num(api.mean_steps_per_second),
    checkpointCount: num(api.checkpoint_count),
    peakVramMib: num(api.peak_vram_mib),
    source: api.source ?? null,
  };
}

export function mapJobFromApi(api: JobApiResponse): Job {
  const trainingSeconds = num(api.training_duration_seconds);
  return {
    id: api.id,
    name: api.name,
    engine: api.engine as EngineId,
    jobType: api.job_type ?? "image_to_3d",
    status: api.status as JobStatus,
    progress: api.progress,
    createdAt: api.created_at,
    startedAt: api.started_at ?? null,
    completedAt: api.completed_at ?? null,
    trainingDurationSeconds: trainingSeconds,
    pipelineDurationSeconds: num(api.pipeline_duration_seconds),
    trainingMetrics: mapTrainingMetrics(api.training_metrics),
    psnrDb: num(api.psnr_db),
    failedStage: api.failed_stage ?? null,
    lastError: api.last_error ?? null,
    jobOutputs: {
      mesh: api.outputs?.mesh ?? false,
      cleanedMesh: api.outputs?.cleaned_mesh ?? false,
      exports: api.outputs?.exports ?? {},
    },
    duration: trainingSeconds !== null ? formatDuration(trainingSeconds) : undefined,
    imageCount: api.image_count ?? 0,
    uploadedAt: api.uploaded_at ?? null,
    imageFilenames: api.image_filenames ?? [],
    cloud: api.cloud
      ? {
          waitingForWorker: Boolean(api.cloud.waiting_for_worker),
          workerDisconnects: api.cloud.worker_disconnects ?? 0,
          leaseExpiresAt: api.cloud.lease_expires_at ?? null,
          attempt: api.cloud.attempt ?? 0,
        }
      : undefined,
    meshPath: api.mesh_path ?? null,
    meshCleanupStatus: mapMeshCleanup(api.mesh_cleanup)?.status ?? null,
    meshCleanup: mapMeshCleanup(api.mesh_cleanup),
    uploadsUnfinished: mapUploadsUnfinished(api.uploads_unfinished),
    vertexCount: api.vertex_count ?? 0,
    triangleCount: api.triangle_count ?? 0,
    images: api.image_count ?? 0,
    logs: [],
    outputs: [],
    metrics: [],
  };
}

export function previewFilenameForOriginal(original: string): string {
  const stem = original.replace(/\.[^.]+$/, "");
  return `${stem}_preview.jpg`;
}

export function buildPreviewUrl(jobId: string, previewFilename: string, baseUrl: string): string {
  const root = baseUrl.replace(/\/$/, "");
  return `${root}/api/jobs/${jobId}/preview/${encodeURIComponent(previewFilename)}`;
}

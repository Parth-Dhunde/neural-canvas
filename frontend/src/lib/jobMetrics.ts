// The `metrics` block of GET /api/jobs/{id} (backend app/services/job_metrics.py) and pure
// helpers that turn it into display values. Missing measurements stay missing: helpers return
// null and the UI says "Not recorded" / "Not evaluated" with the reason, never a default number.
// Runtime-import free so it can be unit-tested with `node --test`.
import { formatBytes, formatDuration, formatLoss, formatMib } from "@/lib/dashboardStats";

export type MetricsSource =
  | "pipeline"
  | "training_log"
  | "colmap_model"
  | "masked_images"
  | "diagnostics"
  | "stage5"
  | "stage5_ply"
  | "cleanup_input"
  | "cleanup_output"
  | string;

export interface ClippingMetrics {
  verdict: string;
  reason: string | null;
  components: number | null;
  largest_component_pct: number | null;
  largest_component_faces: number | null;
  open_edges: number | null;
  open_edges_on_box: number | null;
  open_edges_elsewhere: number | null;
  nonmanifold_edges: number | null;
  min_clearance_cells: number | null;
  significant_pieces_cut: number | null;
  floaters_cut: number | null;
  floater_faces_cut: number | null;
  faces_outside_box: number | null;
  open_edges_per_face: Record<string, number> | null;
  box_source: string | null;
  error: string | null;
  source: MetricsSource;
}

export interface TopologyCounts {
  faces?: number | null;
  boundary_edges?: number | null;
  boundary_loops?: number | null;
  nonmanifold_edges?: number | null;
}

export interface StageTiming {
  id: number;
  name: string;
  status: string;
  started_at: string | null;
  completed_at: string | null;
  duration_seconds: number | null;
}

export interface JobMetricsApi {
  version: number;
  quality: {
    psnr_db: number | null;
    ssim: number | null;
    lpips: number | null;
    evaluated: boolean;
    evaluation_images: number;
    not_evaluated_reason: string;
    final_training_loss: number | null;
  };
  dataset: {
    uploaded_images: number;
    dataset_bytes: number | null;
    background_removal: {
      processed: number | null;
      failed: number | null;
      total: number | null;
      source: MetricsSource;
    } | null;
    eligible_images: number | null;
    registered_images: number | null;
    unregistered_images: number | null;
    registration_pct: number | null;
    camera: {
      cameras?: { model: string; width: number; height: number }[] | null;
      sparse_points?: number | null;
      mean_track_length?: number | null;
      mean_observations_per_image?: number | null;
      mean_reprojection_error_px?: number | null;
      status?: string | null;
      source: MetricsSource;
    } | null;
  };
  training: {
    engine: string;
    source: MetricsSource | null;
    steps_completed: number | null;
    configured_steps: number | null;
    final_loss: number | null;
    duration_seconds: number | null;
    mean_steps_per_second: number | null;
    peak_vram_mib: number | null;
    checkpoints: number | null;
    hardware: {
      gpu?: string | null;
      driver?: string | null;
      cuda?: string | null;
      vram_total_gb?: number | null;
    } | null;
    loss_history: { points: [number, number][]; source: MetricsSource } | null;
  };
  performance: {
    stages: StageTiming[];
    timed_stage_ids: number[];
    processing_seconds: number | null;
    measured_seconds: number | null;
    complete: boolean;
    slowest_stage: { id: number; name: string; duration_seconds: number } | null;
  };
  mesh: {
    extraction: {
      method?: string;
      resolution: number | null;
      density_threshold: number | null;
      source: MetricsSource;
    } | null;
    bounds: { lo: number[]; hi: number[]; source: string | null } | null;
    raw: { vertices: number | null; faces: number | null; source: MetricsSource } | null;
    diagnostics: ClippingMetrics | null;
    degenerate_faces: number | null;
    surface_area: number | null;
  };
  cleanup: {
    status: "succeeded" | "rejected" | "failed" | "not_run";
    applies_to_current_mesh: boolean;
    completed_at?: string | null;
    decision?: string | null;
    gate_recorded?: boolean;
    reasons?: string[];
    error?: string | null;
    topology?: Record<string, TopologyCounts> | null;
    new_boundary_loops?: number | null;
    new_nonmanifold_edges?: number | null;
    removed?: Record<string, number | null> | null;
    smoothing?: {
      applied?: boolean;
      iterations?: number | null;
      max_vertex_displacement?: number | null;
    } | null;
    decimation?: {
      applied?: boolean;
      faces_before?: number | null;
      faces_after?: number | null;
      surface_area_ratio?: number | null;
      reason?: string | null;
    } | null;
    output?: { vertices: number | null; faces: number | null } | null;
    output_validation?: {
      watertight?: boolean;
      winding_consistent?: boolean;
      components?: number | null;
      problems?: string[];
    } | null;
    output_clipping?: ClippingMetrics | null;
    warnings?: string[];
    parameters?: Record<string, number> | null;
  };
  export: {
    status: "completed" | "not_run";
    generated_at: string | null;
    preferred: "cleaned" | "original" | null;
    variants: Record<
      string,
      {
        files: Record<string, number | null>;
        complete: boolean;
        unavailable_reason: string | null;
        vertices?: number | null;
        faces?: number | null;
      }
    >;
    fallback_reason: string | null;
  };
  configuration: {
    training_steps: number;
    mesh_resolution: number;
    mesh_density_threshold: number;
  };
}

export const NOT_RECORDED = "Not recorded";
export const NOT_EVALUATED = "Not evaluated";

/** The metrics block if it has the shape this UI understands (version 1), else null. */
export function parseJobMetrics(value: unknown): JobMetricsApi | null {
  if (!value || typeof value !== "object") return null;
  const m = value as Partial<JobMetricsApi>;
  if (m.version !== 1 || !m.quality || !m.dataset || !m.training || !m.performance) return null;
  if (!m.mesh || !m.cleanup || !m.export) return null;
  return m as JobMetricsApi;
}

function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function formatCount(value: number | null | undefined): string | null {
  const n = finite(value);
  return n === null ? null : Math.round(n).toLocaleString("en-US");
}

export function formatPct(value: number | null | undefined, digits = 1): string | null {
  const n = finite(value);
  return n === null ? null : `${n.toFixed(digits)}%`;
}

export function formatSeconds(value: number | null | undefined): string | null {
  const n = finite(value);
  if (n === null) return null;
  return n < 1 ? `${(n * 1000).toFixed(0)} ms` : n < 10 ? `${n.toFixed(1)} s` : formatDuration(n);
}

export function formatLossValue(value: number | null | undefined): string | null {
  const n = finite(value);
  return n === null ? null : formatLoss(n);
}

export function formatVram(value: number | null | undefined): string | null {
  const n = finite(value);
  return n === null ? null : formatMib(n);
}

export function formatSize(value: number | null | undefined): string | null {
  const n = finite(value);
  return n === null ? null : formatBytes(n);
}

/** Where a value came from, in words, for the small source notes under each section. */
export function sourceLabel(source: MetricsSource | null | undefined): string | null {
  switch (source) {
    case "pipeline":
      return "Recorded by the pipeline while the job ran";
    case "training_log":
      return "Read back from this job's Instant-NGP training log (older run)";
    case "colmap_model":
      return "Read back from this job's COLMAP model files (older run)";
    case "masked_images":
      return "Counted from this job's background-removed photos (older run)";
    case "diagnostics":
      return "Read from Stage 5's diagnostics file";
    case "stage5":
      return "Stage 5 mesh generation";
    case "stage5_ply":
      return "Stage 5 mesh as measured by mesh cleanup";
    case "cleanup_input":
      return "Measured by mesh cleanup on the Stage 5 mesh (Stage 5 of this run predates diagnostics)";
    case "cleanup_output":
      return "Measured by mesh cleanup on its own result";
    default:
      return null;
  }
}

// --- cleanup / export outcome -------------------------------------------------------------------

export type CleanupTone = "success" | "warning" | "destructive" | "muted";

export interface CleanupOutcome {
  label: string;
  tone: CleanupTone;
  detail: string;
  exported: "cleaned" | "original" | null;
}

/** One sentence for what cleanup did and which mesh the downloads contain. */
export function cleanupOutcome(metrics: JobMetricsApi): CleanupOutcome {
  const { cleanup, export: exp } = metrics;
  const exported = exp.preferred;
  if (cleanup.status === "succeeded" && cleanup.applies_to_current_mesh) {
    return {
      label: cleanup.gate_recorded ? "Accepted" : "Accepted (before the safety gate)",
      tone: "success",
      exported,
      detail: cleanup.gate_recorded
        ? "The cleaned mesh passed the topology safety gate and is the one exported."
        : "This cleanup ran before the topology safety gate existed, so no gate decision was recorded.",
    };
  }
  if (cleanup.status === "rejected") {
    return {
      label: "Rejected",
      tone: "warning",
      exported,
      detail:
        "The safety gate rejected the cleaned mesh because cleanup would have damaged its topology. The original Stage 5 mesh is exported instead.",
    };
  }
  if (cleanup.status === "failed") {
    return {
      label: "Failed",
      tone: "destructive",
      exported,
      detail: `Cleanup could not finish${cleanup.error ? ` (${cleanup.error})` : ""}. The original Stage 5 mesh is exported instead.`,
    };
  }
  if (cleanup.status === "succeeded") {
    return {
      label: "Out of date",
      tone: "muted",
      exported,
      detail: "The recorded cleanup belongs to an older Stage 5 mesh, so it is not used.",
    };
  }
  return {
    label: "Not run",
    tone: "muted",
    exported,
    detail: exported
      ? "Cleanup has not run for this mesh. The original Stage 5 mesh is exported."
      : "Cleanup has not run yet.",
  };
}

// --- stage durations ----------------------------------------------------------------------------

export interface StageBar {
  id: number;
  name: string;
  status: string;
  seconds: number | null;
  share: number | null;
  slowest: boolean;
  label: string;
}

/** Stage 2–7 bars (Upload is user-driven and untimed), scaled to the longest measured stage. */
export function stageBars(performance: JobMetricsApi["performance"]): StageBar[] {
  const stages = performance.stages.filter((stage) => stage.id !== 1);
  const max = Math.max(0, ...stages.map((stage) => finite(stage.duration_seconds) ?? 0));
  return stages.map((stage) => {
    const seconds = finite(stage.duration_seconds);
    let label: string;
    if (seconds !== null) label = formatSeconds(seconds) ?? NOT_RECORDED;
    else if (stage.status === "running") label = "Running";
    else if (stage.status === "completed") label = NOT_RECORDED;
    else if (stage.status === "failed") label = "Failed";
    else label = "Not run";
    return {
      id: stage.id,
      name: stage.name,
      status: stage.status,
      seconds,
      share: seconds !== null && max > 0 ? seconds / max : null,
      slowest: performance.slowest_stage?.id === stage.id && seconds !== null && seconds > 0,
      label,
    };
  });
}

// --- loss chart ---------------------------------------------------------------------------------

/** Powers of ten covering [min, max] (at least two), for a log-scale loss axis. */
export function logTicks(min: number, max: number): number[] {
  if (!(min > 0) || !(max > 0)) return [];
  const hi = Math.ceil(Math.log10(max));
  const lo = Math.min(Math.floor(Math.log10(min)), hi - 1);
  const ticks: number[] = [];
  for (let e = lo; e <= hi; e += 1) ticks.push(Number(`1e${e}`));
  return ticks;
}

/** Points with a positive loss (a log axis cannot show 0), in step order. */
export function lossPoints(metrics: JobMetricsApi | null): [number, number][] {
  const points = metrics?.training.loss_history?.points ?? [];
  return points
    .filter(
      (p): p is [number, number] =>
        Array.isArray(p) && finite(p[0]) !== null && finite(p[1]) !== null && p[1] > 0,
    )
    .sort((a, b) => a[0] - b[0]);
}

// --- comparison ---------------------------------------------------------------------------------

export type CompareDirection = "lower" | "higher" | "none";

export interface CompareMetric {
  key: string;
  label: string;
  hint: string;
  /** Which way is better, when that is meaningful (only used for wording, never for colour). */
  better: CompareDirection;
  value: (m: JobMetricsApi) => number | null;
  format: (n: number) => string;
  /** Why a value is missing for this job. */
  missing: (m: JobMetricsApi) => string;
}

const notRecorded = () => NOT_RECORDED;

export const COMPARE_METRICS: CompareMetric[] = [
  {
    key: "training_seconds",
    label: "Training time",
    hint: "Stage 4 wall-clock time (Instant-NGP training).",
    better: "lower",
    value: (m) => finite(m.training.duration_seconds),
    format: (n) => formatDuration(n),
    missing: (m) =>
      m.performance.stages[3]?.status === "completed" ? NOT_RECORDED : "Not trained",
  },
  {
    key: "processing_seconds",
    label: "Pipeline time",
    hint: "Sum of the measured run times of stages 2–7 (Upload is not timed).",
    better: "lower",
    value: (m) => finite(m.performance.processing_seconds),
    format: (n) => formatDuration(n),
    missing: (m) => (m.performance.complete ? NOT_RECORDED : "Incomplete or untimed stages"),
  },
  {
    key: "final_loss",
    label: "Final training loss",
    hint: "Instant-NGP's training loss at the end of training. It measures fit to the training photos, and runs on different photo sets are not directly comparable.",
    better: "none",
    value: (m) => finite(m.training.final_loss),
    format: (n) => formatLoss(n),
    missing: (m) =>
      m.performance.stages[3]?.status === "completed" ? NOT_RECORDED : "Not trained",
  },
  {
    key: "registration_pct",
    label: "Registration",
    hint: "Share of background-removed photos COLMAP placed in the camera reconstruction.",
    better: "higher",
    value: (m) => finite(m.dataset.registration_pct),
    format: (n) => `${n.toFixed(1)}%`,
    missing: (m) =>
      m.dataset.registered_images === null ? "Camera estimation not run" : NOT_RECORDED,
  },
  {
    key: "uploaded_images",
    label: "Photos uploaded",
    hint: "Original photos in the job.",
    better: "none",
    value: (m) => finite(m.dataset.uploaded_images),
    format: (n) => Math.round(n).toLocaleString("en-US"),
    missing: notRecorded,
  },
  {
    key: "peak_vram",
    label: "Peak VRAM",
    hint: "Peak GPU memory of the training process, sampled with nvidia-smi.",
    better: "lower",
    value: (m) => finite(m.training.peak_vram_mib),
    format: (n) => formatMib(n),
    missing: notRecorded,
  },
  {
    key: "raw_faces",
    label: "Raw mesh faces",
    hint: "Triangles in the Stage 5 marching-cubes mesh.",
    better: "none",
    value: (m) => finite(m.mesh.raw?.faces),
    format: (n) => Math.round(n).toLocaleString("en-US"),
    missing: () => "No mesh",
  },
  {
    key: "exported_faces",
    label: "Exported mesh faces",
    hint: "Triangles in the mesh the downloads contain (cleaned if accepted, otherwise the original).",
    better: "none",
    value: (m) => {
      const preferred = m.export.preferred;
      return preferred ? finite(m.export.variants[preferred]?.faces) : null;
    },
    format: (n) => Math.round(n).toLocaleString("en-US"),
    missing: () => "Not exported",
  },
];

export interface CompareCell {
  jobId: string;
  value: number | null;
  text: string;
  /** Bar length relative to the largest value in the row (0–1), null when missing. */
  share: number | null;
}

/** One comparison row: each job's value, or why it is missing. */
export function compareRow(
  metric: CompareMetric,
  jobs: { jobId: string; metrics: JobMetricsApi | null }[],
): CompareCell[] {
  const values = jobs.map(({ metrics }) => (metrics ? metric.value(metrics) : null));
  const max = Math.max(0, ...values.map((v) => v ?? 0));
  return jobs.map(({ jobId, metrics }, index) => {
    const value = values[index];
    return {
      jobId,
      value,
      text:
        value !== null
          ? metric.format(value)
          : metrics
            ? metric.missing(metrics)
            : "Metrics unavailable",
      share: value !== null && max > 0 ? value / max : null,
    };
  });
}

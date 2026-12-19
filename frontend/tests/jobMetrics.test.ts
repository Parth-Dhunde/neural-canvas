// Job metrics display rules (run with `npm test`): missing values stay missing, the cleanup
// outcome names the exported mesh, stage bars never invent timings, comparisons explain gaps.
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  COMPARE_METRICS,
  NOT_RECORDED,
  cleanupOutcome,
  compareRow,
  formatSeconds,
  logTicks,
  lossPoints,
  parseJobMetrics,
  stageBars,
  type JobMetricsApi,
} from "../src/lib/jobMetrics.ts";

const STAGES = [
  "Upload",
  "Background Removal",
  "Camera Estimation",
  "Reconstruction",
  "Mesh Generation",
  "Mesh Cleanup",
  "Export",
];

function metrics(overrides: Partial<JobMetricsApi> = {}): JobMetricsApi {
  return {
    version: 1,
    quality: {
      psnr_db: null,
      ssim: null,
      lpips: null,
      evaluated: false,
      evaluation_images: 0,
      not_evaluated_reason: "Not evaluated: …",
      final_training_loss: 0.0005,
    },
    dataset: {
      uploaded_images: 200,
      dataset_bytes: 1000,
      background_removal: { processed: 200, failed: 0, total: 200, source: "pipeline" },
      eligible_images: 200,
      registered_images: 200,
      unregistered_images: 0,
      registration_pct: 100,
      camera: { sparse_points: 25510, mean_reprojection_error_px: 0.418, source: "pipeline" },
    },
    training: {
      engine: "Instant-NGP",
      source: "pipeline",
      steps_completed: 34997,
      configured_steps: 35000,
      final_loss: 0.0005,
      duration_seconds: 1726,
      mean_steps_per_second: 20.3,
      peak_vram_mib: 1816,
      checkpoints: 1,
      hardware: null,
      loss_history: {
        points: [
          [35000, 0.0005],
          [171, 0.0352],
          [500, 0],
        ],
        source: "pipeline",
      },
    },
    performance: {
      stages: STAGES.map((name, i) => ({
        id: i + 1,
        name,
        status: "completed",
        started_at: null,
        completed_at: null,
        duration_seconds: i === 0 ? null : [181, 482, 1726, 1.8, 0.3, 0.005][i - 1],
      })),
      timed_stage_ids: [2, 3, 4, 5, 6, 7],
      processing_seconds: 2391,
      measured_seconds: 2391,
      complete: true,
      slowest_stage: { id: 4, name: "Reconstruction", duration_seconds: 1726 },
    },
    mesh: {
      extraction: null,
      bounds: null,
      raw: { vertices: 8192, faces: 16540, source: "stage5_ply" },
      diagnostics: null,
      degenerate_faces: 208,
      surface_area: null,
    },
    cleanup: { status: "succeeded", applies_to_current_mesh: true, gate_recorded: true },
    export: {
      status: "completed",
      generated_at: null,
      preferred: "cleaned",
      variants: {
        original: { files: { glb: 1 }, complete: true, unavailable_reason: null, faces: 16540 },
        cleaned: { files: { glb: 1 }, complete: true, unavailable_reason: null, faces: 16020 },
      },
      fallback_reason: null,
    },
    configuration: { training_steps: 35000, mesh_resolution: 256, mesh_density_threshold: 2.5 },
    ...overrides,
  };
}

test("parseJobMetrics accepts version 1 and rejects anything else", () => {
  assert.ok(parseJobMetrics(metrics()));
  assert.equal(parseJobMetrics(null), null);
  assert.equal(parseJobMetrics({ ...metrics(), version: 2 }), null);
  assert.equal(parseJobMetrics({ version: 1 }), null);
});

test("loss points are sorted and drop values a log axis cannot show", () => {
  assert.deepEqual(lossPoints(metrics()), [
    [171, 0.0352],
    [35000, 0.0005],
  ]);
  assert.deepEqual(lossPoints(null), []);
});

test("log ticks are powers of ten covering the data", () => {
  assert.deepEqual(logTicks(0.0005, 0.0352), [1e-4, 1e-3, 1e-2, 1e-1]);
  assert.deepEqual(logTicks(0.002, 0.003), [1e-3, 1e-2]);
  assert.deepEqual(logTicks(0, 1), []);
});

test("stage bars skip Upload, mark the slowest stage and never invent durations", () => {
  const bars = stageBars(metrics().performance);
  assert.deepEqual(
    bars.map((b) => b.id),
    [2, 3, 4, 5, 6, 7],
  );
  assert.equal(bars.find((b) => b.slowest)?.id, 4);
  assert.equal(bars.find((b) => b.id === 4)?.share, 1);

  const old = metrics().performance;
  old.stages = old.stages.map((s) => ({ ...s, duration_seconds: null }));
  old.stages[3].status = "running";
  old.slowest_stage = null;
  const untimed = stageBars(old);
  assert.ok(untimed.every((b) => b.share === null && !b.slowest));
  assert.equal(untimed.find((b) => b.id === 2)?.label, NOT_RECORDED);
  assert.equal(untimed.find((b) => b.id === 4)?.label, "Running");
});

test("short durations are shown in seconds or milliseconds", () => {
  assert.equal(formatSeconds(0.005), "5 ms");
  assert.equal(formatSeconds(1.8), "1.8 s");
  assert.equal(formatSeconds(1726), "28m 46s");
  assert.equal(formatSeconds(null), null);
});

test("cleanup outcome names the exported mesh for every status", () => {
  assert.equal(cleanupOutcome(metrics()).label, "Accepted");
  const rejected = metrics({
    cleanup: { status: "rejected", applies_to_current_mesh: true, gate_recorded: true },
    export: { ...metrics().export, preferred: "original" },
  });
  const outcome = cleanupOutcome(rejected);
  assert.equal(outcome.label, "Rejected");
  assert.equal(outcome.exported, "original");
  assert.match(outcome.detail, /original Stage 5 mesh is exported/);

  const failed = cleanupOutcome(
    metrics({ cleanup: { status: "failed", applies_to_current_mesh: true, error: "bad PLY" } }),
  );
  assert.equal(failed.label, "Failed");
  assert.match(failed.detail, /bad PLY/);

  const legacy = cleanupOutcome(
    metrics({
      cleanup: { status: "succeeded", applies_to_current_mesh: true, gate_recorded: false },
    }),
  );
  assert.equal(legacy.label, "Accepted (before the safety gate)");

  const notRun = cleanupOutcome(
    metrics({ cleanup: { status: "not_run", applies_to_current_mesh: false } }),
  );
  assert.equal(notRun.label, "Not run");
});

test("comparison rows scale to the largest value and explain missing ones", () => {
  const training = COMPARE_METRICS.find((m) => m.key === "training_seconds")!;
  const older = metrics({ training: { ...metrics().training, duration_seconds: null } });
  const row = compareRow(training, [
    { jobId: "a", metrics: metrics() },
    { jobId: "b", metrics: older },
    { jobId: "c", metrics: null },
  ]);
  assert.equal(row[0].share, 1);
  assert.equal(row[1].value, null);
  assert.equal(row[1].text, NOT_RECORDED);
  assert.equal(row[2].text, "Metrics unavailable");

  const exported = COMPARE_METRICS.find((m) => m.key === "exported_faces")!;
  assert.equal(exported.value(metrics()), 16020);
});

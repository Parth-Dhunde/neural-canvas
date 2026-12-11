// Export-panel cleanup status: accepted / rejected / failed / not run (run with `npm test`).
import assert from "node:assert/strict";
import { test } from "node:test";
import { mapMeshCleanup, type MeshCleanupApi } from "../src/lib/mapJob.ts";
import {
  CLEANUP_EXPORT_LABELS,
  cleanupExportStatus,
  cleanupIsForCurrentMesh,
} from "../src/lib/meshSelection.ts";
import type { ExportManifestApi, ExportVariantApi } from "../src/services/exports.ts";

const RUN = "meshes/2026-12-01T000000_000000_0000";
const MESH_PATH = `${RUN}/mesh.glb`;

const files = (variant: string, available: boolean) =>
  Object.fromEntries(
    (["glb", "obj", "ply"] as const).map((fmt) => [
      fmt,
      {
        path: available ? `x/mesh.${fmt}` : null,
        available,
        bytes: available ? 100 : 0,
        ...(available
          ? { url: `/api/jobs/job_1/exports/${variant}/${fmt}` }
          : { problem: "file not found" }),
      },
    ]),
  );

function manifest(cleanedAvailable: boolean, reason: string | null): ExportManifestApi {
  const cleaned: ExportVariantApi = {
    source: "stage6",
    formats: cleanedAvailable ? files("cleaned", true) : {},
    complete: cleanedAvailable,
    cleanup_id: cleanedAvailable ? "c-1" : null,
    unavailable_reason: cleanedAvailable ? null : reason,
  };
  return {
    job_id: "job_1",
    preferred: cleanedAvailable ? "cleaned" : "original",
    viewer_url: null,
    variants: {
      cleaned,
      original: { source: "stage5", formats: files("original", true), complete: true },
    },
  };
}

// Shapes match the backend's mesh_cleanup summaries (cleanup_summary / failure record).
const GATE_REASONS = [
  "cleanup opened 4554 new boundary edges: output has 4554, input 0, after floater removal 0",
  "cleanup added 3657 new non-manifold edges: output has 3657, input 0, after floater removal 0",
];
const REJECTED: MeshCleanupApi = {
  status: "rejected",
  source: { dir: RUN },
  safety_gate: { decision: "rejected", reasons: GATE_REASONS },
  fallback: { variant: "original", reason: GATE_REASONS.join("; ") },
};
const SUCCEEDED: MeshCleanupApi = {
  status: "succeeded",
  source: { dir: RUN },
  safety_gate: { decision: "accepted", reasons: [] },
};
const FAILED: MeshCleanupApi = {
  status: "failed",
  error: "Mesh cleanup removed every face",
  source_mesh_path: MESH_PATH,
};

const job = (cleanup: MeshCleanupApi | null, meshPath: string | null = MESH_PATH) => ({
  meshPath,
  meshCleanup: mapMeshCleanup(cleanup),
});

test("accepted cleanup: cleaned mesh exported, no details", () => {
  const status = cleanupExportStatus(job(SUCCEEDED), manifest(true, null));
  assert.deepEqual(status, {
    state: "accepted",
    label: "Cleaned mesh exported",
    short: "Accepted",
    details: [],
  });
});

test("rejected cleanup: short label, gate reasons only in details", () => {
  const status = cleanupExportStatus(
    job(REJECTED),
    manifest(false, "cleanup was rejected by the topology safety gate (...)"),
  );
  assert.equal(status?.state, "rejected");
  assert.equal(status?.label, "Cleanup rejected — original mesh exported");
  assert.equal(status?.short, "Rejected");
  assert.deepEqual(status?.details, GATE_REASONS);
  assert.doesNotMatch(status!.label, /\d/); // no edge counts in the primary label
});

test("failed cleanup: original exported, error in details", () => {
  const status = cleanupExportStatus(
    job(FAILED),
    manifest(false, "cleanup failed: Mesh cleanup removed every face"),
  );
  assert.equal(status?.label, "Cleanup failed — original mesh exported");
  assert.deepEqual(status?.details, ["Mesh cleanup removed every face"]);
});

test("cleanup not run: original exported", () => {
  const status = cleanupExportStatus(job(null), manifest(false, "mesh cleanup has not run"));
  assert.equal(status?.label, "Cleanup not run — original mesh exported");
  assert.equal(status?.short, "Not run");
  assert.deepEqual(status?.details, ["mesh cleanup has not run"]);
});

test("a cleanup of an older Stage 5 mesh counts as not run for the current one", () => {
  const older = { ...REJECTED, source: { dir: "meshes/2026-11-01T000000_000000_0000" } };
  const status = cleanupExportStatus(
    job(older),
    manifest(false, "cleanup belongs to an older Stage 5 mesh"),
  );
  assert.equal(status?.state, "not_run");
  assert.deepEqual(status?.details, ["cleanup belongs to an older Stage 5 mesh"]);
  const olderFailure = { ...FAILED, source_mesh_path: "meshes/old/mesh.glb" };
  assert.equal(cleanupExportStatus(job(olderFailure), manifest(false, "x"))?.state, "not_run");
});

test("succeeded cleanup whose files did not verify is reported as unavailable", () => {
  const m = manifest(false, null);
  m.variants.cleaned.formats = {
    glb: { path: "x", available: false, bytes: 0, problem: "invalid GLB" },
  };
  const status = cleanupExportStatus(job(SUCCEEDED), m);
  assert.equal(status?.label, "Cleaned mesh unavailable — original mesh exported");
  assert.deepEqual(status?.details, ["GLB: invalid GLB"]);
});

test("no exported mesh yet: no status", () => {
  const m = manifest(false, "x");
  m.preferred = null;
  assert.equal(cleanupExportStatus(job(REJECTED), m), null);
  assert.equal(cleanupExportStatus(job(REJECTED), null), null);
});

test("currency follows the backend rule and tolerates missing paths", () => {
  const rejected = mapMeshCleanup(REJECTED)!;
  assert.equal(cleanupIsForCurrentMesh(rejected, MESH_PATH), true);
  assert.equal(cleanupIsForCurrentMesh(rejected, "meshes/other/mesh.glb"), false);
  assert.equal(cleanupIsForCurrentMesh(rejected, null), null);
  // Without paths (e.g. stripped), the recorded status is trusted.
  const bare = mapMeshCleanup({ status: "rejected", safety_gate: { reasons: [] } });
  assert.equal(cleanupIsForCurrentMesh(bare!, MESH_PATH), null);
  const status = cleanupExportStatus(
    { meshPath: MESH_PATH, meshCleanup: bare },
    manifest(false, "cleanup was rejected by the topology safety gate (see cleanup report)"),
  );
  assert.equal(status?.state, "rejected");
  assert.deepEqual(status?.details, [
    "cleanup was rejected by the topology safety gate (see cleanup report)",
  ]);
});

test("mapping keeps only statuses the backend returns", () => {
  assert.equal(mapMeshCleanup({ status: "succeeded" })?.status, "succeeded");
  assert.equal(mapMeshCleanup({ status: "rejected" })?.status, "rejected");
  assert.equal(mapMeshCleanup({ status: "failed" })?.status, "failed");
  assert.equal(mapMeshCleanup({ status: "something-new" }), null);
  assert.equal(mapMeshCleanup(null), null);
  assert.deepEqual(mapMeshCleanup(REJECTED)?.gateReasons, GATE_REASONS);
});

test("every label is short and free of technical counts", () => {
  for (const { label } of Object.values(CLEANUP_EXPORT_LABELS)) {
    assert.ok(label.length <= 60);
    assert.doesNotMatch(label, /\d/);
  }
});

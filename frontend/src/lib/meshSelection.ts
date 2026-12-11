// Pure helpers for choosing which mesh the viewer shows and which downloads are offered.
// Runtime-import free so they can be unit-tested with `node --test`.
import type { ExportManifestApi, MeshFormat, MeshVariant } from "@/services/exports";
import type { Job, MeshCleanupInfo, MeshCleanupStatus, ViewerImageSource } from "@/types";

export interface ViewerMesh {
  variant: MeshVariant;
  /** Backend-relative download URL of the GLB. */
  url: string;
  /** Changes whenever the underlying file changes, for cache-busting. */
  version: string;
}

function glbOf(manifest: ExportManifestApi, variant: MeshVariant): ViewerMesh | null {
  const entry = manifest.variants[variant]?.formats.glb;
  if (!entry?.available || !entry.url) return null;
  const version = manifest.variants[variant].cleanup_id ?? String(entry.bytes);
  return { variant, url: entry.url, version };
}

/**
 * Mesh to display. Uses `requested` when that variant's GLB verified, otherwise the backend's
 * preferred variant (cleaned only after a successful, verified cleanup; else the Stage 5 GLB).
 */
export function selectViewerMesh(
  manifest: ExportManifestApi | null,
  requested?: MeshVariant | null,
): ViewerMesh | null {
  if (!manifest) return null;
  if (requested) {
    const chosen = glbOf(manifest, requested);
    if (chosen) return chosen;
  }
  return manifest.preferred ? glbOf(manifest, manifest.preferred) : null;
}

/** Variants whose GLB can be displayed, in display order. */
export function viewableVariants(manifest: ExportManifestApi | null): MeshVariant[] {
  if (!manifest) return [];
  return (["cleaned", "original"] as MeshVariant[]).filter((v) => glbOf(manifest, v) !== null);
}

/** Verified download URLs for one variant. */
export function downloadLinks(
  manifest: ExportManifestApi | null,
  variant: MeshVariant | null,
): Partial<Record<MeshFormat, string>> {
  if (!manifest || !variant) return {};
  const links: Partial<Record<MeshFormat, string>> = {};
  for (const fmt of ["glb", "obj", "ply"] as MeshFormat[]) {
    const entry = manifest.variants[variant]?.formats[fmt];
    if (entry?.available && entry.url) links[fmt] = entry.url;
  }
  return links;
}

/** Jobs the viewer can show: anything with source images or a generated mesh. */
export function viewerJobs(jobs: Job[]): Job[] {
  return jobs.filter((job) => (job.imageCount ?? 0) > 0 || Boolean(job.meshPath));
}

/**
 * Tab actually shown. The 3D view is available for any job with a mesh (images or not);
 * without a mesh, a job with images falls back to its original images.
 */
export function effectiveViewerTab(
  job: Job | null,
  requested: ViewerImageSource,
  { maskedSupported = true }: { maskedSupported?: boolean } = {},
): ViewerImageSource {
  if (!job) return "model";
  const hasImages = (job.imageCount ?? 0) > 0;
  // e.g. a "masked" choice remembered from local mode: never request what cloud mode lacks
  if (requested === "masked" && !maskedSupported) return hasImages ? "original" : "model";
  if (requested === "model" && !job.meshPath && hasImages) return "original";
  if (requested !== "model" && !hasImages) return "model";
  return requested;
}

/** Cloud mode stores only the original photos (the API answers 404 for masked images). */
export const MASKED_IMAGES_CLOUD_MESSAGE = "Masked images are not stored in cloud mode.";

export interface ViewerTab {
  id: ViewerImageSource;
  label: string;
  enabled: boolean;
  /** Why the tab is disabled, when that is not obvious from the job's state. */
  reason: string | null;
}

/** The viewer's tabs. Masked images are offered only where the backend stores them. */
export function viewerTabs({
  hasMesh,
  hasImages,
  backgroundRemovalDone,
  cloudMode,
}: {
  hasMesh: boolean;
  hasImages: boolean;
  backgroundRemovalDone: boolean;
  cloudMode: boolean;
}): ViewerTab[] {
  return [
    { id: "model", label: "3D Model", enabled: hasMesh, reason: null },
    { id: "original", label: "Original Images", enabled: hasImages, reason: null },
    cloudMode
      ? {
          id: "masked",
          label: "Masked Images",
          enabled: false,
          reason: MASKED_IMAGES_CLOUD_MESSAGE,
        }
      : {
          id: "masked",
          label: "Masked Images",
          enabled: hasImages && backgroundRemovalDone,
          reason: null,
        },
  ];
}

/** What the Export panel says about Stage 6 for the mesh being exported. */
export type CleanupExportState = "accepted" | "rejected" | "failed" | "not_run" | "unavailable";

export interface CleanupExportStatus {
  state: CleanupExportState;
  /** Short primary label; never includes technical counts. */
  label: string;
  /** Short word for the inspector's "Cleanup" row. */
  short: string;
  /** Technical explanation shown only behind a details/expand control. */
  details: string[];
}

export const CLEANUP_EXPORT_LABELS: Record<CleanupExportState, { label: string; short: string }> = {
  accepted: { label: "Cleaned mesh exported", short: "Accepted" },
  rejected: { label: "Cleanup rejected — original mesh exported", short: "Rejected" },
  failed: { label: "Cleanup failed — original mesh exported", short: "Failed" },
  not_run: { label: "Cleanup not run — original mesh exported", short: "Not run" },
  // Cleanup succeeded for this mesh but its files did not verify (rare).
  unavailable: { label: "Cleaned mesh unavailable — original mesh exported", short: "Unavailable" },
};

/** Inspector wording for a recorded status while the export manifest is not loaded yet. */
export const CLEANUP_STATUS_WORDS: Record<MeshCleanupStatus, string> = {
  succeeded: "Accepted",
  rejected: "Rejected",
  failed: "Failed",
};

function parentDir(path: string): string {
  const trimmed = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const cut = trimmed.lastIndexOf("/");
  return cut === -1 ? "" : trimmed.slice(0, cut);
}

/**
 * Whether the recorded cleanup ran on the job's current Stage 5 mesh (the backend's rule);
 * null when the paths needed to tell are missing (the status is then trusted as-is).
 */
export function cleanupIsForCurrentMesh(
  cleanup: MeshCleanupInfo,
  meshPath: string | null | undefined,
): boolean | null {
  if (!meshPath) return null;
  const current = parentDir(meshPath);
  if (cleanup.status === "failed") {
    return cleanup.sourceMeshPath ? parentDir(cleanup.sourceMeshPath) === current : null;
  }
  return cleanup.sourceDir
    ? cleanup.sourceDir.replace(/\\/g, "/").replace(/\/+$/, "") === current
    : null;
}

/**
 * Status of the exported mesh with respect to Stage 6, from the job's cleanup summary and the
 * verified export manifest (which decides what is actually exported). Null while there is no
 * exported mesh to describe.
 */
export function cleanupExportStatus(
  job: Pick<Job, "meshPath" | "meshCleanup"> | null,
  manifest: ExportManifestApi | null,
): CleanupExportStatus | null {
  if (!manifest?.preferred) return null;
  const make = (state: CleanupExportState, details: (string | null | undefined)[] = []) => ({
    state,
    ...CLEANUP_EXPORT_LABELS[state],
    details: details.filter((d): d is string => Boolean(d && d.trim())),
  });
  if (manifest.preferred === "cleaned") return make("accepted");

  const reason = manifest.variants.cleaned?.unavailable_reason ?? null;
  const cleanup = job?.meshCleanup ?? null;
  const current = cleanup ? cleanupIsForCurrentMesh(cleanup, job?.meshPath) : false;
  if (!cleanup || current === false) return make("not_run", [reason]);
  if (cleanup.status === "rejected") {
    return make(
      "rejected",
      cleanup.gateReasons.length ? cleanup.gateReasons : [reason ?? "See the cleanup report."],
    );
  }
  if (cleanup.status === "failed") return make("failed", [cleanup.error ?? reason]);
  const problems = Object.entries(manifest.variants.cleaned?.formats ?? {})
    .filter(([, entry]) => entry && !entry.available)
    .map(([fmt, entry]) => `${fmt.toUpperCase()}: ${entry?.problem ?? "not available"}`);
  return make("unavailable", [reason, ...problems]);
}

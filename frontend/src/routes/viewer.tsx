import { createFileRoute } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { PageHeader, ButtonPro } from "@/components/ui-pro/Panel";
import { downloadBlob } from "@/lib/download";
import { toast } from "sonner";
import { EmptyState } from "@/components/ui-pro/EmptyState";
import { ThreeViewer } from "@/components/viewer/ThreeViewer";
import { StatusBadge } from "@/components/ui-pro/StatusBadge";
import { getJobImageUrls, getJobPreviewUrls } from "@/services/jobs";
import { getPipeline } from "@/services/pipeline";
import { buildUrl } from "@/services/api";
import { useJobExports } from "@/hooks/useJobExports";
import {
  CLEANUP_STATUS_WORDS,
  cleanupExportStatus,
  downloadLinks,
  effectiveViewerTab,
  viewerTabs,
  selectViewerMesh,
  viewerJobs,
} from "@/lib/meshSelection";
import { useAppStore } from "@/store/useAppStore";
import type { PipelineStep } from "@/types";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { cn } from "@/lib/utils";
import { Layers, Sun, Aperture, Ruler, Activity } from "lucide-react";
import { MetricsLink, ViewerTechSummary } from "@/components/metrics/JobTechSummary";
import { useJobMetrics } from "@/hooks/useJobMetrics";
import type { MeshVariant } from "@/services/exports";

export const Route = createFileRoute("/viewer")({
  component: ViewerPage,
  head: () => ({
    meta: [
      { title: "Viewer — NeuralCanvas" },
      {
        name: "description",
        content: "Inspect reconstructed meshes and their source images.",
      },
    ],
  }),
});

function ViewerPage() {
  const jobs = useAppStore((s) => s.jobs);
  const viewer = useAppStore((s) => s.viewer);
  const settings = useAppStore((s) => s.settings);
  const setViewer = useAppStore((s) => s.setViewer);
  const [jobPipeline, setJobPipeline] = useState<PipelineStep[]>([]);
  const backgroundRemovalDone = jobPipeline.find((step) => step.id === 2)?.status === "completed";
  const listedJobs = viewerJobs(jobs);
  const selectedJob =
    listedJobs.find((j) => j.id === viewer.selectedJobId) ?? listedJobs[0] ?? null;
  const tab = effectiveViewerTab(selectedJob, viewer.imageSource, { maskedSupported: !CLOUD_MODE });
  const imageSource = tab;
  const displayUrls =
    selectedJob && tab !== "model"
      ? tab === "masked"
        ? getJobImageUrls(selectedJob, settings.backendUrl, "masked")
        : getJobPreviewUrls(selectedJob, settings.backendUrl)
      : [];
  const exportsState = useJobExports(selectedJob?.id ?? null);
  const jobMetrics = useJobMetrics(selectedJob?.id ?? null);
  const [displayedVariant, setDisplayedVariant] = useState<MeshVariant | null>(null);
  // The 3D view reports its variant while mounted; a different job starts from its default.
  useEffect(() => setDisplayedVariant(null), [selectedJob?.id]);
  const viewerMesh = selectViewerMesh(exportsState.manifest);
  const links = downloadLinks(exportsState.manifest, viewerMesh?.variant ?? null);
  const cleanupStatus = cleanupExportStatus(selectedJob, exportsState.manifest);
  const originalLinks = downloadLinks(exportsState.manifest, "original");
  const hasImages = (selectedJob?.imageCount ?? 0) > 0;
  const hasMesh = Boolean(selectedJob?.meshPath);
  const tabs = viewerTabs({ hasMesh, hasImages, backgroundRemovalDone, cloudMode: CLOUD_MODE });
  const tabNote = tabs.find((t) => t.reason)?.reason ?? null;

  // Keyed on the id, not the job object: job polling replaces the object on every refresh,
  // and the pipeline only needs refetching when a different job is selected.
  const selectedJobId = selectedJob?.id ?? null;
  useEffect(() => {
    if (!selectedJobId) {
      setJobPipeline([]);
      return;
    }
    let active = true;
    void getPipeline(selectedJobId, settings.backendUrl).then((steps) => {
      if (active) setJobPipeline(steps);
    });
    return () => {
      active = false;
    };
  }, [selectedJobId, settings.backendUrl]);

  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        eyebrow="Model & imagery"
        title="Viewer"
        description="Inspect reconstructed meshes and the source imagery behind them."
        actions={
          <>
            <ButtonPro
              variant="outline"
              reason={
                tab === "model" && hasMesh ? undefined : "Open a job's 3D model to take a snapshot"
              }
              onClick={() => saveSnapshot(selectedJob?.id ?? "model")}
            >
              Snapshot
            </ButtonPro>
            {links.glb ? (
              <a
                href={buildUrl(links.glb, settings.backendUrl)}
                download
                className="inline-flex h-9 items-center gap-2 rounded-sm border border-bronze/60 bg-gradient-to-b from-bronze/24 to-bronze/8 px-3.5 text-sm font-semibold uppercase tracking-[0.07em] text-bronze transition-colors hover:border-bronze/85 hover:from-bronze/32 hover:to-bronze/14"
              >
                Export mesh
              </a>
            ) : (
              <ButtonPro variant="bronze" reason="No exported mesh for this job yet">
                Export mesh
              </ButtonPro>
            )}
          </>
        }
      />

      {/* Phones and tablets: the 3D view first, then the job list, then the inspector. */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-0 lg:grid-cols-[260px_1fr_300px]">
        <div className="hairline-b order-2 flex max-h-64 flex-col bg-surface/40 lg:order-none lg:max-h-none lg:border-b-0 lg:hairline-r">
          <div className="hairline-b nc-panel-header px-4 py-3">
            <div className="label-caps">Jobs · {listedJobs.length}</div>
          </div>
          <div className="flex-1 overflow-y-auto p-2">
            {listedJobs.length === 0 ? (
              <EmptyState
                title="Nothing to view yet"
                description="Upload images or generate a mesh for a job to view it here."
                className="py-8"
              />
            ) : (
              listedJobs.map((j) => (
                <button
                  key={j.id}
                  onClick={() =>
                    setViewer({
                      selectedJobId: j.id,
                      displayState: "empty",
                    })
                  }
                  className={cn(
                    "nc-lift mb-1.5 flex w-full items-center gap-3 rounded-sm border p-2.5 text-left",
                    selectedJob?.id === j.id
                      ? "border-selected/45 bg-selected/8"
                      : "border-transparent hover:bg-surface-2",
                  )}
                >
                  <div className="grid h-10 w-10 shrink-0 place-items-center rounded-sm border border-border bg-surface-3">
                    <span className="mono text-2xs text-bronze">{j.imageCount ?? 0}</span>
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="mono truncate text-sm text-ivory">{j.id}</div>
                    <div className="truncate text-xs text-muted-foreground">{j.name}</div>
                  </div>
                </button>
              ))
            )}
          </div>
        </div>

        <div className="order-1 flex h-[min(65dvh,560px)] min-h-80 min-w-0 flex-col bg-viewport lg:order-none lg:h-auto lg:min-h-0">
          <div className="hairline-b nc-panel-header flex h-11 shrink-0 items-center justify-between gap-3 bg-surface/60 px-3">
            <div className="mono min-w-0 truncate text-2xs uppercase tracking-widest text-subtle">
              {selectedJob
                ? `${selectedJob.id} · ${selectedJob.imageCount ?? 0} images${hasMesh ? " · mesh" : ""}`
                : "No job selected"}
            </div>
            <div
              role="tablist"
              aria-label="Viewer content"
              className="flex shrink-0 items-center gap-1 rounded-sm border border-border bg-surface-2 p-0.5"
            >
              {tabs.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={tab === t.id}
                  onClick={() => setViewer({ imageSource: t.id })}
                  disabled={!t.enabled}
                  title={t.reason ?? undefined}
                  className={cn(
                    "mono rounded-[4px] px-2 py-1 text-2xs whitespace-nowrap uppercase tracking-[0.1em] transition-colors duration-150 pointer-coarse:px-2.5 pointer-coarse:py-2",
                    tab === t.id
                      ? "bg-selected/15 text-selected"
                      : "text-muted-foreground hover:text-ivory",
                    !t.enabled && "cursor-not-allowed opacity-50",
                  )}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </div>
          <div className="relative min-h-0 flex-1">
            {tab === "model" ? (
              <ThreeViewer
                className="absolute inset-0"
                jobId={selectedJob?.id ?? null}
                jobLabel={selectedJob ? `${selectedJob.id} · ${selectedJob.name}` : undefined}
                manifest={exportsState.manifest}
                manifestStatus={exportsState.status}
                manifestError={exportsState.error}
                onRetry={exportsState.reload}
                onVariantChange={setDisplayedVariant}
              />
            ) : selectedJob && displayUrls.length > 0 ? (
              <div className="absolute inset-0 flex flex-col">
                <div className="flex-1 overflow-y-auto p-4">
                  {tabNote && (
                    <p className="mono mb-3 text-xs text-subtle" role="note">
                      {tabNote}
                    </p>
                  )}
                  <div className="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-4">
                    {displayUrls.map((url, index) => (
                      <div
                        key={url}
                        className="overflow-hidden rounded-sm border border-border bg-surface-3"
                      >
                        <img
                          src={url}
                          alt={selectedJob.imageFilenames?.[index] ?? `Image ${index + 1}`}
                          className={cn(
                            "aspect-square w-full object-cover",
                            imageSource === "masked" &&
                              "bg-[repeating-conic-gradient(var(--surface-3)_0%_25%,var(--surface-2)_0%_50%)] bg-[length:16px_16px]",
                          )}
                        />
                        <div className="mono truncate px-2 py-1 text-2xs text-muted-foreground">
                          {selectedJob.imageFilenames?.[index] ?? `Image ${index + 1}`}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            ) : (
              <EmptyState
                title="No images"
                description="This job has no uploaded images."
                className="py-8"
              />
            )}
          </div>
        </div>

        <div className="order-3 flex flex-col bg-surface/40 lg:order-none lg:overflow-y-auto lg:hairline-l">
          <div className="hairline-b nc-panel-header px-4 py-3">
            <div className="label-caps">Inspector</div>
            {selectedJob ? (
              <>
                <div className="mono mt-1 text-base text-ivory">{selectedJob.name}</div>
                <StatusBadge status={selectedJob.status} className="mt-2" />
              </>
            ) : (
              <div className="mono mt-1 text-base text-muted-foreground">No selection</div>
            )}
          </div>

          {!selectedJob ? (
            <EmptyState
              title="No model loaded"
              description="Upload images and complete a reconstruction to preview a mesh."
              className="py-8"
            />
          ) : (
            <>
              <Section title="Mesh" icon={Layers}>
                <Kv k="Default mesh" v={viewerMesh ? viewerMesh.variant : "—"} />
                <Kv
                  k="Cleanup"
                  v={
                    cleanupStatus?.short ??
                    (selectedJob.meshCleanupStatus
                      ? CLEANUP_STATUS_WORDS[selectedJob.meshCleanupStatus]
                      : "Not run")
                  }
                />
                <Kv
                  k="Stage 5 size"
                  v={
                    selectedJob.triangleCount
                      ? `${selectedJob.vertexCount?.toLocaleString()} v · ${selectedJob.triangleCount.toLocaleString()} f`
                      : "—"
                  }
                />
              </Section>

              <Section title="Technical" icon={Activity}>
                <ViewerTechSummary
                  metrics={jobMetrics.metrics}
                  status={jobMetrics.status}
                  error={jobMetrics.error}
                  displayed={displayedVariant ?? viewerMesh?.variant ?? null}
                />
                <MetricsLink jobId={selectedJob.id} className="pt-1" />
              </Section>

              <Section title="Source Images" icon={Layers}>
                <Kv k="Count" v={String(selectedJob.imageCount ?? 0)} />
                <Kv k="Uploaded" v={selectedJob.uploadedAt ?? "—"} />
              </Section>

              <Section title="Materials" icon={Sun}>
                <Kv k="Base Color" v="—" />
                <Kv k="Roughness" v="—" />
                <Kv k="Metalness" v="—" />
                <Kv k="Textures" v="—" />
              </Section>

              <Section title="Reconstruction" icon={Aperture}>
                <Kv k="Engine" v={selectedJob.engine} />
                <Kv k="Source Images" v={String(selectedJob.imageCount ?? 0)} />
                <Kv
                  k="Iterations"
                  v={
                    selectedJob.trainingMetrics?.totalSteps != null
                      ? selectedJob.trainingMetrics.totalSteps.toLocaleString("en-US")
                      : "N/A"
                  }
                />
                <Kv
                  k="PSNR"
                  v={
                    selectedJob.psnrDb != null
                      ? `${selectedJob.psnrDb.toFixed(2)} dB`
                      : "Not evaluated"
                  }
                />
                <Kv k="Training Time" v={selectedJob.duration ?? "N/A"} />
              </Section>

              <Section title="Export" icon={Ruler}>
                <div className="mb-2 text-xs text-muted-foreground">
                  {cleanupStatus ? (
                    <>
                      <div
                        className={cn(
                          ["rejected", "failed", "unavailable"].includes(cleanupStatus.state) &&
                            "text-warning",
                        )}
                        data-cleanup-state={cleanupStatus.state}
                      >
                        {cleanupStatus.label}
                      </div>
                      {cleanupStatus.details.length > 0 && (
                        <details className="mt-1">
                          <summary className="cursor-pointer select-none hover:text-ivory">
                            Details
                          </summary>
                          <ul className="mono mt-1 space-y-1 break-words text-2xs leading-snug">
                            {cleanupStatus.details.map((detail) => (
                              <li key={detail}>{detail}</li>
                            ))}
                          </ul>
                        </details>
                      )}
                    </>
                  ) : exportsState.status === "loading" ? (
                    "Checking exports…"
                  ) : (
                    "No mesh available yet."
                  )}
                </div>
                <div className="grid grid-cols-3 gap-1.5">
                  {(["glb", "obj", "ply"] as const).map((fmt) =>
                    links[fmt] ? (
                      <a
                        key={fmt}
                        href={buildUrl(links[fmt]!, settings.backendUrl)}
                        download
                        className="mono grid h-7 place-items-center rounded-sm border border-border bg-surface-2 text-xs uppercase text-ivory hover:border-border-strong hover:bg-surface-3"
                      >
                        {fmt}
                      </a>
                    ) : (
                      <button
                        key={fmt}
                        type="button"
                        disabled
                        title={`No ${fmt.toUpperCase()} file for this job yet`}
                        className="mono h-7 cursor-not-allowed rounded-sm border border-border bg-surface-2 text-xs uppercase text-muted-foreground opacity-50"
                      >
                        {fmt}
                      </button>
                    ),
                  )}
                </div>
                <p className="mt-2 text-2xs text-subtle">
                  NeuralCanvas exports GLB, OBJ and PLY (vertex colours, no textures).
                </p>
                {viewerMesh?.variant === "cleaned" && Object.keys(originalLinks).length > 0 && (
                  <div className="mt-2 flex items-center gap-2 text-xs text-muted-foreground">
                    Original:
                    {(["glb", "obj", "ply"] as const).map((fmt) =>
                      originalLinks[fmt] ? (
                        <a
                          key={fmt}
                          href={buildUrl(originalLinks[fmt]!, settings.backendUrl)}
                          download
                          className="mono uppercase text-violet hover:underline"
                        >
                          {fmt}
                        </a>
                      ) : null,
                    )}
                  </div>
                )}
              </Section>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

function Section({
  title,
  icon: Icon,
  children,
}: {
  title: string;
  icon: React.ComponentType<{ className?: string; strokeWidth?: number }>;
  children: React.ReactNode;
}) {
  return (
    <div className="hairline-b px-4 py-3.5">
      <div className="mb-2.5 flex items-center gap-2 label-caps">
        <Icon className="h-3.5 w-3.5 text-teal" strokeWidth={1.6} />
        {title}
      </div>
      <div className="space-y-2">{children}</div>
    </div>
  );
}

function Kv({ k, v }: { k: string; v: string }) {
  return (
    <div className="flex items-center justify-between gap-3 text-sm">
      <span className="shrink-0 text-subtle">{k}</span>
      <span className="mono min-w-0 truncate text-right text-ivory" title={v}>
        {v}
      </span>
    </div>
  );
}

/** Save the current 3D view as a PNG (the canvas keeps its drawing buffer for this). */
function saveSnapshot(jobId: string) {
  const canvas = document.querySelector<HTMLCanvasElement>('[data-testid="mesh-canvas"] canvas');
  if (!canvas) {
    toast.error("No 3D view to capture", { description: "Wait for the model to finish loading." });
    return;
  }
  canvas.toBlob((blob) => {
    if (!blob) {
      toast.error("Snapshot failed", { description: "The browser could not encode the image." });
      return;
    }
    downloadBlob(`${jobId}-snapshot.png`, blob);
    toast.success("Snapshot saved");
  }, "image/png");
}

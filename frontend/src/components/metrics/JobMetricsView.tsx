import { Camera, Cpu, Gauge, Layers, ShieldCheck, Timer } from "lucide-react";
import { BarRows } from "@/components/metrics/BarRows";
import { LossChart } from "@/components/metrics/LossChart";
import {
  Callout,
  Kv,
  KvList,
  MetricSection,
  MetricTile,
  SourceNote,
  SubHeading,
  type Accent,
} from "@/components/metrics/MetricBits";
import {
  NOT_EVALUATED,
  NOT_RECORDED,
  cleanupOutcome,
  formatCount,
  formatLossValue,
  formatPct,
  formatSeconds,
  formatSize,
  formatVram,
  lossPoints,
  stageBars,
  type ClippingMetrics,
  type JobMetricsApi,
  type TopologyCounts,
} from "@/lib/jobMetrics";
import { CLIPPING_VERDICT_WORDS } from "@/components/metrics/verdicts";
import { cn } from "@/lib/utils";

export const HINTS = {
  psnr: "Peak signal-to-noise ratio, in dB: how closely rendered views match real photos the model was not trained on. Higher is better.",
  ssim: "Structural similarity (0–1): how closely the structure of rendered views matches held-out photos. Higher is better.",
  lpips:
    "Learned perceptual image patch similarity: a perceptual difference between renders and held-out photos. Lower is better.",
  loss: "Instant-NGP's training loss: a moving average of the colour error on the training photos' rays. It shows how well the model fits the photos it learns from, not how well it renders new views.",
  registration:
    "Share of the background-removed photos that COLMAP placed in the 3D camera reconstruction. Unregistered photos are not used for training.",
  reprojection:
    "COLMAP's mean reprojection error: how far, in pixels, reconstructed 3D points land from the image features they came from. Lower is better; under about 1 px is typical for a good solve.",
  sparse:
    "3D points COLMAP triangulated while estimating the cameras (a sparse point cloud, not the final model).",
  track: "Average number of photos that see each sparse point.",
  observations: "Average number of matched feature points per registered photo.",
  throughput:
    "Training steps per second, averaged over the run (Instant-NGP does not report rays per second).",
  vram: "Peak GPU memory used by the training process, sampled with nvidia-smi.",
  openEdges:
    "Edges that belong to only one triangle: the rim of a hole or of a cut-open surface. A closed surface has none.",
  nonManifold:
    "Edges shared by more than two triangles. They break many 3D tools and printers. Stage 5 meshes normally have none.",
  components: "Separate, unconnected pieces in the mesh.",
  largest:
    "Share of all triangles that belong to the largest connected piece (usually the object).",
  degenerate:
    "Zero-area (sliver) triangles in the Stage 5 mesh, counted by cleanup's repair step. Cleanup keeps them when removing them would open holes.",
  clearance:
    "Smallest distance, in marching-cubes grid cells, between the main piece and the extraction box. 0 means it touches the box.",
} as const;

const OUTCOME_ACCENT: Record<string, Accent> = {
  success: "success",
  warning: "warning",
  destructive: "destructive",
  muted: "teal",
};

function dateTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? null
    : date.toLocaleString("en-GB", {
        year: "numeric",
        month: "short",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
}

export function JobMetricsView({
  metrics,
  jobStatus,
}: {
  metrics: JobMetricsApi;
  jobStatus: string;
}) {
  return (
    <div className="space-y-4">
      <QualitySection metrics={metrics} jobStatus={jobStatus} />
      <DatasetSection metrics={metrics} />
      <TrainingSection metrics={metrics} />
      <PerformanceSection metrics={metrics} />
      <MeshSection metrics={metrics} />
      <CleanupExportSection metrics={metrics} />
    </div>
  );
}

// --- A. quality ---------------------------------------------------------------------------------

function QualitySection({ metrics, jobStatus }: { metrics: JobMetricsApi; jobStatus: string }) {
  const { quality, training } = metrics;
  const points = lossPoints(metrics);
  const lossMissing =
    metrics.performance.stages[3]?.status === "completed"
      ? NOT_RECORDED
      : jobStatus === "running"
        ? "Available after training"
        : "Not trained";
  return (
    <MetricSection
      id="quality"
      title="Reconstruction quality & evaluation"
      icon={Gauge}
      accent="violet"
      summary={`PSNR / SSIM / LPIPS: ${NOT_EVALUATED.toLowerCase()} · final training loss ${formatLossValue(training.final_loss) ?? "—"}`}
    >
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MetricTile label="PSNR" value={null} missing={NOT_EVALUATED} hint={HINTS.psnr} />
        <MetricTile label="SSIM" value={null} missing={NOT_EVALUATED} hint={HINTS.ssim} />
        <MetricTile label="LPIPS" value={null} missing={NOT_EVALUATED} hint={HINTS.lpips} />
        <MetricTile
          label="Final training loss"
          value={formatLossValue(training.final_loss)}
          missing={lossMissing}
          hint={HINTS.loss}
          sub="Training measurement"
        />
      </div>
      <div className="mt-3">
        <Callout tone="violet" title="Why quality is not evaluated">
          {quality.not_evaluated_reason} Evaluation images: {quality.evaluation_images}.
        </Callout>
      </div>

      <SubHeading hint={HINTS.loss}>Training loss by step</SubHeading>
      {points.length >= 2 ? (
        <>
          <LossChart
            points={points}
            title="Instant-NGP training loss by training step (log scale)"
          />
          <SourceNote
            source={training.loss_history?.source}
            extra="Log scale; sampled at up to 200 evenly spaced steps"
          />
        </>
      ) : (
        <p className="text-sm text-subtle">
          {lossMissing === NOT_RECORDED
            ? "No loss history was recorded for this job, and its training log could not be read."
            : `${lossMissing}.`}
        </p>
      )}
    </MetricSection>
  );
}

// --- B. dataset & COLMAP ------------------------------------------------------------------------

function DatasetSection({ metrics }: { metrics: JobMetricsApi }) {
  const { dataset } = metrics;
  const removal = dataset.background_removal;
  const camera = dataset.camera;
  const cameras = camera?.cameras ?? [];
  const cameraFailed = camera?.status === "failed";
  return (
    <MetricSection
      id="dataset"
      title="Dataset & camera estimation"
      icon={Camera}
      accent="teal"
      summary={`${dataset.uploaded_images} photos · registration ${formatPct(dataset.registration_pct) ?? "—"}`}
    >
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MetricTile label="Photos uploaded" value={formatCount(dataset.uploaded_images)} />
        <MetricTile
          label="Registered"
          value={
            dataset.registered_images !== null && dataset.eligible_images !== null
              ? `${dataset.registered_images} / ${dataset.eligible_images}`
              : formatCount(dataset.registered_images)
          }
          missing="Not estimated"
          hint={HINTS.registration}
        />
        <MetricTile
          label="Registration"
          value={formatPct(dataset.registration_pct)}
          missing={dataset.registered_images === null ? "Not estimated" : NOT_RECORDED}
          hint={HINTS.registration}
          accent={
            dataset.registration_pct === null
              ? undefined
              : dataset.registration_pct >= 90
                ? "success"
                : dataset.registration_pct >= 60
                  ? "warning"
                  : "destructive"
          }
        />
        <MetricTile
          label="Mean reprojection error"
          value={
            camera?.mean_reprojection_error_px != null
              ? `${camera.mean_reprojection_error_px.toFixed(3)} px`
              : null
          }
          missing={dataset.registered_images === null ? "Not estimated" : NOT_RECORDED}
          hint={HINTS.reprojection}
        />
      </div>
      {cameraFailed && (
        <div className="mt-3">
          <Callout tone="destructive" title="Camera estimation failed">
            COLMAP registered {dataset.registered_images ?? 0} of {dataset.eligible_images ?? "?"}{" "}
            photos, which is not enough to continue. Retake overlapping photos from more directions.
          </Callout>
        </div>
      )}
      <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-x-8 lg:grid-cols-2">
        <div>
          <SubHeading>Photos</SubHeading>
          <KvList>
            <Kv label="Uploaded" value={formatCount(dataset.uploaded_images)} />
            <Kv
              label="Dataset size"
              value={formatSize(dataset.dataset_bytes)}
              missing="Not available"
            />
            <Kv
              label="Background removed"
              value={removal ? formatCount(removal.processed) : null}
              missing="Not run"
            />
            <Kv
              label="Background removal failures"
              value={removal?.failed != null ? formatCount(removal.failed) : null}
              missing={removal ? NOT_RECORDED : "Not run"}
            />
            <Kv
              label="Not registered"
              value={formatCount(dataset.unregistered_images)}
              missing={dataset.registered_images === null ? "Not estimated" : NOT_RECORDED}
              hint="Background-removed photos COLMAP could not place; they are left out of training."
            />
          </KvList>
          {removal && <SourceNote source={removal.source} />}
        </div>
        <div>
          <SubHeading>COLMAP reconstruction</SubHeading>
          <KvList>
            <Kv
              label="Reconstructed cameras"
              value={formatCount(dataset.registered_images)}
              missing="Not estimated"
              hint="One camera pose per registered photo."
            />
            <Kv
              label="Sparse points"
              value={formatCount(camera?.sparse_points)}
              hint={HINTS.sparse}
            />
            <Kv
              label="Mean track length"
              value={camera?.mean_track_length != null ? camera.mean_track_length.toFixed(2) : null}
              hint={HINTS.track}
            />
            <Kv
              label="Observations per photo"
              value={
                camera?.mean_observations_per_image != null
                  ? Math.round(camera.mean_observations_per_image).toLocaleString("en-US")
                  : null
              }
              hint={HINTS.observations}
            />
            <Kv
              label="Camera model · resolution"
              value={
                cameras.length > 0
                  ? cameras.map((c) => `${c.model} · ${c.width}×${c.height}`).join(", ")
                  : null
              }
              hint="The camera model COLMAP fitted and the image size it used (the background-removed photos)."
            />
          </KvList>
          {camera && <SourceNote source={camera.source} />}
        </div>
      </div>
    </MetricSection>
  );
}

// --- C. training --------------------------------------------------------------------------------

function TrainingSection({ metrics }: { metrics: JobMetricsApi }) {
  const { training, configuration } = metrics;
  const hw = training.hardware;
  const trained = metrics.performance.stages[3]?.status === "completed";
  const missing = trained ? NOT_RECORDED : "Not trained";
  return (
    <MetricSection
      id="training"
      title="Neural reconstruction (Instant-NGP)"
      icon={Cpu}
      accent="bronze"
      summary={`${training.engine} · ${formatSeconds(training.duration_seconds) ?? "—"} · ${
        training.mean_steps_per_second != null
          ? `${training.mean_steps_per_second.toFixed(1)} steps/s`
          : "—"
      }`}
    >
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MetricTile
          label="Training time"
          value={formatSeconds(training.duration_seconds)}
          missing={missing}
        />
        <MetricTile
          label="Throughput"
          value={
            training.mean_steps_per_second != null
              ? `${training.mean_steps_per_second.toFixed(1)} steps/s`
              : null
          }
          missing={missing}
          hint={HINTS.throughput}
        />
        <MetricTile
          label="Peak VRAM"
          value={formatVram(training.peak_vram_mib)}
          missing={missing}
          hint={HINTS.vram}
        />
        <MetricTile
          label="Checkpoints"
          value={formatCount(training.checkpoints)}
          missing={missing}
        />
      </div>
      <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-x-8 lg:grid-cols-2">
        <div>
          <SubHeading>Measured during training</SubHeading>
          <KvList>
            <Kv label="Engine" value={training.engine} />
            <Kv
              label="Steps completed"
              value={
                training.steps_completed != null
                  ? `${formatCount(training.steps_completed)}${training.configured_steps ? ` / ${formatCount(training.configured_steps)}` : ""}`
                  : null
              }
              missing={missing}
              hint="The last step Instant-NGP's progress bar reported, out of the steps that run was started with."
            />
            <Kv
              label="Final training loss"
              value={formatLossValue(training.final_loss)}
              missing={missing}
              hint={HINTS.loss}
            />
            <Kv
              label="GPU"
              value={hw?.gpu ?? null}
              hint="Recorded when training started (runs from this version on)."
            />
            <Kv label="Driver" value={hw?.driver ?? null} />
            <Kv label="CUDA" value={hw?.cuda ?? null} />
          </KvList>
          {training.source && <SourceNote source={training.source} />}
        </div>
        <div>
          <SubHeading hint="The backend's current settings. They apply to new runs and may differ from what an older job used.">
            Current configuration
          </SubHeading>
          <KvList>
            <Kv
              label="Training steps"
              value={formatCount(configuration.training_steps)}
              kind="configured"
            />
            <Kv
              label="Mesh grid resolution"
              value={`${configuration.mesh_resolution}³`}
              kind="configured"
            />
            <Kv
              label="Density threshold"
              value={String(configuration.mesh_density_threshold)}
              kind="configured"
            />
          </KvList>
        </div>
      </div>
    </MetricSection>
  );
}

// --- D. performance -----------------------------------------------------------------------------

function PerformanceSection({ metrics }: { metrics: JobMetricsApi }) {
  const { performance } = metrics;
  const bars = stageBars(performance);
  const anyTimed = bars.some((bar) => bar.seconds !== null);
  return (
    <MetricSection
      id="performance"
      title="Pipeline performance"
      icon={Timer}
      accent="teal"
      summary={`Processing ${formatSeconds(performance.processing_seconds) ?? NOT_RECORDED.toLowerCase()}${
        performance.slowest_stage ? ` · slowest: ${performance.slowest_stage.name}` : ""
      }`}
    >
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
        <MetricTile
          label="Processing time"
          value={formatSeconds(performance.processing_seconds)}
          missing={performance.complete ? NOT_RECORDED : "Incomplete"}
          hint="Sum of the run times of stages 2–7. Upload is not timed (photos can arrive over days), and idle time between runs is not counted."
          sub={
            !performance.complete && performance.measured_seconds != null
              ? `${formatSeconds(performance.measured_seconds)} measured so far`
              : undefined
          }
        />
        <MetricTile
          label="Slowest stage"
          value={performance.slowest_stage?.name ?? null}
          sub={formatSeconds(performance.slowest_stage?.duration_seconds) ?? undefined}
          accent="bronze"
        />
        <MetricTile
          label="Timed stages"
          value={`${performance.timed_stage_ids.length} / 6`}
          hint="Stages 2–7 with a recorded start and end time. Runs before stage timing was recorded show Not recorded."
        />
      </div>

      <SubHeading>Stage durations</SubHeading>
      {anyTimed ? (
        <BarRows
          ariaLabel="Run time of each pipeline stage"
          rows={bars.map((bar) => ({
            key: bar.id,
            label: `${bar.id} · ${bar.name}`,
            share: bar.share,
            valueText: bar.label,
            highlight: bar.slowest,
            badge: bar.slowest ? "Slowest" : undefined,
          }))}
        />
      ) : (
        <p className="text-sm text-subtle">
          No stage of this job recorded start and end times, so durations cannot be shown. They are
          not estimated.
        </p>
      )}

      <div className="mt-4 overflow-x-auto rounded-sm border border-border">
        <table className="w-full min-w-[560px] text-sm">
          <thead className="bg-surface/60 text-2xs uppercase tracking-widest text-subtle">
            <tr>
              <th className="px-3 py-2 text-left">Stage</th>
              <th className="px-3 py-2 text-left">Status</th>
              <th className="px-3 py-2 text-left">Started</th>
              <th className="px-3 py-2 text-left">Finished</th>
              <th className="px-3 py-2 text-right">Duration</th>
            </tr>
          </thead>
          <tbody className="mono text-xs" style={{ fontVariantNumeric: "tabular-nums" }}>
            {performance.stages.map((stage) => (
              <tr key={stage.id} className="hairline-b last:border-0">
                <td className="px-3 py-1.5 text-ivory">
                  {stage.id} · {stage.name}
                </td>
                <td className="px-3 py-1.5 text-muted-foreground">{stage.status}</td>
                <td className="px-3 py-1.5 text-muted-foreground">
                  {dateTime(stage.started_at) ?? (stage.id === 1 ? "Not timed" : "—")}
                </td>
                <td className="px-3 py-1.5 text-muted-foreground">
                  {dateTime(stage.completed_at) ?? "—"}
                </td>
                <td className="px-3 py-1.5 text-right text-ivory">
                  {formatSeconds(stage.duration_seconds) ??
                    (stage.status === "completed" && stage.id !== 1 ? NOT_RECORDED : "—")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </MetricSection>
  );
}

// --- E. mesh ------------------------------------------------------------------------------------

export function ClippingVerdict({ clipping }: { clipping: ClippingMetrics }) {
  const words = CLIPPING_VERDICT_WORDS[clipping.verdict] ?? {
    label: clipping.verdict,
    tone: "teal" as Accent,
  };
  return (
    <span className="inline-flex items-center gap-1.5">
      <span
        aria-hidden
        className={cn(
          "h-2 w-2 rounded-full",
          words.tone === "success"
            ? "bg-success"
            : words.tone === "warning"
              ? "bg-warning"
              : words.tone === "destructive"
                ? "bg-destructive"
                : "bg-teal",
        )}
      />
      {words.label}
    </span>
  );
}

function MeshSection({ metrics }: { metrics: JobMetricsApi }) {
  const { mesh } = metrics;
  const diag = mesh.diagnostics;
  const hasMesh = mesh.raw !== null;
  const missing = hasMesh ? NOT_RECORDED : "No mesh yet";
  return (
    <MetricSection
      id="mesh"
      title="Mesh generation & quality"
      icon={Layers}
      accent="violet"
      summary={
        hasMesh
          ? `${formatCount(mesh.raw?.faces) ?? "?"} faces · clipping check: ${
              diag ? (CLIPPING_VERDICT_WORDS[diag.verdict]?.label ?? diag.verdict) : "not recorded"
            }`
          : "No mesh yet"
      }
    >
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MetricTile
          label="Raw vertices"
          value={formatCount(mesh.raw?.vertices)}
          missing={missing}
        />
        <MetricTile label="Raw faces" value={formatCount(mesh.raw?.faces)} missing={missing} />
        <MetricTile
          label="Open edges"
          value={formatCount(diag?.open_edges)}
          missing={missing}
          hint={HINTS.openEdges}
        />
        <MetricTile
          label="Non-manifold edges"
          value={formatCount(diag?.nonmanifold_edges)}
          missing={missing}
          hint={HINTS.nonManifold}
        />
      </div>
      <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-x-8 lg:grid-cols-2">
        <div>
          <SubHeading>Extraction</SubHeading>
          <KvList>
            <Kv
              label="Method"
              value={mesh.extraction?.method ?? (hasMesh ? "Marching cubes (Instant-NGP)" : null)}
              missing={missing}
            />
            <Kv
              label="Grid resolution"
              value={mesh.extraction?.resolution ? `${mesh.extraction.resolution}³` : null}
              missing={missing}
              hint="Samples per axis of the marching-cubes grid. Higher captures finer detail and makes larger meshes."
            />
            <Kv
              label="Density threshold"
              value={
                mesh.extraction?.density_threshold != null
                  ? String(mesh.extraction.density_threshold)
                  : null
              }
              missing={missing}
              hint="Density value the surface is drawn at. Lower keeps more faint geometry (and more floaters)."
            />
            <Kv
              label="Extraction bounds"
              value={
                mesh.bounds
                  ? `[${mesh.bounds.lo.map((v) => v.toFixed(2)).join(", ")}] → [${mesh.bounds.hi.map((v) => v.toFixed(2)).join(", ")}]`
                  : null
              }
              missing={missing}
              hint="The axis-aligned box marching cubes ran in (Instant-NGP's training box)."
            />
            <Kv
              label="Surface area"
              value={null}
              missing="Not calculated"
              hint="The pipeline does not measure surface area."
            />
          </KvList>
          {mesh.extraction && <SourceNote source={mesh.extraction.source} />}
          {mesh.raw && <SourceNote source={mesh.raw.source} />}
        </div>
        <div>
          <SubHeading hint="Checks whether the mesh was cut open by the extraction box, using the open edges that lie on its faces.">
            Clipping & topology diagnostics
          </SubHeading>
          <KvList>
            <Kv
              label="Clipping check"
              value={diag ? <ClippingVerdict clipping={diag} /> : null}
              missing={missing}
            />
            <Kv
              label="Connected pieces"
              value={formatCount(diag?.components)}
              missing={missing}
              hint={HINTS.components}
            />
            <Kv
              label="Largest piece"
              value={formatPct(diag?.largest_component_pct, 2)}
              missing={missing}
              hint={HINTS.largest}
            />
            <Kv
              label="Open edges on the box"
              value={formatCount(diag?.open_edges_on_box)}
              missing={missing}
            />
            <Kv
              label="Floaters cut by the box"
              value={
                diag?.floaters_cut != null
                  ? `${formatCount(diag.floaters_cut)} (${formatCount(diag.floater_faces_cut) ?? "?"} faces)`
                  : null
              }
              missing={missing}
              hint="Small loose pieces touching the box edge. They do not count as clipping the object."
            />
            <Kv
              label="Clearance to box"
              value={diag?.min_clearance_cells != null ? `${diag.min_clearance_cells} cells` : null}
              missing={missing}
              hint={HINTS.clearance}
            />
            <Kv
              label="Degenerate faces"
              value={formatCount(mesh.degenerate_faces)}
              missing={missing}
              hint={HINTS.degenerate}
            />
          </KvList>
          {diag?.reason && <p className="mt-2 text-xs text-muted-foreground">{diag.reason}</p>}
          {diag && <SourceNote source={diag.source} />}
        </div>
      </div>
    </MetricSection>
  );
}

// --- F. cleanup & export ------------------------------------------------------------------------

const TOPOLOGY_ROWS: { key: string; label: string }[] = [
  { key: "input", label: "Stage 5 mesh" },
  { key: "reference_after_floater_removal", label: "After floater removal" },
  { key: "output", label: "Cleaned result" },
];

function TopologyTable({ topology }: { topology: Record<string, TopologyCounts> }) {
  return (
    <div className="overflow-x-auto rounded-sm border border-border">
      <table className="w-full min-w-[480px] text-xs">
        <thead className="bg-surface/60 text-2xs uppercase tracking-widest text-subtle">
          <tr>
            <th className="px-3 py-2 text-left">Mesh</th>
            <th className="px-3 py-2 text-right">Faces</th>
            <th className="px-3 py-2 text-right">Open edges</th>
            <th className="px-3 py-2 text-right">Holes</th>
            <th className="px-3 py-2 text-right">Non-manifold</th>
          </tr>
        </thead>
        <tbody className="mono" style={{ fontVariantNumeric: "tabular-nums" }}>
          {TOPOLOGY_ROWS.filter((row) => topology[row.key]).map((row) => {
            const t = topology[row.key];
            return (
              <tr key={row.key} className="hairline-b last:border-0">
                <td className="px-3 py-1.5 font-sans text-sm text-ivory">{row.label}</td>
                <td className="px-3 py-1.5 text-right">{formatCount(t.faces) ?? "—"}</td>
                <td className="px-3 py-1.5 text-right">{formatCount(t.boundary_edges) ?? "—"}</td>
                <td className="px-3 py-1.5 text-right">{formatCount(t.boundary_loops) ?? "—"}</td>
                <td className="px-3 py-1.5 text-right">
                  {formatCount(t.nonmanifold_edges) ?? "—"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function CleanupExportSection({ metrics }: { metrics: JobMetricsApi }) {
  const { cleanup, export: exp } = metrics;
  const outcome = cleanupOutcome(metrics);
  const variants = (["original", "cleaned"] as const).filter((v) => exp.variants[v]);
  return (
    <MetricSection
      id="cleanup"
      title="Cleanup safety & export"
      icon={ShieldCheck}
      accent={OUTCOME_ACCENT[outcome.tone]}
      summary={`Cleanup: ${outcome.label} · exported: ${exp.preferred ?? "nothing yet"}`}
    >
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <MetricTile label="Cleanup" value={outcome.label} accent={OUTCOME_ACCENT[outcome.tone]} />
        <MetricTile
          label="Exported mesh"
          value={exp.preferred ? (exp.preferred === "cleaned" ? "Cleaned" : "Original") : null}
          missing="Not exported"
          accent={
            exp.preferred === "original" && cleanup.status !== "not_run" ? "warning" : undefined
          }
        />
        <MetricTile
          label="Exported faces"
          value={formatCount(exp.preferred ? exp.variants[exp.preferred]?.faces : null)}
          missing="Not exported"
        />
        <MetricTile
          label="Export"
          value={exp.status === "completed" ? "Complete" : null}
          missing="Not run"
          sub={exp.generated_at ? dateTime(exp.generated_at) : undefined}
        />
      </div>

      <div className="mt-3">
        <Callout
          tone={OUTCOME_ACCENT[outcome.tone]}
          title={
            exp.preferred === "original" && cleanup.status !== "not_run"
              ? "The original mesh is exported"
              : "Cleanup decision"
          }
        >
          {outcome.detail}
          {(cleanup.reasons?.length ?? 0) > 0 && (
            <ul className="mono mt-2 list-disc space-y-1 pl-4 text-xs">
              {cleanup.reasons!.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          )}
        </Callout>
      </div>

      {cleanup.topology && (
        <>
          <SubHeading hint="The safety gate compares open edges, holes and non-manifold edges before and after cleanup. Cleanup must not add holes or non-manifold edges beyond what floater removal alone leaves.">
            Safety-gate topology
          </SubHeading>
          <TopologyTable topology={cleanup.topology} />
        </>
      )}

      <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-x-8 lg:grid-cols-2">
        <div>
          <SubHeading>What cleanup did</SubHeading>
          <KvList>
            <Kv
              label="Floating pieces removed"
              value={
                cleanup.removed?.components_removed != null
                  ? `${formatCount(cleanup.removed.components_removed)} (${formatCount(cleanup.removed.component_faces_removed) ?? "?"} faces)`
                  : null
              }
              missing={cleanup.status === "not_run" ? "Not run" : NOT_RECORDED}
            />
            <Kv
              label="Smoothing"
              value={
                cleanup.smoothing
                  ? cleanup.smoothing.applied
                    ? `Taubin · ${cleanup.smoothing.iterations ?? "?"} iterations`
                    : "Not applied"
                  : null
              }
              missing={cleanup.status === "not_run" ? "Not run" : NOT_RECORDED}
            />
            <Kv
              label="Decimation"
              value={
                cleanup.decimation
                  ? cleanup.decimation.applied
                    ? `${formatCount(cleanup.decimation.faces_before)} → ${formatCount(cleanup.decimation.faces_after)} faces`
                    : "Not needed"
                  : null
              }
              missing={cleanup.status === "not_run" ? "Not run" : NOT_RECORDED}
              hint={cleanup.decimation?.reason ?? undefined}
            />
            <Kv
              label="Result faces"
              value={formatCount(cleanup.output?.faces)}
              missing={cleanup.status === "not_run" ? "Not run" : NOT_RECORDED}
            />
            <Kv
              label="Result watertight"
              value={
                cleanup.output_validation?.watertight === undefined
                  ? null
                  : cleanup.output_validation.watertight
                    ? "Yes"
                    : "No"
              }
              missing={cleanup.status === "not_run" ? "Not run" : NOT_RECORDED}
              hint="Every edge is shared by exactly two triangles (no holes)."
            />
          </KvList>
          {(cleanup.warnings?.length ?? 0) > 0 && (
            <details className="mt-2 text-xs text-muted-foreground">
              <summary className="cursor-pointer select-none hover:text-ivory">
                Cleanup warnings ({cleanup.warnings!.length})
              </summary>
              <ul className="mono mt-1 list-disc space-y-1 pl-4 text-2xs">
                {cleanup.warnings!.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </details>
          )}
        </div>
        <div>
          <SubHeading>Export files</SubHeading>
          {variants.length === 0 ? (
            <p className="text-sm text-subtle">No mesh has been exported yet.</p>
          ) : (
            <div className="overflow-x-auto rounded-sm border border-border">
              <table className="w-full text-xs">
                <thead className="bg-surface/60 text-2xs uppercase tracking-widest text-subtle">
                  <tr>
                    <th className="px-3 py-2 text-left">Mesh</th>
                    <th className="px-3 py-2 text-right">PLY</th>
                    <th className="px-3 py-2 text-right">OBJ</th>
                    <th className="px-3 py-2 text-right">GLB</th>
                    <th className="px-3 py-2 text-right">Faces</th>
                  </tr>
                </thead>
                <tbody className="mono" style={{ fontVariantNumeric: "tabular-nums" }}>
                  {variants.map((name) => {
                    const v = exp.variants[name];
                    const available = Object.values(v.files).some((b) => b != null);
                    return (
                      <tr key={name} className="hairline-b last:border-0">
                        <td className="px-3 py-1.5 font-sans text-sm text-ivory">
                          {name === "cleaned" ? "Cleaned" : "Original"}
                          {exp.preferred === name && (
                            <span className="mono ml-1.5 rounded-sm border border-violet/40 bg-violet/10 px-1 text-[0.625rem] uppercase text-violet">
                              Exported
                            </span>
                          )}
                        </td>
                        {available ? (
                          <>
                            {(["ply", "obj", "glb"] as const).map((fmt) => (
                              <td key={fmt} className="px-3 py-1.5 text-right">
                                {formatSize(v.files[fmt]) ?? "—"}
                              </td>
                            ))}
                            <td className="px-3 py-1.5 text-right">
                              {formatCount(v.faces) ?? "—"}
                            </td>
                          </>
                        ) : (
                          <td colSpan={4} className="px-3 py-1.5 text-right font-sans text-subtle">
                            Not available
                          </td>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          {exp.fallback_reason && cleanup.status !== "not_run" && (
            <p className="mt-2 text-xs text-muted-foreground">
              Cleaned mesh unavailable: {exp.fallback_reason}.
            </p>
          )}
        </div>
      </div>
    </MetricSection>
  );
}

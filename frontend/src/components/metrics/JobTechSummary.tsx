import { Link } from "@tanstack/react-router";
import { ArrowRight } from "lucide-react";
import { ClippingVerdict, HINTS } from "@/components/metrics/JobMetricsView";
import { InfoHint } from "@/components/metrics/MetricBits";
import {
  NOT_EVALUATED,
  NOT_RECORDED,
  cleanupOutcome,
  formatCount,
  formatLossValue,
  formatPct,
  formatSeconds,
  formatVram,
  type JobMetricsApi,
} from "@/lib/jobMetrics";
import type { MetricsStatus } from "@/hooks/useJobMetrics";
import { cn } from "@/lib/utils";

interface Row {
  label: string;
  value: React.ReactNode | null;
  missing?: string;
  hint?: string;
}

function Rows({ rows }: { rows: Row[] }) {
  return (
    <dl className="space-y-1.5">
      {rows.map((row) => (
        <div key={row.label} className="flex items-baseline justify-between gap-3 text-sm">
          <dt className="flex min-w-0 items-center gap-1.5 text-subtle">
            <span className="truncate">{row.label}</span>
            {row.hint && <InfoHint text={row.hint} />}
          </dt>
          <dd
            className={cn(
              "mono min-w-0 truncate text-right",
              row.value !== null ? "text-ivory" : "text-subtle",
            )}
          >
            {row.value ?? row.missing ?? NOT_RECORDED}
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function MetricsLink({ jobId, className }: { jobId: string; className?: string }) {
  return (
    <Link
      to="/jobs/$jobId"
      params={{ jobId }}
      className={cn(
        "inline-flex items-center gap-1 text-xs font-semibold uppercase tracking-[0.07em] text-violet hover:underline",
        className,
      )}
    >
      Full metrics <ArrowRight className="h-3 w-3" />
    </Link>
  );
}

function StateLine({ status, error }: { status: MetricsStatus; error: string | null }) {
  if (status === "loading") return <p className="text-sm text-subtle">Loading metrics…</p>;
  if (status === "error")
    return (
      <p className="text-sm text-warning" role="status">
        Metrics could not be loaded{error ? `: ${error}` : ""}.
      </p>
    );
  return <p className="text-sm text-subtle">No metrics are available for this job.</p>;
}

/** Dashboard: training, performance and dataset headline numbers for the selected job. */
export function DashboardTechSummary({
  metrics,
  status,
  error,
}: {
  metrics: JobMetricsApi | null;
  status: MetricsStatus;
  error: string | null;
}) {
  if (!metrics) return <StateLine status={status} error={error} />;
  const outcome = cleanupOutcome(metrics);
  return (
    <div className="grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
      <Rows
        rows={[
          { label: "PSNR / SSIM", value: null, missing: NOT_EVALUATED, hint: HINTS.psnr },
          {
            label: "Registration",
            value:
              metrics.dataset.registration_pct !== null
                ? `${formatPct(metrics.dataset.registration_pct)} (${metrics.dataset.registered_images}/${metrics.dataset.eligible_images})`
                : null,
            missing: metrics.dataset.registered_images === null ? "Not estimated" : NOT_RECORDED,
            hint: HINTS.registration,
          },
          {
            label: "Reprojection error",
            value:
              metrics.dataset.camera?.mean_reprojection_error_px != null
                ? `${metrics.dataset.camera.mean_reprojection_error_px.toFixed(3)} px`
                : null,
            hint: HINTS.reprojection,
          },
          {
            label: "Sparse points",
            value: formatCount(metrics.dataset.camera?.sparse_points),
            hint: HINTS.sparse,
          },
        ]}
      />
      <Rows
        rows={[
          {
            label: "Processing time",
            value: formatSeconds(metrics.performance.processing_seconds),
          },
          {
            label: "Slowest stage",
            value: metrics.performance.slowest_stage
              ? `${metrics.performance.slowest_stage.name} · ${formatSeconds(metrics.performance.slowest_stage.duration_seconds)}`
              : null,
          },
          {
            label: "Mesh faces (raw)",
            value: formatCount(metrics.mesh.raw?.faces),
            missing: "No mesh yet",
          },
          { label: "Cleanup", value: outcome.label },
        ]}
      />
    </div>
  );
}

/** Viewer: what the displayed mesh is, its geometry and its diagnostics. */
export function ViewerTechSummary({
  metrics,
  status,
  error,
  displayed,
}: {
  metrics: JobMetricsApi | null;
  status: MetricsStatus;
  error: string | null;
  displayed: "cleaned" | "original" | null;
}) {
  if (!metrics) return <StateLine status={status} error={error} />;
  const variant = displayed ? metrics.export.variants[displayed] : undefined;
  const outcome = cleanupOutcome(metrics);
  const diag = displayed === "cleaned" ? metrics.cleanup.output_clipping : metrics.mesh.diagnostics;
  const nonManifold =
    displayed === "cleaned"
      ? (metrics.cleanup.topology?.output?.nonmanifold_edges ?? diag?.nonmanifold_edges ?? null)
      : (diag?.nonmanifold_edges ?? null);
  return (
    <Rows
      rows={[
        {
          label: "Displayed mesh",
          value: displayed
            ? displayed === "cleaned"
              ? "Cleaned (Stage 6)"
              : "Original (Stage 5)"
            : null,
          missing: "None",
        },
        { label: "Vertices", value: formatCount(variant?.vertices) },
        { label: "Faces", value: formatCount(variant?.faces) },
        {
          label: "Clipping check",
          value: diag ? <ClippingVerdict clipping={diag} /> : null,
        },
        { label: "Open edges", value: formatCount(diag?.open_edges), hint: HINTS.openEdges },
        { label: "Non-manifold edges", value: formatCount(nonManifold), hint: HINTS.nonManifold },
        { label: "Cleanup", value: outcome.label },
        {
          label: "Final training loss",
          value: formatLossValue(metrics.training.final_loss),
          hint: HINTS.loss,
        },
        { label: "Peak VRAM", value: formatVram(metrics.training.peak_vram_mib), hint: HINTS.vram },
      ]}
    />
  );
}

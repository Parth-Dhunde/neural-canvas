import { Link, createFileRoute, useRouter } from "@tanstack/react-router";
import { ArrowLeft, Eye, LayoutDashboard, RefreshCw } from "lucide-react";
import { ButtonPro, PageHeader } from "@/components/ui-pro/Panel";
import { EmptyState } from "@/components/ui-pro/EmptyState";
import { StatusBadge } from "@/components/ui-pro/StatusBadge";
import { JobMetricsView } from "@/components/metrics/JobMetricsView";
import { MetricTile } from "@/components/metrics/MetricBits";
import { useJobMetrics } from "@/hooks/useJobMetrics";
import { openExistingJob } from "@/lib/jobActions";
import {
  NOT_EVALUATED,
  cleanupOutcome,
  formatCount,
  formatLossValue,
  formatPct,
  formatSeconds,
} from "@/lib/jobMetrics";
import { useAppStore } from "@/store/useAppStore";

export const Route = createFileRoute("/jobs_/$jobId")({
  component: JobMetricsPage,
  head: ({ params }) => ({
    meta: [
      { title: `${params.jobId} metrics — NeuralCanvas` },
      {
        name: "description",
        content:
          "Reconstruction quality, dataset, training, timing, mesh and cleanup metrics for one job.",
      },
    ],
  }),
});

const SECTIONS = [
  { id: "quality", label: "Quality" },
  { id: "dataset", label: "Dataset" },
  { id: "training", label: "Training" },
  { id: "performance", label: "Performance" },
  { id: "mesh", label: "Mesh" },
  { id: "cleanup", label: "Cleanup & export" },
] as const;

function JobMetricsPage() {
  const { jobId } = Route.useParams();
  const router = useRouter();
  const listed = useAppStore((s) => s.jobs.find((j) => j.id === jobId));
  const backendStatus = useAppStore((s) => s.backendHealth.status);
  const { metrics, job: detail, status, error, reload } = useJobMetrics(jobId);
  const job = detail ?? listed ?? null;
  const offline = backendStatus !== "connected";

  const open = (to: "/" | "/viewer") => {
    void openExistingJob(jobId);
    void router.navigate({ to });
  };

  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        eyebrow="Job metrics"
        title={job?.name && job.name !== jobId ? `${job.name} · ${jobId}` : jobId}
        description="Recorded measurements for this reconstruction, from the photos to the exported mesh. Values that were never measured say so; nothing is estimated."
        actions={
          <>
            <Link
              to="/jobs"
              className="inline-flex h-9 items-center gap-2 rounded-sm px-3 text-sm font-semibold uppercase tracking-[0.07em] text-muted-foreground hover:bg-surface-2 hover:text-ivory"
            >
              <ArrowLeft className="h-3.5 w-3.5" /> Jobs
            </Link>
            <ButtonPro
              variant="outline"
              onClick={() => open("/")}
              reason={offline ? "The backend is not connected" : null}
            >
              <LayoutDashboard className="h-3.5 w-3.5" /> Dashboard
            </ButtonPro>
            <ButtonPro
              variant="outline"
              onClick={() => open("/viewer")}
              reason={offline ? "The backend is not connected" : null}
            >
              <Eye className="h-3.5 w-3.5" /> Viewer
            </ButtonPro>
          </>
        }
      />

      <div className="space-y-4 p-4 sm:p-6">
        {status === "error" && !metrics ? (
          <div className="panel p-6">
            <EmptyState
              title={
                error?.includes("404") || error?.toLowerCase().includes("not found")
                  ? "Job not found"
                  : "Metrics could not be loaded"
              }
              description={
                error?.includes("404") || error?.toLowerCase().includes("not found")
                  ? `There is no job called ${jobId}. It may have been deleted.`
                  : `${error ?? "The backend did not answer."} Metrics are stored with the job, so they come back once the backend is reachable.`
              }
              action={
                <ButtonPro variant="outline" onClick={reload}>
                  <RefreshCw className="h-3.5 w-3.5" /> Try again
                </ButtonPro>
              }
            />
          </div>
        ) : !metrics ? (
          <div className="panel p-6" aria-busy={status === "loading"}>
            {status === "loading" ? (
              <div className="space-y-3">
                <div className="h-5 w-48 animate-pulse rounded-sm bg-surface-3" />
                <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                  {[0, 1, 2, 3].map((i) => (
                    <div key={i} className="h-20 animate-pulse rounded-sm bg-surface-2" />
                  ))}
                </div>
                <p className="text-sm text-subtle">Loading metrics…</p>
              </div>
            ) : (
              <EmptyState
                title="No metrics for this job"
                description="The backend did not return metrics for this job. In cloud mode they appear once the GPU workstation has worked on it."
              />
            )}
          </div>
        ) : (
          <>
            <div className="panel flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
              {job && <StatusBadge status={job.status} />}
              <span className="mono text-xs text-subtle">{metrics.training.engine}</span>
              <nav aria-label="Metric categories" className="flex flex-wrap gap-1 sm:ml-auto">
                {SECTIONS.map((s) => (
                  <a
                    key={s.id}
                    href={`#${s.id}`}
                    className="rounded-sm px-2 py-1 text-xs text-muted-foreground hover:bg-surface-2 hover:text-ivory"
                  >
                    {s.label}
                  </a>
                ))}
              </nav>
            </div>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
              <MetricTile label="PSNR" value={null} missing={NOT_EVALUATED} />
              <MetricTile
                label="Final training loss"
                value={formatLossValue(metrics.training.final_loss)}
              />
              <MetricTile
                label="Registration"
                value={formatPct(metrics.dataset.registration_pct)}
                missing={metrics.dataset.registered_images === null ? "Not estimated" : undefined}
              />
              <MetricTile
                label="Training time"
                value={formatSeconds(metrics.training.duration_seconds)}
              />
              <MetricTile
                label="Exported faces"
                value={formatCount(
                  metrics.export.preferred
                    ? metrics.export.variants[metrics.export.preferred]?.faces
                    : null,
                )}
                missing="Not exported"
              />
              <MetricTile
                label="Cleanup"
                value={cleanupOutcome(metrics).label.replace(/ \(.*\)$/, "")}
                sub={
                  metrics.cleanup.status === "succeeded" && !metrics.cleanup.gate_recorded
                    ? "Before the safety gate"
                    : undefined
                }
              />
            </div>
            <JobMetricsView metrics={metrics} jobStatus={job?.status ?? "waiting"} />
          </>
        )}
      </div>
    </div>
  );
}

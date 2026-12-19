import { createFileRoute, Link } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { PageHeader, Panel } from "@/components/ui-pro/Panel";
import { EmptyState } from "@/components/ui-pro/EmptyState";
import { StatusBadge } from "@/components/ui-pro/StatusBadge";
import { WipBadge } from "@/components/ui-pro/WipBadge";
import { BarRows } from "@/components/metrics/BarRows";
import { Callout, InfoHint } from "@/components/metrics/MetricBits";
import { CLIPPING_VERDICT_WORDS } from "@/components/metrics/verdicts";
import {
  COMPARE_METRICS,
  NOT_EVALUATED,
  cleanupOutcome,
  compareRow,
  type JobMetricsApi,
} from "@/lib/jobMetrics";
import { ENGINE_OPTIONS } from "@/lib/engines";
import { getJobWithMetrics } from "@/services/jobs";
import { useAppStore } from "@/store/useAppStore";
import { cn } from "@/lib/utils";

export const Route = createFileRoute("/compare")({
  component: ComparePage,
  head: () => ({
    meta: [
      { title: "Compare — NeuralCanvas" },
      {
        name: "description",
        content: "Compare recorded metrics of reconstruction jobs side by side.",
      },
    ],
  }),
});

const MAX_JOBS = 4;

type Loaded = Record<string, { metrics: JobMetricsApi | null; error: string | null }>;

function ComparePage() {
  const jobs = useAppStore((s) => s.jobs);
  const backendUrl = useAppStore((s) => s.settings.backendUrl);
  const candidates = useMemo(
    () =>
      [...jobs]
        .filter((j) => j.status !== "waiting" || (j.imageCount ?? 0) > 0)
        .sort((a, b) => (b.completedAt ?? b.createdAt).localeCompare(a.completedAt ?? a.createdAt)),
    [jobs],
  );
  const [picked, setPicked] = useState<string[] | null>(null);
  // Until the user picks, compare the two most recent completed jobs.
  const selected =
    picked ??
    candidates
      .filter((j) => j.status === "completed")
      .slice(0, 2)
      .map((j) => j.id);
  const [loaded, setLoaded] = useState<Loaded>({});
  const [loading, setLoading] = useState(false);
  const selectedKey = selected.join(",");

  useEffect(() => {
    const ids = selectedKey ? selectedKey.split(",") : [];
    if (ids.length === 0) return;
    let cancelled = false;
    setLoading(true);
    Promise.all(
      ids.map((id) =>
        getJobWithMetrics(id, backendUrl)
          .then((data) => [id, { metrics: data.metrics, error: null }] as const)
          .catch(
            (err: unknown) =>
              [
                id,
                {
                  metrics: null,
                  error: err instanceof Error ? err.message : "Could not load metrics",
                },
              ] as const,
          ),
      ),
    ).then((entries) => {
      if (cancelled) return;
      setLoaded((prev) => ({ ...prev, ...Object.fromEntries(entries) }));
      setLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [selectedKey, backendUrl]);

  const toggle = (id: string) => {
    const base = selected;
    const next = base.includes(id)
      ? base.filter((x) => x !== id)
      : base.length >= MAX_JOBS
        ? base
        : [...base, id];
    setPicked(next);
  };

  const columns = selected.map((id) => ({ jobId: id, metrics: loaded[id]?.metrics ?? null }));
  const ready = columns.length >= 2 && columns.every((c) => loaded[c.jobId]);
  const datasets = new Set(columns.map((c) => c.metrics?.dataset.uploaded_images ?? -1));

  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        eyebrow="Job comparison"
        title="Compare"
        description="Recorded metrics of two to four jobs side by side. A value that was not measured for a job is shown as such and left out of the bars."
      />

      <div className="space-y-4 p-4 sm:p-6">
        <Panel
          title={`Jobs · ${selected.length} of up to ${MAX_JOBS}`}
          action={
            selected.length > 0 ? (
              <button
                type="button"
                onClick={() => setPicked([])}
                className="text-xs text-muted-foreground hover:text-ivory"
              >
                Clear
              </button>
            ) : undefined
          }
        >
          {candidates.length === 0 ? (
            <EmptyState
              className="py-8"
              title="No jobs to compare"
              description="Jobs appear here once the backend is connected and has jobs with photos."
            />
          ) : (
            <ul className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
              {candidates.map((job) => {
                const on = selected.includes(job.id);
                const full = !on && selected.length >= MAX_JOBS;
                return (
                  <li key={job.id}>
                    <label
                      className={cn(
                        "flex cursor-pointer items-center gap-3 rounded-sm border p-2.5",
                        on
                          ? "border-selected/45 bg-selected/8"
                          : "border-border hover:bg-surface-2",
                        full && "cursor-not-allowed opacity-50",
                      )}
                      title={full ? `Compare at most ${MAX_JOBS} jobs at a time` : undefined}
                    >
                      <input
                        type="checkbox"
                        checked={on}
                        disabled={full}
                        onChange={() => toggle(job.id)}
                        className="h-4 w-4 accent-bronze"
                      />
                      <span className="min-w-0 flex-1">
                        <span className="mono block truncate text-sm text-ivory">{job.id}</span>
                        <span className="block truncate text-xs text-muted-foreground">
                          {job.name !== job.id ? `${job.name} · ` : ""}
                          {job.imageCount ?? 0} photos
                        </span>
                      </span>
                      <StatusBadge status={job.status} />
                    </label>
                  </li>
                );
              })}
            </ul>
          )}
        </Panel>

        {selected.length < 2 ? (
          <Panel>
            <EmptyState
              className="py-10"
              title="Pick at least two jobs"
              description="Select two to four jobs above to compare their training, registration, mesh and cleanup results."
            />
          </Panel>
        ) : !ready ? (
          <Panel>
            <p className="text-sm text-subtle" aria-busy={loading}>
              Loading metrics…
            </p>
          </Panel>
        ) : (
          <>
            <Callout tone="violet" title="Reading this comparison">
              PSNR, SSIM and LPIPS are {NOT_EVALUATED.toLowerCase()} for every job, because all
              photos are used for training. Training loss measures fit to each job&apos;s own photos
              {datasets.size > 1
                ? ", and these jobs use different photo sets, so their losses are not directly comparable"
                : ""}
              . Bars are scaled to the largest value in each row.
            </Callout>

            <div className="grid gap-4 lg:grid-cols-2">
              {COMPARE_METRICS.map((metric) => {
                const cells = compareRow(metric, columns);
                return (
                  <Panel
                    key={metric.key}
                    title={metric.label}
                    action={<InfoHint text={metric.hint} />}
                  >
                    <BarRows
                      ariaLabel={`${metric.label} by job`}
                      labelWidth="8rem"
                      rows={cells.map((cell) => ({
                        key: cell.jobId,
                        label: cell.jobId,
                        share: cell.share,
                        valueText: cell.text,
                      }))}
                    />
                  </Panel>
                );
              })}
            </div>

            <Panel title="All compared values" bodyClassName="p-0">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[640px] text-sm">
                  <thead>
                    <tr className="hairline-b bg-surface/60 text-left text-2xs uppercase tracking-[0.1em] text-subtle">
                      <th className="px-4 py-2.5 font-semibold">Metric</th>
                      {columns.map((c) => (
                        <th key={c.jobId} className="px-4 py-2.5 text-right font-semibold">
                          <Link
                            to="/jobs/$jobId"
                            params={{ jobId: c.jobId }}
                            className="mono normal-case tracking-normal text-teal hover:underline"
                          >
                            {c.jobId}
                          </Link>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="mono text-xs" style={{ fontVariantNumeric: "tabular-nums" }}>
                    <tr className="hairline-b">
                      <td className="px-4 py-2 font-sans text-sm text-muted-foreground">PSNR</td>
                      {columns.map((c) => (
                        <td key={c.jobId} className="px-4 py-2 text-right text-subtle">
                          {NOT_EVALUATED}
                        </td>
                      ))}
                    </tr>
                    {COMPARE_METRICS.map((metric) => (
                      <tr key={metric.key} className="hairline-b">
                        <td className="px-4 py-2 font-sans text-sm text-muted-foreground">
                          {metric.label}
                        </td>
                        {compareRow(metric, columns).map((cell) => (
                          <td
                            key={cell.jobId}
                            className={cn(
                              "px-4 py-2 text-right",
                              cell.value !== null ? "text-ivory" : "text-subtle",
                            )}
                          >
                            {cell.text}
                          </td>
                        ))}
                      </tr>
                    ))}
                    <tr className="hairline-b">
                      <td className="px-4 py-2 font-sans text-sm text-muted-foreground">
                        Clipping check
                      </td>
                      {columns.map((c) => {
                        const verdict = c.metrics?.mesh.diagnostics?.verdict;
                        return (
                          <td key={c.jobId} className="px-4 py-2 text-right text-ivory">
                            {verdict ? (
                              (CLIPPING_VERDICT_WORDS[verdict]?.label ?? verdict)
                            ) : (
                              <span className="text-subtle">Not recorded</span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                    <tr className="hairline-b">
                      <td className="px-4 py-2 font-sans text-sm text-muted-foreground">Cleanup</td>
                      {columns.map((c) => (
                        <td key={c.jobId} className="px-4 py-2 text-right text-ivory">
                          {c.metrics ? cleanupOutcome(c.metrics).label : "—"}
                        </td>
                      ))}
                    </tr>
                    <tr>
                      <td className="px-4 py-2 font-sans text-sm text-muted-foreground">
                        Exported mesh
                      </td>
                      {columns.map((c) => (
                        <td key={c.jobId} className="px-4 py-2 text-right text-ivory">
                          {c.metrics?.export.preferred ?? (
                            <span className="text-subtle">Not exported</span>
                          )}
                        </td>
                      ))}
                    </tr>
                  </tbody>
                </table>
              </div>
              {columns.some((c) => loaded[c.jobId]?.error) && (
                <p className="px-4 py-2 text-xs text-warning">
                  Some jobs&apos; metrics could not be loaded:{" "}
                  {columns
                    .filter((c) => loaded[c.jobId]?.error)
                    .map((c) => `${c.jobId} (${loaded[c.jobId]?.error})`)
                    .join(", ")}
                </p>
              )}
            </Panel>
          </>
        )}

        <Panel
          title="Engine comparison"
          action={<WipBadge label="Coming soon" />}
          bodyClassName="py-4"
        >
          <p className="text-sm text-muted-foreground">
            Comparing engines on the same photos needs a second engine that can produce results.
            Only {ENGINE_OPTIONS[0]?.id ?? "Instant-NGP"} is available;{" "}
            {ENGINE_OPTIONS[1]?.id ?? "Text-to-3D"} is a work in progress.
          </p>
        </Panel>
      </div>
    </div>
  );
}

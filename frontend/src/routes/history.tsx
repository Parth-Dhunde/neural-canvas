import { createFileRoute, useRouter } from "@tanstack/react-router";
import { PageHeader, Panel, ButtonPro } from "@/components/ui-pro/Panel";
import { EmptyState } from "@/components/ui-pro/EmptyState";
import { StatusBadge } from "@/components/ui-pro/StatusBadge";
import { backendUnavailableReasonFor, openExistingJob } from "@/lib/jobActions";
import { downloadTextFile } from "@/lib/download";
import { jobsToCsv } from "@/lib/jobTable";
import { toast } from "sonner";
import { formatLoss } from "@/lib/dashboardStats";
import { useAppStore } from "@/store/useAppStore";

export const Route = createFileRoute("/history")({
  component: HistoryPage,
  head: () => ({
    meta: [
      { title: "History — NeuralCanvas" },
      {
        name: "description",
        content: "Timeline of past reconstructions with metrics and downloads.",
      },
    ],
  }),
});

function HistoryPage() {
  const router = useRouter();
  const jobs = useAppStore((s) => s.jobs);
  const backendStatus = useAppStore((s) => s.backendHealth.status);
  const offlineReason = backendUnavailableReasonFor(backendStatus);
  // Finished runs: completed jobs (newest first), then failed and cancelled ones (newest first).
  const finishedJobs = [
    ...jobs
      .filter((j) => j.status === "completed")
      .sort((a, b) => (b.completedAt ?? "").localeCompare(a.completedAt ?? "")),
    ...jobs
      .filter((j) => j.status === "failed" || j.status === "cancelled")
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt)),
  ];

  const exportReport = () => {
    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
    downloadTextFile(`neuralcanvas-history-${stamp}.csv`, jobsToCsv(finishedJobs), "text/csv");
    toast.success(
      `Exported ${finishedJobs.length} history entr${finishedJobs.length === 1 ? "y" : "ies"}`,
    );
  };

  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        eyebrow={finishedJobs.length === 0 ? "No history" : `${finishedJobs.length} entries`}
        title="History"
        description="Chronological log of every reconstruction produced in this workspace."
        actions={
          <ButtonPro
            variant="outline"
            onClick={exportReport}
            reason={finishedJobs.length === 0 ? "No finished runs to export" : undefined}
          >
            Export report (CSV)
          </ButtonPro>
        }
      />

      <div className="p-6">
        <Panel bodyClassName="p-0">
          {finishedJobs.length === 0 ? (
            <EmptyState
              title="No reconstruction history yet."
              description="Completed, failed and cancelled jobs appear here once the backend is connected and runs finish."
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[900px] text-sm">
                <thead>
                  <tr className="hairline-b bg-surface/60 text-left text-2xs whitespace-nowrap uppercase tracking-[0.1em] text-subtle">
                    <th className="px-4 py-2.5 font-semibold">ID</th>
                    <th className="px-4 py-2.5 font-semibold">Name</th>
                    <th className="px-4 py-2.5 font-semibold">Status</th>
                    <th className="px-4 py-2.5 font-semibold">Completed / failure</th>
                    <th className="px-4 py-2.5 font-semibold">Training</th>
                    <th className="px-4 py-2.5 font-semibold">Final loss</th>
                    <th className="px-4 py-2.5 font-semibold">Exports</th>
                    <th className="px-4 py-2" />
                  </tr>
                </thead>
                <tbody>
                  {finishedJobs.map((j) => {
                    const exports = Object.entries(j.jobOutputs?.exports ?? {}).filter(
                      ([, formats]) => formats.length > 0,
                    );
                    const loss = j.trainingMetrics?.finalLoss;
                    return (
                      <tr
                        key={j.id}
                        className="hairline-b transition-colors duration-150 hover:bg-surface-2/60"
                      >
                        <td className="mono px-4 py-2.5 text-teal">{j.id}</td>
                        <td className="px-4 py-2.5 text-ivory">{j.name}</td>
                        <td className="px-4 py-2.5">
                          <StatusBadge status={j.status} />
                        </td>
                        <td className="mono max-w-[220px] px-4 py-3 whitespace-nowrap text-muted-foreground">
                          {j.status === "failed" ? (
                            <span
                              className="block truncate text-destructive"
                              title={j.lastError ?? undefined}
                            >
                              Stage {j.failedStage?.id ?? "?"} ({j.failedStage?.name ?? "unknown"})
                              {j.lastError ? ` · ${j.lastError}` : ""}
                            </span>
                          ) : j.completedAt ? (
                            new Date(j.completedAt).toLocaleString()
                          ) : (
                            "—"
                          )}
                        </td>
                        <td className="mono px-4 py-2.5 text-muted-foreground">
                          {j.duration ?? (j.status === "failed" ? "—" : "Not recorded")}
                        </td>
                        <td className="mono px-4 py-2.5 text-muted-foreground">
                          {loss != null ? formatLoss(loss) : "—"}
                        </td>
                        <td className="mono px-4 py-2.5 text-xs text-muted-foreground">
                          {exports.length === 0
                            ? "None"
                            : exports
                                .map(([variant, formats]) => `${variant}: ${formats.join("/")}`)
                                .join(" · ")}
                        </td>
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <div className="flex flex-col items-end gap-1">
                            <ButtonPro
                              size="sm"
                              variant="ghost"
                              onClick={() =>
                                void router.navigate({
                                  to: "/jobs/$jobId",
                                  params: { jobId: j.id },
                                })
                              }
                            >
                              Metrics
                            </ButtonPro>
                            <ButtonPro
                              size="sm"
                              variant="ghost"
                              reason={offlineReason}
                              onClick={() => {
                                void openExistingJob(j.id);
                                void router.navigate({ to: "/viewer" });
                              }}
                            >
                              Open in viewer
                            </ButtonPro>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      </div>
    </div>
  );
}

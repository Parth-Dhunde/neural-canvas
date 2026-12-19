import { createFileRoute, Link } from "@tanstack/react-router";
import { useCallback, useState } from "react";
import { Play, ChevronRight, Boxes, BookOpen } from "lucide-react";
import { PageHeader, Panel, Metric, ButtonPro } from "@/components/ui-pro/Panel";
import { Pipeline } from "@/components/pipeline/Pipeline";
import { StatusBadge } from "@/components/ui-pro/StatusBadge";
import { ProgressBar } from "@/components/ui-pro/ProgressBar";
import { HardwarePanel } from "@/components/ui-pro/HardwarePanel";
import { EmptyState } from "@/components/ui-pro/EmptyState";
import { ConfirmDialog } from "@/components/ui-pro/ConfirmDialog";
import { LocalBackendNotice } from "@/components/shell/BackendNotices";
import { EnginePicker } from "@/components/shell/EnginePicker";
import { DatasetDropzone } from "@/components/upload/DatasetDropzone";
import { JobStatusNotice } from "@/components/pipeline/JobStatusNotice";
import { QueuePanel } from "@/components/pipeline/QueuePanel";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { startBlockedByPhotos } from "@/lib/photoRules";
import { startReadiness } from "@/lib/startReadiness";
import {
  backendUnavailableReasonFor,
  cancelCurrentPipeline,
  createNewJob,
  notifyRunFinished,
  openExistingJob,
  pauseCurrentPipeline,
  startPipelineForCurrentJob,
  uploadImagesForCurrentJob,
} from "@/lib/jobActions";
import { useHardwareTelemetry } from "@/hooks/useHardwareTelemetry";
import { useDashboardSummary } from "@/hooks/useDashboardSummary";
import { useJobMetrics } from "@/hooks/useJobMetrics";
import { DashboardTechSummary, MetricsLink } from "@/components/metrics/JobTechSummary";
import {
  formatBytes,
  formatDuration,
  formatMedianStatistic,
  formatMib,
  NOT_RECORDED,
  pipelineSnapshotMetrics,
} from "@/lib/dashboardStats";
import { canStartPipeline } from "@/lib/pipeline";
import { getJobPreviewUrls } from "@/services/jobs";
import { getJob } from "@/services/jobs";
import { getPipeline, startPipeline } from "@/services/pipeline";
import { useAppStore } from "@/store/useAppStore";
import { motion } from "framer-motion";
import { cn } from "@/lib/utils";
import { toast } from "sonner";

export const Route = createFileRoute("/")({
  component: Dashboard,
  head: () => ({
    meta: [
      { title: "Dashboard — NeuralCanvas" },
      {
        name: "description",
        content: "Upload photos, run the seven-stage pipeline, and monitor progress and hardware.",
      },
    ],
  }),
});

function Dashboard() {
  useHardwareTelemetry(true);
  const [starting, setStarting] = useState(false);
  /** Which start button asked for confirmation (both run the same pipeline). */
  const [confirmStart, setConfirmStart] = useState<null | "header" | "panel">(null);
  const minPhotos = useAppStore((s) => s.photoRules.minPhotos);
  const [control, setControl] = useState<"pause" | "cancel" | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const backendStatus = useAppStore((s) => s.backendHealth.status);
  const execution = useAppStore((s) => s.pipelineExecution);
  const offlineReason = backendUnavailableReasonFor(backendStatus);
  const jobs = useAppStore((s) => s.jobs);
  const currentJob = useAppStore((s) => s.currentJob);
  const jobMetrics = useJobMetrics(currentJob?.id ?? null);
  const selectedEngine = useAppStore((s) => s.selectedEngine);
  const pipeline = useAppStore((s) => s.pipeline);
  const upload = useAppStore((s) => s.upload);
  const settings = useAppStore((s) => s.settings);
  const setJobs = useAppStore((s) => s.setJobs);
  const setCurrentJob = useAppStore((s) => s.setCurrentJob);
  const setPipeline = useAppStore((s) => s.setPipeline);
  const setViewer = useAppStore((s) => s.setViewer);
  const appendTerminalLine = useAppStore((s) => s.appendTerminalLine);
  const recentJobs = jobs.slice(0, 6);
  const { summary, error: summaryError } = useDashboardSummary();
  const engineStats = summary?.engines[selectedEngine] ?? null;
  const experimental = summary?.experimental ?? [];
  const snapshotMetrics = pipelineSnapshotMetrics(currentJob);
  const summaryHint = summaryError ? "Statistics unavailable" : "Loading…";

  const imageCount = currentJob?.imageCount ?? 0;
  const previewUrls =
    currentJob && imageCount > 0 ? getJobPreviewUrls(currentJob, settings.backendUrl) : [];

  const uploadStageOneDone = pipeline[0]?.status === "completed";
  const pipelineReady = canStartPipeline(pipeline, imageCount);
  const pipelineRunning = pipeline.some((step) => step.status === "running");
  const pipelineComplete =
    pipeline.length > 0 && pipeline.every((step) => step.status === "completed");
  const failedStep = pipeline.find((step) => step.status === "failed");
  // Same rule as the backend: the minimum applies until camera estimation has completed.
  const photoBlock =
    currentJob && pipeline[2]?.status !== "completed"
      ? startBlockedByPhotos(imageCount, minPhotos)
      : null;
  // One rule for all three start buttons: never offer a start the backend will refuse.
  const readiness = startReadiness({
    hasJob: Boolean(currentJob),
    offlineReason,
    uploading: upload.status === "uploading",
    unfinished: currentJob?.uploadsUnfinished,
    photoBlock,
    imageCount,
    pipelineReady,
    pipelineRunning,
    pipelineComplete,
  });
  const startReason = readiness.blockReason;

  function terminalTime(): string {
    const d = new Date();
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`;
  }

  function logTerminal(level: "info" | "warn" | "error" | "ok", msg: string, jobId?: string) {
    appendTerminalLine({ time: terminalTime(), level, msg, jobId });
  }

  async function handleStartReconstruction() {
    if (offlineReason) {
      toast.error("Cannot start reconstruction", { description: offlineReason });
      return;
    }
    if (readiness.blockReason && readiness.blockReason !== photoBlock) {
      // Uploading, or uploads the backend has not finished (it would refuse the start).
      logTerminal("error", readiness.blockReason, currentJob?.id);
      toast.error("Cannot start reconstruction", { description: readiness.blockReason });
      return;
    }
    if (!currentJob) {
      logTerminal("error", "Create a job before starting reconstruction.");
      toast.error("No active job");
      return;
    }

    if (photoBlock) {
      logTerminal("error", photoBlock, currentJob.id);
      toast.error("Not enough photos", { description: photoBlock });
      return;
    }

    if (!canStartPipeline(pipeline, currentJob.imageCount ?? 0)) {
      logTerminal("error", "Pipeline is not ready for this job.");
      toast.error("Pipeline not ready");
      return;
    }

    setStarting(true);
    useAppStore.getState().setPipelineRequestActive(true);
    try {
      const baseUrl = settings.backendUrl;

      // Mark viewer as loading so it can auto-refresh once mesh becomes available.
      setViewer({ displayState: "loading" });

      const result = await startPipeline(currentJob.id, baseUrl);

      // Live logs are streamed by usePipelineActivity; appending result.logs would duplicate them.
      logTerminal("info", `Pipeline request finished (${result.stopped_reason}).`, currentJob.id);

      // Reload job + pipeline state after pipeline execution.
      // Read the job list from the store now: the `jobs` captured when this (possibly long)
      // run started would overwrite updates made meanwhile with stale values.
      const refreshed = await getJob(currentJob.id, baseUrl);
      if (refreshed) {
        const latest = useAppStore.getState().jobs;
        setJobs(latest.map((j) => (j.id === refreshed.id ? refreshed : j)));
        setCurrentJob(refreshed);
      }

      const nextPipeline = await getPipeline(currentJob.id, baseUrl);
      setPipeline(nextPipeline);

      notifyRunFinished(result.stopped_reason);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unknown error";
      logTerminal("error", `Pipeline failed: ${message}`, currentJob.id);
      toast.error("Pipeline request failed", { description: message });
    } finally {
      useAppStore.getState().setPipelineRequestActive(false);
      setStarting(false);
    }
  }

  const handleUpload = useCallback(async (files: File[]): Promise<boolean> => {
    if (!useAppStore.getState().currentJob) {
      const job = await createNewJob();
      if (!job) return false;
    }
    await uploadImagesForCurrentJob(files);
    return useAppStore.getState().upload.status === "success";
  }, []);

  return (
    <div className="flex min-h-full flex-col">
      <PageHeader
        eyebrow="Workspace"
        title="Dashboard"
        description="Ingest source imagery, launch reconstructions, and monitor the active pipeline."
        actions={
          <>
            <Link
              to="/guide"
              className="inline-flex h-9 items-center gap-2 rounded-sm px-3.5 text-sm font-semibold uppercase tracking-[0.07em] text-muted-foreground transition-colors hover:bg-surface-2 hover:text-ivory"
            >
              <BookOpen className="h-3.5 w-3.5" strokeWidth={1.7} /> How to use
            </Link>
            <ButtonPro
              variant="warm"
              onClick={() => setConfirmStart("header")}
              loading={starting}
              reason={startReason}
              disabled={readiness.headerDisabled}
              title={pipelineComplete ? "Every stage of this job has completed" : undefined}
            >
              {starting ? (
                "Running…"
              ) : (
                <>
                  <Play className="h-3 w-3" /> Start Reconstruction
                </>
              )}
            </ButtonPro>
          </>
        }
      />

      <div className="grid grid-cols-12 gap-4 p-4 sm:gap-5 sm:p-6">
        <LocalBackendNotice className="col-span-12" />

        <Panel
          title="Ingest · Multi-view Imagery"
          className="col-span-12 xl:col-span-8"
          action={
            <div className="flex items-center gap-2">
              <span className="mono text-xs text-subtle">
                {imageCount > 0
                  ? `${imageCount} images · ${currentJob?.id ?? ""}`
                  : currentJob
                    ? "No images uploaded"
                    : "No active job"}
              </span>
              {upload.status === "uploading" && (
                <span className="mono text-xs text-bronze">
                  Uploading {upload.uploaded ?? 0}/{upload.total ?? 0} · {upload.progress}%
                </span>
              )}
              {upload.status === "success" && (
                <span className="mono text-xs text-success">Uploaded</span>
              )}
              {upload.status === "error" && (
                <span className="mono text-xs text-destructive">Failed</span>
              )}
            </div>
          }
        >
          <DatasetDropzone
            blockedReason={offlineReason}
            uploading={upload.status === "uploading"}
            hasJob={Boolean(currentJob)}
            existingCount={imageCount}
            onUpload={handleUpload}
          >
            <EnginePicker />
            <ButtonPro
              variant="outline"
              size="sm"
              reason={offlineReason}
              onClick={() => void createNewJob()}
            >
              Create New Job
            </ButtonPro>
            {jobs.length > 0 && (
              <select
                disabled={Boolean(offlineReason)}
                aria-label="Continue an existing job"
                className="mono h-8 rounded-sm border border-border bg-surface-2 px-2.5 text-sm text-ivory transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-50"
                defaultValue=""
                onChange={(e) => {
                  const jobId = e.target.value;
                  e.target.value = "";
                  if (jobId) void openExistingJob(jobId);
                }}
              >
                <option value="" disabled>
                  Continue existing job
                </option>
                {jobs.map((job) => (
                  <option key={job.id} value={job.id}>
                    {job.id} · {job.name}
                  </option>
                ))}
              </select>
            )}
          </DatasetDropzone>

          {upload.status === "uploading" && (
            <div className="mt-4">
              <ProgressBar value={upload.progress} tone="bronze" />
            </div>
          )}

          {upload.status === "error" && upload.error && (
            <div className="mt-3 mono text-xs text-destructive" role="alert">
              {upload.error}
            </div>
          )}

          {currentJob && photoBlock && imageCount > 0 && (
            <p
              className="nc-fade-in mt-3 rounded-sm border border-warning/35 bg-warning/8 px-3 py-2 text-sm leading-relaxed text-warning"
              role="status"
            >
              {photoBlock}
            </p>
          )}
          {currentJob && readiness.unfinishedMessage && (
            <p
              className="nc-fade-in mt-3 rounded-sm border border-warning/35 bg-warning/8 px-3 py-2 text-sm leading-relaxed text-warning"
              role="status"
              data-testid="unfinished-uploads"
            >
              {readiness.unfinishedMessage}
            </p>
          )}
          {currentJob && readiness.showReady && (
            <div className="nc-fade-in mt-3 flex flex-wrap items-center gap-3 rounded-sm border border-success/30 bg-success/8 px-3 py-2">
              <span className="mono text-sm text-success">
                {imageCount} photos on {currentJob.id} · ready to reconstruct
              </span>
              <ButtonPro
                size="sm"
                variant="warm"
                reason={startReason}
                disabled={readiness.inlineDisabled}
                onClick={() => setConfirmStart("header")}
              >
                <Play className="h-3 w-3" /> Start reconstruction
              </ButtonPro>
            </div>
          )}

          {previewUrls.length > 0 && (
            <div className="mt-4 grid grid-cols-4 gap-2 md:grid-cols-8">
              {previewUrls.slice(0, 16).map((url, i) => (
                <motion.div
                  key={`${url}-${i}`}
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: Math.min(i * 0.02, 0.2) }}
                  className="group relative aspect-square overflow-hidden rounded-sm border border-border bg-surface-3 transition-[border-color,box-shadow] duration-200 hover:border-border-strong hover:shadow-md"
                >
                  <img
                    src={url}
                    alt={currentJob?.imageFilenames?.[i] ?? `Image ${i + 1}`}
                    className="h-full w-full object-cover transition-transform duration-300 ease-out group-hover:scale-[1.04] motion-reduce:transition-none motion-reduce:group-hover:scale-100"
                    loading="lazy"
                    decoding="async"
                  />
                  <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-background/90 to-transparent p-1">
                    <div className="mono truncate text-2xs text-ivory">
                      {currentJob?.imageFilenames?.[i] ?? `Image ${i + 1}`}
                    </div>
                  </div>
                  <div className="absolute left-1 top-1 mono rounded-sm bg-background/70 px-1 text-2xs text-bronze">
                    {String(i + 1).padStart(3, "0")}
                  </div>
                </motion.div>
              ))}
            </div>
          )}
        </Panel>

        <Panel title="Hardware · Runtime" className="col-span-12 xl:col-span-4">
          <HardwarePanel />
        </Panel>

        <Panel
          title={`Pipeline · ${currentJob ? currentJob.id : "No Job"}`}
          className="col-span-12"
          bodyClassName="p-3"
          action={
            <div className="flex items-center gap-3">
              <div className="mono flex items-center gap-1.5 text-xs text-subtle" role="status">
                {!currentJob
                  ? "No active job"
                  : pipelineComplete
                    ? "All stages complete · exports ready"
                    : failedStep && !pipelineRunning
                      ? `Stage ${failedStep.id} (${failedStep.name}) failed · retry available`
                      : pipelineRunning
                        ? pipeline[3]?.status === "running"
                          ? "Reconstruction running"
                          : pipeline[2]?.status === "running"
                            ? "Camera estimation running"
                            : "Pipeline running"
                        : uploadStageOneDone
                          ? pipelineReady
                            ? pipeline[1]?.status === "completed"
                              ? "Background removal complete · Ready"
                              : "Upload complete · Ready"
                            : pipeline[2]?.status === "completed"
                              ? "Camera estimation complete"
                              : pipeline[1]?.status === "completed"
                                ? "Background removal complete · Waiting"
                                : "Upload complete · Waiting"
                          : "Waiting"}
              </div>
              <ButtonPro
                size="sm"
                variant="bronze"
                reason={startReason}
                disabled={readiness.panelDisabled}
                onClick={() => setConfirmStart("panel")}
                title="Runs every remaining stage in order"
              >
                {pipelineComplete
                  ? "Pipeline complete"
                  : execution?.status === "paused"
                    ? "Resume"
                    : failedStep
                      ? `Retry from stage ${failedStep.id}`
                      : "Run remaining stages"}
              </ButtonPro>
              <ButtonPro
                size="sm"
                variant="ghost"
                loading={control === "pause"}
                reason={offlineReason ?? (pipelineRunning ? null : "Nothing is running")}
                title="Stops the current stage; Resume runs it again"
                onClick={async () => {
                  setControl("pause");
                  await pauseCurrentPipeline();
                  setControl(null);
                }}
              >
                Pause
              </ButtonPro>
              <ButtonPro
                size="sm"
                variant="ghost"
                loading={control === "cancel"}
                reason={offlineReason ?? (pipelineRunning ? null : "Nothing is running")}
                onClick={() => setConfirmCancel(true)}
              >
                Cancel
              </ButtonPro>
            </div>
          }
        >
          <QueuePanel className="mb-3" />
          <JobStatusNotice
            job={currentJob}
            failedStage={
              failedStep && !pipelineRunning
                ? {
                    id: failedStep.id,
                    name: failedStep.name,
                    message: execution?.lastError ?? currentJob?.lastError ?? null,
                  }
                : null
            }
            className="mb-3"
          />
          <Pipeline />
        </Panel>

        <div className="col-span-12 grid grid-cols-2 gap-4 lg:col-span-4 lg:grid-cols-2">
          <Metric
            label="Active Jobs"
            tone="bronze"
            value={summary ? String(summary.jobs.active) : "—"}
            hint={summary ? `Queued or running · ${summary.jobs.total} total` : summaryHint}
          />
          <Metric
            label="Completed · 7d"
            tone="success"
            value={summary ? String(summary.jobs.completed_7d) : "—"}
            hint={summary ? `${summary.jobs.completed_total} completed all time` : summaryHint}
          />
          {(() => {
            const training = formatMedianStatistic(summary?.training, formatDuration);
            return (
              <Metric
                label="Median Training"
                tone="violet"
                value={training.value}
                hint={summary ? training.hint : summaryHint}
              />
            );
          })()}
          <Metric
            label="Storage"
            tone="teal"
            value={summary ? formatBytes(summary.storage.bytes) : "—"}
            hint={summary ? "Job workspaces (jobs/)" : summaryHint}
          />
        </div>

        <Panel
          title="Recent Jobs"
          className="col-span-12 lg:col-span-8"
          action={
            <Link to="/jobs">
              <ButtonPro size="sm" variant="ghost">
                View all →
              </ButtonPro>
            </Link>
          }
          bodyClassName="p-0"
        >
          {recentJobs.length === 0 ? (
            <EmptyState
              title="No reconstruction jobs yet."
              action={
                <ButtonPro
                  variant="bronze"
                  reason={offlineReason}
                  onClick={() => void createNewJob()}
                >
                  Create New Job
                </ButtonPro>
              }
            />
          ) : (
            <div className="md:overflow-x-auto">
              <div className="md:min-w-[720px]">
                <div className="hairline-b hidden grid-cols-[80px_1fr_140px_120px_1fr_80px_28px] gap-3 md:grid bg-surface/60 px-4 py-2 text-2xs uppercase tracking-widest text-subtle">
                  <span>ID</span>
                  <span>Name</span>
                  <span>Engine</span>
                  <span>Status</span>
                  <span>Progress</span>
                  <span title="Stage 4 (Instant-NGP) training wall-clock time">Training</span>
                  <span />
                </div>
                {recentJobs.map((j) => (
                  <div
                    key={j.id}
                    role="button"
                    tabIndex={0}
                    title={
                      j.status === "failed" && j.lastError
                        ? `Stage ${j.failedStage?.id ?? "?"} (${j.failedStage?.name ?? "unknown"}) failed: ${j.lastError}`
                        : undefined
                    }
                    onClick={() => void openExistingJob(j.id)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        void openExistingJob(j.id);
                      }
                    }}
                    className="hairline-b grid cursor-pointer grid-cols-[minmax(0,1fr)_auto_16px] items-center gap-3 px-4 py-3 text-sm transition-colors duration-150 hover:bg-surface-2/70 pointer-coarse:min-h-14 md:grid-cols-[80px_1fr_140px_120px_1fr_80px_28px]"
                  >
                    <span className="mono hidden text-teal md:inline">{j.id}</span>
                    <span className="min-w-0">
                      <span className="block truncate text-ivory">{j.name}</span>
                      <span className="mono block text-2xs text-subtle md:hidden">
                        {j.id} · {j.imageCount ?? 0} photos · {j.progress}%
                      </span>
                    </span>
                    <span className="mono hidden text-muted-foreground md:inline">{j.engine}</span>
                    <StatusBadge status={j.status} />
                    <div className="hidden items-center gap-2 md:flex">
                      <ProgressBar
                        value={j.progress}
                        tone={
                          j.status === "failed"
                            ? "destructive"
                            : j.status === "completed"
                              ? "success"
                              : "bronze"
                        }
                        className="w-full"
                      />
                      <span className="mono w-10 text-right text-2xs text-subtle">
                        {j.progress}%
                      </span>
                    </div>
                    <span className="mono hidden text-muted-foreground md:inline">
                      {j.duration ?? "—"}
                    </span>
                    <ChevronRight aria-hidden className="h-3.5 w-3.5 text-subtle" />
                  </div>
                ))}
              </div>
            </div>
          )}
        </Panel>

        <ConfirmDialog
          open={confirmStart !== null}
          title={`Start reconstruction for ${currentJob?.id ?? "this job"}?`}
          confirmLabel="Start"
          confirmVariant="warm"
          onCancel={() => setConfirmStart(null)}
          onConfirm={() => {
            const which = confirmStart;
            setConfirmStart(null);
            if (which === "panel") void startPipelineForCurrentJob();
            else void handleStartReconstruction();
          }}
        >
          <p>
            {imageCount} photo{imageCount === 1 ? "" : "s"} will be reconstructed
            {failedStep ? `, continuing from stage ${failedStep.id}` : ""}. Completed stages are not
            run again.
          </p>
          <p>
            {CLOUD_MODE
              ? "The job joins the queue and runs on the GPU workstation as soon as it is online; you can close this page meanwhile."
              : "Processing runs on this computer's GPU and can take a while."}
          </p>
          <p className="text-subtle">
            Results depend on overlapping photos from different directions; meeting the minimum does
            not guarantee a good model.
          </p>
        </ConfirmDialog>

        <ConfirmDialog
          open={confirmCancel}
          title={`Cancel the run for ${currentJob?.id ?? "this job"}?`}
          confirmLabel="Cancel run"
          busy={control === "cancel"}
          busyLabel="Cancelling…"
          onCancel={() => setConfirmCancel(false)}
          onConfirm={async () => {
            setControl("cancel");
            await cancelCurrentPipeline();
            setControl(null);
            setConfirmCancel(false);
          }}
        >
          <p>
            The running stage stops and returns to waiting. Completed stages and their outputs are
            kept, so you can run the remaining stages again later.
          </p>
        </ConfirmDialog>

        <Panel title="Current Engine" className="col-span-12 lg:col-span-6">
          <div className="flex items-start gap-4">
            <div className="hidden h-14 w-14 shrink-0 place-items-center sm:grid rounded-sm border border-violet/40 bg-violet/10">
              <Boxes className="h-6 w-6 text-violet" strokeWidth={1.4} />
            </div>
            <div className="min-w-0 flex-1">
              <div className="label-caps">Neural Reconstruction</div>
              <div className="mono mt-1 text-lg text-ivory">{selectedEngine}</div>
              <p className="mt-1 text-sm text-muted-foreground">
                {engineStats
                  ? `Medians over ${engineStats.completed_jobs} completed ${selectedEngine} job${engineStats.completed_jobs === 1 ? "" : "s"}; jobs without a measurement are excluded.`
                  : summaryHint}
              </p>
              <div className="mt-3 grid grid-cols-3 gap-2">
                <MiniStat
                  label="Median PSNR"
                  {...formatMedianStatistic(
                    engineStats?.median_psnr_db,
                    (v) => `${v.toFixed(2)} dB`,
                    "evaluated",
                    "Not evaluated",
                  )}
                />
                <MiniStat
                  label="Median time"
                  {...formatMedianStatistic(
                    engineStats?.median_training_seconds,
                    formatDuration,
                    "completed",
                    NOT_RECORDED,
                  )}
                />
                <MiniStat
                  label="Median VRAM"
                  {...formatMedianStatistic(
                    engineStats?.median_peak_vram_mib,
                    formatMib,
                    "completed",
                    NOT_RECORDED,
                  )}
                />
              </div>
              {experimental.length > 0 && (
                <div className="mt-3 rounded-sm border border-dashed border-border-strong p-2.5">
                  <div className="label-caps text-warning">Experimental · not production</div>
                  <ul className="mt-1.5 space-y-1">
                    {experimental.map((e) => (
                      <li
                        key={e.record}
                        className="mono text-xs text-muted-foreground"
                        title={e.record}
                      >
                        {e.experiment}:{" "}
                        {e.psnr_mean_db !== null ? `${e.psnr_mean_db.toFixed(2)} dB` : "PSNR N/A"}
                        {e.baseline_psnr_mean_db !== null &&
                          ` (production baseline ${e.baseline_psnr_mean_db.toFixed(2)} dB)`}
                        {e.frames_evaluated !== null && ` · ${e.frames_evaluated} frames`}
                        {e.peak_vram_mib !== null && ` · peak ${e.peak_vram_mib} MiB`}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </div>
        </Panel>

        <Panel
          title={`Pipeline Snapshot · ${currentJob ? currentJob.id : "No Job"}`}
          className="col-span-12 lg:col-span-6"
        >
          <div className="grid grid-cols-2 gap-3 xl:grid-cols-3">
            {snapshotMetrics.map((m) => (
              <div
                key={m.label}
                title={m.hint}
                className="nc-tile rounded-sm border border-border p-3"
              >
                <div className="label-caps">{m.label}</div>
                <div
                  className={cn("mono mt-1 text-xl", m.available ? "text-ivory" : "text-subtle")}
                >
                  {m.value}
                </div>
                <div className="mt-0.5 text-xs text-subtle">{m.hint}</div>
              </div>
            ))}
          </div>
        </Panel>

        <Panel
          title={`Technical summary · ${currentJob ? currentJob.id : "No Job"}`}
          className="col-span-12"
          action={currentJob ? <MetricsLink jobId={currentJob.id} /> : undefined}
        >
          {currentJob ? (
            <DashboardTechSummary
              metrics={jobMetrics.metrics}
              status={jobMetrics.status}
              error={jobMetrics.error}
            />
          ) : (
            <p className="text-sm text-subtle">Select or create a job to see its metrics.</p>
          )}
        </Panel>
      </div>
    </div>
  );
}

function MiniStat({
  label,
  value,
  hint,
  available,
}: {
  label: string;
  value: string;
  hint: string;
  available: boolean;
}) {
  return (
    <div className="nc-tile rounded-sm border border-border p-2 text-center" title={hint}>
      <div className="label-caps">{label}</div>
      <div className={cn("mono mt-1 text-base", available ? "text-ivory" : "text-subtle")}>
        {value}
      </div>
      <div className="mt-0.5 truncate text-2xs text-subtle">{hint}</div>
    </div>
  );
}

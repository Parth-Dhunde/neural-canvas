import { useNavigate } from "@tanstack/react-router";
import { Clock, Cpu, ServerOff } from "lucide-react";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { describeQueue, type QueueTone } from "@/lib/queueStatus";
import { useAppStore } from "@/store/useAppStore";
import { cn } from "@/lib/utils";

const DOTS: Record<QueueTone, string> = {
  idle: "bg-subtle",
  active: "nc-live-dot bg-bronze",
  waiting: "nc-live-dot bg-info",
  warning: "bg-warning",
  danger: "bg-destructive",
  success: "bg-success",
};

/**
 * The current job in the top bar, with its state, queue position (cloud mode) and whether the
 * workstation is online. Visible on every page; one tap opens the job on the dashboard. On
 * phones it shrinks to the job id and a short state (e.g. "#3") so the header stays uncluttered.
 */
export function QueueIndicator() {
  const navigate = useNavigate();
  const job = useAppStore((s) => s.currentJob);
  const queue = useAppStore((s) => s.queue);
  const backendStatus = useAppStore((s) => s.backendHealth.status);
  const offlineCause = useAppStore((s) => s.backendHealth.offlineCause);
  const pipeline = useAppStore((s) => s.pipeline);
  const display = describeQueue({ job, queue, backendStatus, offlineCause, cloudMode: CLOUD_MODE });
  const activeStep = pipeline.find((s) => s.status === "running");
  const short =
    queue && job && queue.jobId === job.id && queue.position !== null
      ? `#${queue.position}`
      : display.chip.split(" ")[0];
  const Icon = display.tone === "warning" ? ServerOff : job?.status === "queued" ? Clock : Cpu;

  if (!job) {
    return (
      <div className="flex min-w-0 items-center rounded-sm border border-border bg-surface-2 px-2.5 py-1">
        <span className="mono text-[12px] text-muted-foreground">No active job</span>
      </div>
    );
  }

  return (
    <button
      type="button"
      onClick={() => void navigate({ to: "/" })}
      aria-label={`${job.id}: ${display.headline}. Open on the dashboard`}
      title={[display.headline, ...display.details].join(" ")}
      className="flex min-w-0 items-center gap-2 rounded-sm border border-border bg-surface-2 px-2.5 py-1 text-left hover:border-border-strong pointer-coarse:min-h-10"
    >
      <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", DOTS[display.tone])} aria-hidden />
      <span className="mono truncate text-[12px] text-ivory">{job.id}</span>
      <span className="hidden truncate text-[12px] text-muted-foreground md:inline">
        / {job.name}
      </span>
      <span
        className={cn(
          "mono flex shrink-0 items-center gap-1 rounded-sm px-1.5 text-[10.5px]",
          display.tone === "warning"
            ? "bg-warning/12 text-warning"
            : display.tone === "danger"
              ? "bg-destructive/12 text-destructive"
              : "bg-surface-3 text-muted-foreground",
        )}
      >
        <Icon className="h-3 w-3" strokeWidth={1.7} aria-hidden />
        <span className="sm:hidden">{short}</span>
        <span className="hidden sm:inline">
          {activeStep && job.status === "running" && !CLOUD_MODE
            ? `Stage ${activeStep.id}/${pipeline.length}`
            : display.chip}
        </span>
      </span>
    </button>
  );
}

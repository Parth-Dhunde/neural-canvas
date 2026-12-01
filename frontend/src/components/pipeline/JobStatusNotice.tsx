import { AlertTriangle, Hourglass, PlugZap, ServerOff, WifiOff } from "lucide-react";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { explainError, safeDetail } from "@/lib/friendlyErrors";
import { connectivityNotice, type ConnectivityKind } from "@/lib/jobRecovery";
import { useAppStore } from "@/store/useAppStore";
import type { Job } from "@/types";
import { cn } from "@/lib/utils";

const ICONS: Record<ConnectivityKind, typeof PlugZap> = {
  "browser-offline": WifiOff,
  "api-offline": PlugZap,
  "worker-offline-queued": ServerOff,
  "waiting-for-worker": Hourglass,
  "worker-not-responding": ServerOff,
};

/**
 * What is happening to a job when it is not simply progressing: a connectivity problem (never
 * shown as a failure), or, for a job that really failed, a short explanation and what to do.
 * The technical message stays in the terminal; only a sanitised excerpt is shown here.
 */
export function JobStatusNotice({
  job,
  failedStage,
  className,
}: {
  job: Job | null;
  /** Stage that failed and its message, from the pipeline view (more precise than the job). */
  failedStage?: { id: number; name: string; message: string | null } | null;
  className?: string;
}) {
  const backendStatus = useAppStore((s) => s.backendHealth.status);
  const offlineCause = useAppStore((s) => s.backendHealth.offlineCause);
  const lastConnectedAt = useAppStore((s) => s.backendHealth.lastConnectedAt);
  const worker = useAppStore((s) => s.worker);

  const notice = connectivityNotice({
    job,
    backendStatus,
    offlineCause,
    lastConnectedAt,
    worker,
    cloudMode: CLOUD_MODE,
  });

  // A queued cloud job's worker state is part of the queue panel (QueuePanel); say it once.
  const coveredByQueuePanel =
    CLOUD_MODE &&
    job?.status === "queued" &&
    (notice?.kind === "worker-offline-queued" || notice?.kind === "waiting-for-worker");
  if (notice && !coveredByQueuePanel) {
    const Icon = ICONS[notice.kind];
    return (
      <div
        role="status"
        aria-live="polite"
        className={cn(
          "flex items-start gap-2.5 rounded-sm border px-3 py-2.5",
          notice.kind === "waiting-for-worker" || notice.kind === "worker-offline-queued"
            ? "border-info/40 bg-info/8"
            : "border-warning/40 bg-warning/8",
          className,
        )}
      >
        <Icon className="mt-0.5 h-4 w-4 shrink-0 text-warning" strokeWidth={1.7} aria-hidden />
        <div className="min-w-0 text-[12px] leading-relaxed">
          <p className="font-medium text-ivory">{notice.title}</p>
          <p className="text-muted-foreground">{notice.detail}</p>
        </div>
      </div>
    );
  }

  const message = failedStage?.message ?? (job?.status === "failed" ? job.lastError : null);
  if (backendStatus === "connected" && (failedStage || job?.status === "failed")) {
    const explained = explainError(message, failedStage?.id ?? job?.failedStage?.id ?? null);
    const detail = safeDetail(message);
    return (
      <div
        role="alert"
        className={cn(
          "flex items-start gap-2.5 rounded-sm border border-destructive/40 bg-destructive/8 px-3 py-2.5",
          className,
        )}
      >
        <AlertTriangle
          className="mt-0.5 h-4 w-4 shrink-0 text-destructive"
          strokeWidth={1.7}
          aria-hidden
        />
        <div className="min-w-0 text-[12px] leading-relaxed">
          <p className="font-medium text-ivory">
            {explained.title}
            {failedStage ? (
              <span className="text-muted-foreground"> · stage {failedStage.id}</span>
            ) : null}
          </p>
          <p className="text-muted-foreground">{explained.hint}</p>
          {detail && (
            <p className="mono mt-1 break-words text-[10.5px] text-subtle">
              {detail} <span className="text-subtle/80">(full log in the terminal)</span>
            </p>
          )}
        </div>
      </div>
    );
  }
  return null;
}

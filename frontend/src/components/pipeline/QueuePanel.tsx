import { Clock, ServerOff } from "lucide-react";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { clockTime } from "@/lib/jobRecovery";
import { describeQueue } from "@/lib/queueStatus";
import { useAppStore } from "@/store/useAppStore";
import { cn } from "@/lib/utils";

/** Cloud mode: the current job's queue position, what is ahead and an approximate wait. */
export function QueuePanel({ className }: { className?: string }) {
  const job = useAppStore((s) => s.currentJob);
  const queue = useAppStore((s) => s.queue);
  const backendStatus = useAppStore((s) => s.backendHealth.status);
  const offlineCause = useAppStore((s) => s.backendHealth.offlineCause);
  const worker = useAppStore((s) => s.worker);
  if (!CLOUD_MODE || !job || job.status !== "queued") return null;
  const display = describeQueue({ job, queue, backendStatus, offlineCause, cloudMode: true });
  const updated = queue && queue.jobId === job.id ? clockTime(queue.checkedAt) : null;
  const Icon = display.tone === "warning" ? ServerOff : Clock;
  return (
    <section
      aria-label="Queue position"
      aria-live="polite"
      className={cn(
        "rounded-sm border px-3 py-2.5",
        display.tone === "warning" ? "border-warning/40 bg-warning/8" : "border-info/40 bg-info/8",
        className,
      )}
    >
      <div className="flex items-start gap-2.5">
        <Icon className="mt-0.5 h-4 w-4 shrink-0 text-info" strokeWidth={1.7} aria-hidden />
        <div className="min-w-0 space-y-1 text-[12px] leading-relaxed">
          <p className="text-[13px] font-medium text-ivory">{display.headline}</p>
          {display.details.map((line) => (
            <p key={line} className="text-muted-foreground">
              {line}
            </p>
          ))}
          {worker.known && (worker.state === "error" || worker.state === "waiting") && (
            <p className={worker.state === "error" ? "text-destructive" : "text-warning"}>
              {worker.state === "error"
                ? "The workstation reported a problem: "
                : "The workstation is busy: "}
              {worker.message ?? "it is not taking jobs right now."} Your job keeps its place.
            </p>
          )}
          {display.estimate && <p className="text-ivory">{display.estimate}</p>}
          {updated && (
            <p className="mono text-[10.5px] text-subtle">
              Updated {updated} · refreshes automatically
            </p>
          )}
        </div>
      </div>
    </section>
  );
}

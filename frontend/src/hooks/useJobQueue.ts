import { useEffect } from "react";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { refreshJobList } from "@/lib/jobActions";
import { mapQueueFromApi, nextQueuePollMs } from "@/lib/queueStatus";
import { apiFetch } from "@/services/api";
import { useAppStore } from "@/store/useAppStore";

/**
 * Cloud mode: keep the current job's queue position up to date.
 *
 * Polls only while the job is queued or running, the API is reachable and the tab is visible,
 * at the interval the API suggests (10 s queued, 30 s running) with jitter. The API answers from
 * a shared snapshot, so many clients cost little. When the job's status changes (it starts,
 * finishes, fails or is cancelled) the job list is refreshed so every view shows the real state.
 */
export function useJobQueue() {
  const jobId = useAppStore((s) => s.currentJob?.id ?? null);
  const status = useAppStore((s) => s.currentJob?.status ?? null);
  const backendStatus = useAppStore((s) => s.backendHealth.status);
  const backendUrl = useAppStore((s) => s.settings.backendUrl);

  useEffect(() => {
    const store = useAppStore.getState;
    if (!CLOUD_MODE || !jobId) {
      store().setQueue(null);
      return;
    }
    const active = status === "queued" || status === "running";
    if (!active || backendStatus !== "connected") return; // keep the last answer, shown as not live
    let timer: number | undefined;
    let disposed = false;

    const check = async () => {
      if (disposed || document.visibilityState === "hidden") return;
      let delay = 30_000;
      try {
        const data = mapQueueFromApi(
          await apiFetch<Record<string, unknown>>(`/api/jobs/${encodeURIComponent(jobId)}/queue`, {
            baseUrl: backendUrl,
          }),
        );
        if (disposed) return;
        const previous = store().queue;
        store().setQueue(data);
        if (
          data.status !== store().currentJob?.status ||
          (previous && previous.status !== data.status)
        ) {
          void refreshJobList(); // started, finished, failed or cancelled meanwhile
        }
        delay = nextQueuePollMs(data.pollAfterSeconds);
      } catch {
        delay = nextQueuePollMs(30); // the health check reports outages; retry gently
      }
      if (!disposed) timer = window.setTimeout(() => void check(), delay);
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        window.clearTimeout(timer);
        void check();
      }
    };
    void check();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [jobId, status, backendStatus, backendUrl]);
}

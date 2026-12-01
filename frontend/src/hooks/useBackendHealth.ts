import { useEffect } from "react";
import { toast } from "sonner";
import {
  initialHealthTracker,
  nextHealthDelayMs,
  offlineCause,
  recordHealthResult,
  type HealthTracker,
} from "@/lib/backendStatus";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { onBackendUnreachable } from "@/services/api";
import { fetchBackendDetails, offlineHealth, pingHealth } from "@/services/health";
import { useAppStore } from "@/store/useAppStore";

/**
 * Track backend availability with GET /health.
 *
 * - Checks on load, then every 15 s while connected.
 * - A failed check shows "Checking" and retries after 2.5 s; three consecutive failures
 *   confirm "Disconnected", after which checks back off exponentially from 5 s to 60 s with
 *   jitter (so open tabs do not hammer the API together).
 * - The time of the last successful check is kept while disconnected, and whether the browser
 *   itself is offline is recorded, so the UI can tell the two apart.
 * - After an outage, one "Connection restored" notice is shown; useJobsSync then reloads the
 *   real job state (progress shown during the outage is never presented as current).
 * - Paused while the tab is hidden; rechecks immediately when it becomes visible, when the
 *   browser comes back online, and when any API request fails to reach the backend.
 */
export function useBackendHealth() {
  const backendUrl = useAppStore((s) => s.settings.backendUrl);

  useEffect(() => {
    const store = useAppStore.getState;
    let tracker: HealthTracker = initialHealthTracker();
    let timer: number | undefined;
    let inFlight = false;
    let disposed = false;
    let wasOffline = false;
    const RESTORED_TOAST = "nc-connection-restored";
    const OFFLINE_TOAST = "nc-connection-lost";

    store().setBackendHealth({
      ...offlineHealth(backendUrl),
      status: "connecting",
      lastConnectedAt: store().backendHealth.lastConnectedAt ?? null,
    });

    const schedule = (delay: number) => {
      window.clearTimeout(timer);
      if (disposed || document.visibilityState === "hidden") return;
      timer = window.setTimeout(() => void check(), delay);
    };

    const check = async () => {
      if (disposed || inFlight) return;
      inFlight = true;
      const ok = await pingHealth(backendUrl);
      inFlight = false;
      if (disposed) return;
      const previous = tracker.phase;
      tracker = recordHealthResult(tracker, ok);

      if (tracker.phase === "connected") {
        const now = new Date().toISOString();
        store().setBackendHealth({
          status: "connected",
          url: backendUrl,
          lastHeartbeat: now,
          lastConnectedAt: now,
          offlineCause: null,
        });
        if (wasOffline) {
          wasOffline = false;
          toast.dismiss(OFFLINE_TOAST);
          toast.success("Connection restored", {
            id: RESTORED_TOAST,
            description: "Showing the latest job state from the server.",
          });
        }
        if (previous !== "connected") {
          const details = await fetchBackendDetails(backendUrl);
          if (!disposed) store().setBackendHealth(details);
        }
      } else if (tracker.phase === "checking") {
        store().setBackendStatus("connecting");
      } else {
        const cause = offlineCause(typeof navigator === "undefined" ? undefined : navigator.onLine);
        // Keep the last successful contact; only the status and the cause change.
        store().setBackendHealth({
          ...offlineHealth(backendUrl),
          lastHeartbeat: store().backendHealth.lastHeartbeat,
          lastConnectedAt: store().backendHealth.lastConnectedAt ?? null,
          offlineCause: cause,
        });
        if (!wasOffline && previous === "checking" && store().backendHealth.lastConnectedAt) {
          // Lost after having been connected: say so once (the banner stays visible meanwhile).
          toast.warning(
            cause === "browser-offline"
              ? "You are offline"
              : CLOUD_MODE
                ? "The NeuralCanvas API is not responding"
                : "The local backend is not responding",
            {
              id: OFFLINE_TOAST,
              description: "Reconnecting automatically. Your job keeps its place.",
            },
          );
        }
        wasOffline = true;
      }
      schedule(nextHealthDelayMs(tracker));
    };

    const checkNow = () => {
      window.clearTimeout(timer);
      void check();
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") checkNow();
      else window.clearTimeout(timer);
    };

    void check();
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("online", checkNow);
    window.addEventListener("offline", checkNow);
    // A failed API request while connected suggests a drop: check at once. While already
    // checking or offline, keep the normal retry/backoff schedule.
    const unsubscribe = onBackendUnreachable(() => {
      if (tracker.phase === "connected") checkNow();
    });

    return () => {
      disposed = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("online", checkNow);
      window.removeEventListener("offline", checkNow);
      unsubscribe();
    };
  }, [backendUrl]);
}

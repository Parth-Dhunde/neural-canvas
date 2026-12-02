import { useEffect } from "react";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { apiFetch } from "@/services/api";
import { useAppStore } from "@/store/useAppStore";

interface CloudCapabilities {
  limits?: {
    min_files_per_job?: number;
    max_files_per_job?: number;
    max_file_bytes?: number;
    max_job_bytes?: number;
  };
}

interface LocalConfig {
  photos?: { min_per_job?: number };
}

const WORKER_POLL_MS = 30_000;

const positive = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;

/**
 * Load the backend's photo rules (minimum per job, and in cloud mode the per-job count and size
 * limits) whenever the backend becomes reachable, so the UI enforces what the backend enforces.
 */
export function useBackendRules() {
  const status = useAppStore((s) => s.backendHealth.status);
  const backendUrl = useAppStore((s) => s.settings.backendUrl);

  useEffect(() => {
    if (status !== "connected") return;
    let cancelled = false;
    const load = async () => {
      try {
        if (CLOUD_MODE) {
          const caps = await apiFetch<CloudCapabilities>("/api/cloud/capabilities", {
            baseUrl: backendUrl,
          });
          if (cancelled) return;
          const limits = caps.limits ?? {};
          useAppStore.getState().setPhotoRules({
            ...(positive(limits.min_files_per_job) ? { minPhotos: limits.min_files_per_job } : {}),
            maxPhotosPerJob: positive(limits.max_files_per_job),
            maxJobBytes: positive(limits.max_job_bytes),
            ...(positive(limits.max_file_bytes) ? { maxFileBytes: limits.max_file_bytes } : {}),
          });
        } else {
          const config = await apiFetch<LocalConfig>("/api/system/config", { baseUrl: backendUrl });
          if (cancelled) return;
          const minimum = positive(config.photos?.min_per_job);
          useAppStore.getState().setPhotoRules({
            ...(minimum ? { minPhotos: minimum } : {}),
            maxPhotosPerJob: null,
            maxJobBytes: null,
          });
        }
      } catch {
        // Older backends do not report these; the defaults (six photos, no cap) stay.
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [status, backendUrl]);
}

interface WorkerApi {
  online: boolean;
  state?: "online" | "waiting" | "offline" | "error";
  message?: string | null;
  hardware?: Record<string, string | null> | null;
  last_seen: string | null;
  queued_jobs: number;
  running_jobs: number;
}

/**
 * Cloud mode: whether the GPU workstation is in contact with the API. Polled every 30 s while
 * the API is reachable and the tab is visible (one small request; the worker itself is never
 * contacted from the browser). Unknown while the API is unreachable.
 */
export function useWorkerStatus() {
  const status = useAppStore((s) => s.backendHealth.status);
  const backendUrl = useAppStore((s) => s.settings.backendUrl);

  useEffect(() => {
    if (!CLOUD_MODE) return;
    const store = useAppStore.getState;
    if (status !== "connected") {
      store().setWorker({ known: false });
      return;
    }
    let timer: number | undefined;
    let disposed = false;
    const check = async () => {
      if (disposed || document.visibilityState === "hidden") return;
      try {
        const data = await apiFetch<WorkerApi>("/api/cloud/worker", { baseUrl: backendUrl });
        if (disposed) return;
        store().setWorker({
          known: true,
          online: Boolean(data.online),
          state: data.state ?? (data.online ? "online" : "offline"),
          message: data.message ?? null,
          hardware: data.online ? (data.hardware ?? null) : null,
          lastSeen: data.last_seen ?? null,
          queuedJobs: data.queued_jobs ?? 0,
          runningJobs: data.running_jobs ?? 0,
          checkedAt: new Date().toISOString(),
        });
      } catch {
        // An older API without the route, or a transient error: keep the last known state.
      }
      if (!disposed) timer = window.setTimeout(() => void check(), WORKER_POLL_MS);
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
  }, [status, backendUrl]);
}

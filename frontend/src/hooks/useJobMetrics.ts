import { useCallback, useEffect, useState } from "react";
import type { JobMetricsApi } from "@/lib/jobMetrics";
import { getJobWithMetrics } from "@/services/jobs";
import { useAppStore } from "@/store/useAppStore";
import type { Job } from "@/types";

export type MetricsStatus = "idle" | "loading" | "ready" | "error";

/** While a job runs, its metrics are refreshed this often (stage timings, registration, …). */
const ACTIVE_REFRESH_MS = 10_000;

/**
 * Structured metrics for one job (GET /api/jobs/{id}). Refetches when the job's status or
 * progress changes in the synced job list, and periodically while it is running, so a page left
 * open follows the pipeline without polling every job's metrics.
 */
export function useJobMetrics(jobId: string | null) {
  const backendUrl = useAppStore((s) => s.settings.backendUrl);
  const listed = useAppStore((s) => (jobId ? s.jobs.find((j) => j.id === jobId) : undefined));
  const changeKey = listed ? `${listed.status}:${listed.progress}` : "";
  const active = listed?.status === "running" || listed?.status === "queued";
  const [metrics, setMetrics] = useState<JobMetricsApi | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [status, setStatus] = useState<MetricsStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    if (!jobId) {
      setMetrics(null);
      setJob(null);
      setStatus("idle");
      setError(null);
      return;
    }
    let cancelled = false;
    // Keep showing the previous values while a refresh is in flight.
    setStatus((prev) => (prev === "ready" ? prev : "loading"));
    getJobWithMetrics(jobId, backendUrl)
      .then((data) => {
        if (cancelled) return;
        setJob(data.job);
        setMetrics(data.metrics);
        setError(null);
        setStatus("ready");
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Could not load metrics");
        setStatus("error");
      });
    return () => {
      cancelled = true;
    };
  }, [jobId, backendUrl, changeKey, reloadToken]);

  // Reset when switching jobs so one job's numbers never show under another's name.
  useEffect(() => {
    setMetrics(null);
    setJob(null);
    setStatus(jobId ? "loading" : "idle");
  }, [jobId]);

  useEffect(() => {
    if (!jobId || !active) return;
    const timer = setInterval(() => setReloadToken((n) => n + 1), ACTIVE_REFRESH_MS);
    return () => clearInterval(timer);
  }, [jobId, active]);

  const reload = useCallback(() => setReloadToken((n) => n + 1), []);
  return { metrics, job, status, error, reload };
}

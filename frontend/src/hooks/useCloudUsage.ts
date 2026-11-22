import { useEffect, useState } from "react";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { getCloudUsage, type CloudUsage } from "@/services/cloud";
import { useAppStore } from "@/store/useAppStore";

const POLL_MS = 60_000;

/** Cloud storage and transfer budget, refreshed every minute while the tab is visible. */
export function useCloudUsage(): { usage: CloudUsage | null; error: string | null } {
  const status = useAppStore((s) => s.backendHealth.status);
  const backendUrl = useAppStore((s) => s.settings.backendUrl);
  const [usage, setUsage] = useState<CloudUsage | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!CLOUD_MODE || status !== "connected") return;
    let cancelled = false;
    const load = async () => {
      if (document.visibilityState === "hidden") return;
      try {
        const next = await getCloudUsage(backendUrl);
        if (!cancelled) {
          setUsage(next);
          setError(null);
        }
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : "Usage unavailable");
      }
    };
    void load();
    const id = window.setInterval(() => void load(), POLL_MS);
    const onVisible = () => document.visibilityState === "visible" && void load();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [status, backendUrl]);

  return { usage, error };
}

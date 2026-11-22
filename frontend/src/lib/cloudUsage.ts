// Pure helpers for presenting cloud usage (unit-tested with node --test).

export function formatGiB(bytes: number): string {
  return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
}

export interface UsageLike {
  storage: { logical_bytes: number; budget_bytes: number };
  bandwidth: {
    effective_used_bytes: number;
    limit_bytes: number;
    blocked: boolean;
    resets_at: string;
    meter_bytes: number | null;
    meter_stop_bytes: number;
  };
}

/** The banner shown when uploads or processing are blocked, or null when nothing is blocked. */
export function cloudBudgetBanner(usage: UsageLike | null): string | null {
  if (!usage) return null;
  const { bandwidth, storage } = usage;
  const resets = new Date(bandwidth.resets_at);
  const when = Number.isNaN(resets.getTime())
    ? "next month"
    : `${resets.toLocaleDateString(undefined, { day: "numeric", month: "long", timeZone: "UTC" })}, 00:00 UTC`;
  if (bandwidth.meter_bytes !== null && bandwidth.meter_bytes >= bandwidth.meter_stop_bytes) {
    return `Cloud transfers are stopped: Render's bandwidth meter is close to its free 5 GB limit. New uploads and processing resume on ${when}. Existing models can still be viewed and downloaded.`;
  }
  if (bandwidth.blocked) {
    return `Monthly cloud transfer budget used (${formatGiB(bandwidth.effective_used_bytes)} of ${formatGiB(bandwidth.limit_bytes)}). New uploads and processing resume on ${when}. Existing models can still be viewed and downloaded.`;
  }
  if (storage.logical_bytes >= storage.budget_bytes * 0.98) {
    return `Cloud storage is full (${formatGiB(storage.logical_bytes)} of ${formatGiB(storage.budget_bytes)}). Delete jobs you no longer need to upload new ones.`;
  }
  return null;
}

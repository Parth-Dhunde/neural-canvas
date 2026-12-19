import type { Accent } from "@/components/metrics/MetricBits";

/** Short wording and status tone for each Stage 5 clipping verdict (backend mesh_diagnostics.py). */
export const CLIPPING_VERDICT_WORDS: Record<string, { label: string; tone: Accent }> = {
  clear: { label: "Clear", tone: "success" },
  floaters_at_box: { label: "Floaters at box", tone: "success" },
  near_box: { label: "Near the box", tone: "warning" },
  clipped: { label: "Clipped", tone: "destructive" },
  box_mismatch: { label: "Box mismatch", tone: "warning" },
  box_unknown: { label: "Box unknown", tone: "teal" },
  empty: { label: "Empty mesh", tone: "destructive" },
  error: { label: "Check failed", tone: "teal" },
};

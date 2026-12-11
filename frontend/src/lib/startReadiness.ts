// Whether the dashboard may offer "Start reconstruction", and why not.
// Runtime-import free so it can be unit-tested with `node --test`.
import type { UploadsUnfinished } from "@/types";

export const UPLOAD_IN_PROGRESS_REASON =
  "Wait for the current upload to finish before starting reconstruction.";

/**
 * The message for original uploads that never finished (the backend refuses to start such a
 * job), e.g. "2 uploads unfinished: r_80.png, r_87.png. Retry these files before starting
 * reconstruction." Null when every upload has finished.
 */
export function unfinishedUploadsMessage(
  unfinished: UploadsUnfinished | null | undefined,
  shownNames = 5,
): string | null {
  const count = unfinished?.count ?? 0;
  if (count <= 0) return null;
  const names = (unfinished?.files ?? []).slice(0, shownNames);
  const more = count - names.length;
  const listed = names.length ? `: ${names.join(", ")}${more > 0 ? ` and ${more} more` : ""}` : "";
  const plural = count !== 1;
  return (
    `${count} upload${plural ? "s" : ""} unfinished${listed}. ` +
    `Retry ${plural ? "these files" : "this file"} before starting reconstruction.`
  );
}

export interface StartReadinessInput {
  hasJob: boolean;
  /** The backend/workstation is unreachable (shown as is). */
  offlineReason: string | null;
  /** This browser is uploading photos right now. */
  uploading: boolean;
  /** Original uploads the backend reports as not finished. */
  unfinished: UploadsUnfinished | null | undefined;
  /** Too few photos (null when the count is fine or the rule no longer applies). */
  photoBlock: string | null;
  imageCount: number;
  pipelineReady: boolean;
  pipelineRunning: boolean;
  pipelineComplete: boolean;
}

export interface StartReadiness {
  /** Why every start button is unavailable; null when starting is allowed. */
  blockReason: string | null;
  unfinishedMessage: string | null;
  /** Header "Start Reconstruction" button. */
  headerDisabled: boolean;
  /** Pipeline panel button. */
  panelDisabled: boolean;
  /** Show "N photos · ready to reconstruct" and its inline start button. */
  showReady: boolean;
  /** Inline start button (only rendered when `showReady`). */
  inlineDisabled: boolean;
}

/** One rule for every start button, matching what the backend accepts. */
export function startReadiness(input: StartReadinessInput): StartReadiness {
  const unfinishedMessage = unfinishedUploadsMessage(input.unfinished);
  const uploadReason = input.uploading ? UPLOAD_IN_PROGRESS_REASON : null;
  const blockReason = input.offlineReason ?? uploadReason ?? unfinishedMessage ?? input.photoBlock;
  const busy = input.pipelineRunning || input.pipelineComplete;
  const uploadsBlock = Boolean(uploadReason || unfinishedMessage);
  return {
    blockReason,
    unfinishedMessage,
    headerDisabled: !input.hasJob || busy || uploadsBlock || Boolean(blockReason),
    panelDisabled: !input.pipelineReady || busy || uploadsBlock || Boolean(blockReason),
    showReady: input.hasJob && input.imageCount > 0 && !busy && !uploadsBlock && !input.photoBlock,
    inlineDisabled: Boolean(blockReason),
  };
}

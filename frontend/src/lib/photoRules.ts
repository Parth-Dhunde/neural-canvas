// Photo requirements for a reconstruction and the guided capture checklist.
// Runtime-import free (pure helpers) so it is unit-tested with node --test.
//
// The backend enforces the same minimum (MIN_RECONSTRUCTION_PHOTOS locally, limits.min_files_per_job
// in the cloud) and reports it; this default is used until the backend has said otherwise.

export const DEFAULT_MIN_PHOTOS = 6;

export interface CaptureView {
  id: string;
  label: string;
  hint: string;
}

/** Suggested directions, in order. Six of them match the minimum; more photos are welcome. */
export const CAPTURE_VIEWS: readonly CaptureView[] = [
  { id: "front", label: "Front", hint: "Face the object straight on, filling most of the frame." },
  { id: "right", label: "Right side", hint: "Walk a quarter of the way around, to its right." },
  { id: "back", label: "Back", hint: "Keep walking until you face the back." },
  { id: "left", label: "Left side", hint: "Continue around to its left side." },
  { id: "top", label: "Top", hint: "Hold the camera above the object, looking down at it." },
  {
    id: "low",
    label: "Low angle",
    hint: "Crouch to a low corner (or tilt the object) to show the underside.",
  },
];

/** Advice shown with the checklist; deliberately makes no promise of success. */
export const CAPTURE_TIPS: readonly string[] = [
  "Keep the same object in every photo, with plenty of overlap between neighbouring shots.",
  "Move around the object between photos; several shots from one spot add nothing.",
  "Use even light, avoid motion blur, and keep the object sharp and in frame.",
  "More photos from in-between angles usually help, but six or more does not guarantee a good reconstruction.",
];

export interface PhotoProgress {
  count: number;
  minimum: number;
  remaining: number;
  ready: boolean;
  /** Short status, e.g. "4 of 6 photos · 2 more needed" or "8 photos · ready". */
  label: string;
}

export function photoProgress(count: number, minimum: number = DEFAULT_MIN_PHOTOS): PhotoProgress {
  const safeMin = Math.max(1, Math.floor(minimum));
  const safeCount = Math.max(0, Math.floor(count));
  const remaining = Math.max(0, safeMin - safeCount);
  const noun = safeCount === 1 ? "photo" : "photos";
  const label =
    remaining > 0
      ? `${safeCount} of ${safeMin} photos · ${remaining} more needed`
      : `${safeCount} ${noun} · ready`;
  return { count: safeCount, minimum: safeMin, remaining, ready: remaining === 0, label };
}

/** The suggested view for the next photo, or null once every suggested view has been taken. */
export function nextCaptureView(count: number): CaptureView | null {
  return CAPTURE_VIEWS[Math.max(0, Math.floor(count))] ?? null;
}

/** Same wording as the backend's refusal, for the client-side check. */
export function tooFewPhotosMessage(count: number, minimum: number = DEFAULT_MIN_PHOTOS): string {
  const have = `${count} photo${count === 1 ? "" : "s"}`;
  return (
    `This job has ${have}; at least ${minimum} are needed. Take overlapping photos of the ` +
    "object from different directions (front, back, both sides, above and below), " +
    "not several shots from the same spot."
  );
}

/** Why "Start reconstruction" is unavailable because of the photo count, or null. */
export function startBlockedByPhotos(
  count: number,
  minimum: number = DEFAULT_MIN_PHOTOS,
): string | null {
  return count < minimum ? tooFewPhotosMessage(count, minimum) : null;
}

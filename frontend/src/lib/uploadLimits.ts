/**
 * Client-side upload validation. There is no fixed cap on the number of photos: large
 * selections are sent in batches of UPLOAD_BATCH_SIZE (one request, and in cloud mode one set of
 * transfer tokens, per batch), and only the backend's own per-job limits apply (checkJobBudget).
 */

import { isSupportedImageFile } from "@/lib/uploadValidation";

export const MAX_UPLOAD_FILE_BYTES = 50 * 1024 * 1024;
export const UPLOAD_BATCH_SIZE = 20;

export interface UploadValidationResult {
  accepted: File[];
  warnings: string[];
  error: string | null;
}

export function validateUploadFiles(files: File[]): UploadValidationResult {
  const supported = files.filter(isSupportedImageFile);
  const warnings: string[] = [];

  if (supported.length === 0) {
    return {
      accepted: [],
      warnings,
      error: "No supported images selected (jpg, jpeg, png).",
    };
  }

  if (supported.length < files.length) {
    warnings.push(`Skipped ${files.length - supported.length} unsupported file(s).`);
  }

  const withinSize = supported.filter((file) => file.size <= MAX_UPLOAD_FILE_BYTES);
  if (withinSize.length < supported.length) {
    warnings.push(`Skipped ${supported.length - withinSize.length} file(s) over 50 MB.`);
  }

  if (withinSize.length === 0) {
    return {
      accepted: [],
      warnings,
      error: "All selected images exceed the 50 MB limit.",
    };
  }

  return { accepted: withinSize, warnings, error: null };
}

export interface JobBudget {
  /** Per-job photo count limit from the backend, or null when it sets none. */
  maxPhotosPerJob: number | null;
  /** Per-job upload size limit in bytes, or null when it sets none. */
  maxJobBytes: number | null;
}

/**
 * Whether adding `files` to a job that already holds `existingCount` photos (`existingBytes`
 * bytes, when known) stays within the backend's per-job limits. Returns the reason it does not.
 */
export function checkJobBudget(
  files: readonly { size: number }[],
  budget: JobBudget,
  existingCount = 0,
  existingBytes = 0,
): string | null {
  const count = existingCount + files.length;
  if (budget.maxPhotosPerJob !== null && count > budget.maxPhotosPerJob) {
    return (
      `This job can hold at most ${budget.maxPhotosPerJob} photos (a limit set by the backend); ` +
      `it would have ${count}. Remove ${count - budget.maxPhotosPerJob} photo(s) or start another job.`
    );
  }
  const bytes = existingBytes + files.reduce((sum, file) => sum + file.size, 0);
  if (budget.maxJobBytes !== null && bytes > budget.maxJobBytes) {
    const mb = (n: number) => `${Math.ceil(n / (1024 * 1024))} MB`;
    return (
      `A job's photos can total at most ${mb(budget.maxJobBytes)}; these would make ${mb(bytes)}. ` +
      "Remove some photos, or use smaller ones (most phones have a lower-resolution setting)."
    );
  }
  return null;
}

export function chunkUploadFiles(files: File[]): File[][] {
  const batches: File[][] = [];
  for (let index = 0; index < files.length; index += UPLOAD_BATCH_SIZE) {
    batches.push(files.slice(index, index + UPLOAD_BATCH_SIZE));
  }
  return batches;
}

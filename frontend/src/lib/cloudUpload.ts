// Cloud upload logic: name sanitising and the per-file retry state machine.
// Runtime-import free (no DOM, no fetch) so it is unit-tested with node --test.

export interface UploadGrant {
  status: "ready" | "done" | "error";
  token?: string;
  detail?: string;
  code?: string;
}

export interface SendResult {
  status: number;
  retryAfterSeconds?: number;
  detail?: string;
}

export interface FileUploadDeps {
  requestGrant: () => Promise<UploadGrant>;
  send: (token: string) => Promise<SendResult>;
  isCommitted: () => Promise<boolean>;
  sleep: (ms: number) => Promise<void>;
  maxGrants?: number;
  maxBusyRetries?: number;
  confirmPollMs?: number;
  confirmTimeoutMs?: number;
}

const SAFE = /[^A-Za-z0-9._-]/g;

/** Server-accepted file name: [A-Za-z0-9][A-Za-z0-9._-]{0,127}, unique within the upload. */
export function cloudSafeName(original: string, taken: Set<string>): string {
  const dot = original.lastIndexOf(".");
  const ext = (dot > 0 ? original.slice(dot) : "").toLowerCase().replace(SAFE, "");
  let stem = (dot > 0 ? original.slice(0, dot) : original).replace(SAFE, "_");
  if (!/^[A-Za-z0-9]/.test(stem)) stem = `img_${stem}`;
  stem = stem.slice(0, 120 - ext.length) || "img";
  let candidate = `${stem}${ext}`;
  for (let n = 2; taken.has(candidate.toLowerCase()); n += 1) candidate = `${stem}_${n}${ext}`;
  taken.add(candidate.toLowerCase());
  return candidate;
}

export class UploadRejectedError extends Error {}

/**
 * Upload one file. A busy server (503) is retried with the same token, which it did not use;
 * a failed transfer (timeout, interruption) gets a new token, at most `maxGrants` in total;
 * a rejection (wrong content) is final; "pending" (202) waits for the server's confirmation.
 */
export async function uploadOneFile(deps: FileUploadDeps): Promise<"uploaded" | "already"> {
  const maxGrants = deps.maxGrants ?? 3;
  const maxBusy = deps.maxBusyRetries ?? 60;
  const pollMs = deps.confirmPollMs ?? 5000;
  const confirmTimeout = deps.confirmTimeoutMs ?? 10 * 60 * 1000;
  let lastProblem = "The upload failed.";
  for (let grantNo = 0; grantNo < maxGrants; grantNo += 1) {
    const grant = await deps.requestGrant();
    if (grant.status === "done") return "already";
    if (grant.status !== "ready" || !grant.token) {
      throw new UploadRejectedError(grant.detail ?? "The server refused this file.");
    }
    for (let busy = 0; busy <= maxBusy; busy += 1) {
      const result = await deps.send(grant.token);
      if (result.status === 201) return "uploaded";
      if (result.status === 503) {
        await deps.sleep(Math.max(1, result.retryAfterSeconds ?? 5) * 1000);
        continue;
      }
      if (result.status === 202) {
        for (let waited = 0; waited < confirmTimeout; waited += pollMs) {
          await deps.sleep(pollMs);
          if (await deps.isCommitted()) return "uploaded";
        }
        throw new Error(
          "The server is still confirming this upload. Check the job again in a few minutes.",
        );
      }
      if (result.status === 422 || result.status === 413 || result.status === 423) {
        throw new UploadRejectedError(result.detail ?? "The file was rejected.");
      }
      if (result.status === 429 || result.status === 507) {
        throw new Error(result.detail ?? "A cloud limit was reached.");
      }
      lastProblem = result.detail ?? `Upload failed (${result.status || "network error"}).`;
      break; // new token for the next attempt
    }
  }
  throw new Error(`${lastProblem} Gave up after ${maxGrants} attempts.`);
}

/** Run tasks with at most `limit` in flight; results keep input order. */
export async function runPool<T, R>(
  items: T[],
  limit: number,
  task: (item: T, index: number) => Promise<R>,
): Promise<R[]> {
  const results: R[] = new Array(items.length);
  let next = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) {
      const index = next;
      next += 1;
      results[index] = await task(items[index], index);
    }
  });
  await Promise.all(workers);
  return results;
}

import { CLOUD_TRANSFER_URL } from "@/lib/cloudMode";
import {
  cloudSafeName,
  runPool,
  uploadOneFile,
  type SendResult,
  type UploadGrant,
} from "@/lib/cloudUpload";
import type { UploadApiResponse } from "@/lib/mapJob";
import { apiFetch } from "./api";

export interface CloudUsage {
  storage: {
    logical_bytes: number;
    unexplained_bytes: number;
    observed_bytes: number;
    budget_bytes: number;
    scanned_at: string | null;
  };
  bandwidth: {
    month: string;
    effective_used_bytes: number;
    app_estimate_bytes: number;
    meter_bytes: number | null;
    meter_read_at: string | null;
    meter_stale: boolean;
    limit_bytes: number;
    max_limit_bytes: number;
    meter_stop_bytes: number;
    remaining_bytes: number;
    blocked: boolean;
    resets_at: string;
  };
  download_estimate_30d_bytes: number;
}

export async function getCloudUsage(baseUrl?: string): Promise<CloudUsage> {
  return apiFetch<CloudUsage>("/api/cloud/usage", { baseUrl });
}

async function sha256Hex(file: File): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

function contentType(file: File): "image/jpeg" | "image/png" {
  return file.type === "image/png" || file.name.toLowerCase().endsWith(".png")
    ? "image/png"
    : "image/jpeg";
}

interface PreparedFile {
  file: File;
  name: string;
  size: number;
  sha256: string;
  content_type: "image/jpeg" | "image/png";
}

async function requestGrants(jobId: string, files: PreparedFile[], baseUrl?: string) {
  const data = await apiFetch<{ uploads: (UploadGrant & { name: string })[] }>(
    `/api/cloud/jobs/${encodeURIComponent(jobId)}/uploads`,
    {
      method: "POST",
      baseUrl,
      body: JSON.stringify({
        files: files.map(({ name, size, sha256, content_type }) => ({
          name,
          size,
          sha256,
          content_type,
        })),
      }),
    },
  );
  return new Map(data.uploads.map((grant) => [grant.name, grant]));
}

function sendFile(
  token: string,
  file: File,
  onProgress: (loaded: number) => void,
): Promise<SendResult> {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${CLOUD_TRANSFER_URL}/api/transfer/upload`);
    xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (event) => onProgress(event.loaded);
    xhr.onload = () => {
      let detail: string | undefined;
      try {
        detail = (JSON.parse(xhr.responseText) as { detail?: string }).detail;
      } catch {
        detail = undefined;
      }
      resolve({
        status: xhr.status,
        retryAfterSeconds: Number(xhr.getResponseHeader("Retry-After") ?? "") || undefined,
        detail,
      });
    };
    xhr.onerror = () => resolve({ status: 0, detail: "The upload connection failed." });
    xhr.ontimeout = () => resolve({ status: 0, detail: "The upload timed out." });
    xhr.send(file);
  });
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/** Upload images to a cloud job: SHA-256 in the browser, tokens from the API, bodies to Render. */
export async function cloudUploadImages(
  jobId: string,
  files: File[],
  baseUrl?: string,
  onProgress?: (percent: number) => void,
): Promise<UploadApiResponse> {
  const taken = new Set<string>();
  const prepared: PreparedFile[] = [];
  for (const file of files) {
    prepared.push({
      file,
      name: cloudSafeName(file.name, taken),
      size: file.size,
      sha256: await sha256Hex(file),
      content_type: contentType(file),
    });
  }
  const totalBytes = prepared.reduce((sum, f) => sum + f.size, 0) || 1;
  const loaded = new Map<string, number>();
  const report = () =>
    onProgress?.(
      Math.min(
        99,
        Math.round(([...loaded.values()].reduce((a, b) => a + b, 0) / totalBytes) * 100),
      ),
    );

  let grants = await requestGrants(jobId, prepared, baseUrl);
  const uploaded: string[] = [];
  const failures: string[] = [];
  await runPool(prepared, 2, async (item) => {
    let first = true;
    try {
      const outcome = await uploadOneFile({
        requestGrant: async () => {
          if (first && grants.has(item.name)) {
            first = false;
            return grants.get(item.name)!;
          }
          grants = await requestGrants(jobId, [item], baseUrl);
          return (
            grants.get(item.name) ?? { status: "error", detail: "No upload slot was returned." }
          );
        },
        send: (token) =>
          sendFile(token, item.file, (bytes) => {
            loaded.set(item.name, bytes);
            report();
          }),
        isCommitted: async () => {
          const states = await apiFetch<{ files: { name: string; state: string }[] }>(
            `/api/cloud/jobs/${encodeURIComponent(jobId)}/uploads`,
            { baseUrl },
          );
          return states.files.some((f) => f.name === item.name && f.state === "committed");
        },
        sleep,
      });
      loaded.set(item.name, item.size);
      report();
      if (outcome === "uploaded" || outcome === "already") uploaded.push(item.name);
    } catch (error) {
      failures.push(`${item.name}: ${error instanceof Error ? error.message : "upload failed"}`);
    }
  });
  if (failures.length) {
    throw new Error(
      `${failures.length} of ${prepared.length} file(s) failed. ${failures.slice(0, 3).join(" · ")}` +
        (uploaded.length ? ` (${uploaded.length} uploaded; retry to finish the rest.)` : ""),
    );
  }
  onProgress?.(100);
  return {
    job_id: jobId,
    uploaded,
    image_count: uploaded.length,
    uploaded_at: new Date().toISOString(),
    previews: [],
  };
}

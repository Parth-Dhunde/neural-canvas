// Cloud deployment mode (Vercel frontend + Render API). Runtime-import free for node --test.
//
// Only public, non-secret values are read here (VITE_* variables are bundled into the browser).
// The owner token lives in the Vercel server environment and never reaches this code.

const env = import.meta.env as Record<string, string | undefined> | undefined;

/** True when this build talks to the cloud API through the same-origin server proxy. */
export const CLOUD_MODE = env?.VITE_CLOUD_MODE === "1";

/** Public URL of the Render API's transfer route host (uploads go there directly). */
export const CLOUD_TRANSFER_URL = (env?.VITE_TRANSFER_URL ?? "").replace(/\/+$/, "");

export const CLOUD_UNSUPPORTED_MESSAGE =
  "Not available in cloud mode: cloud jobs run the whole pipeline on the GPU worker.";

export const CLOUD_NOTICE =
  "NeuralCanvas runs reconstruction jobs on the project owner's GPU workstation. Uploaded jobs wait in a queue until the workstation is online, so processing may not start immediately. Uploads, the job list and finished models are always available.";

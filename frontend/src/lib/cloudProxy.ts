// Same-origin proxy from the Vercel server to the Render API (server-side only).
//
// The browser never sees the owner token: it is added here from the server environment.
// Incoming Authorization and Cookie headers are dropped; redirects (presigned B2 URLs) are
// passed back to the browser unfollowed; every response is marked no-store.

export interface ProxyEnv {
  cloudApiUrl: string;
  ownerToken: string;
}

const PROXIED = /^\/(api\/|health$|version$)/;
const BLOCKED = /^\/api\/(transfer|worker)\//;
const FORWARD_REQUEST_HEADERS = ["accept", "content-type", "idempotency-key"];
const FORWARD_RESPONSE_HEADERS = ["content-type", "location", "retry-after"];
export const MAX_PROXY_BODY_BYTES = 1024 * 1024;

export function proxyEnvFrom(env: Record<string, string | undefined>): ProxyEnv | null {
  if (env.CLOUD_MODE !== "1") return null;
  const cloudApiUrl = (env.CLOUD_API_URL ?? "").replace(/\/+$/, "");
  const ownerToken = env.OWNER_TOKEN ?? "";
  if (!/^https:\/\/|^http:\/\/127\.0\.0\.1:/.test(cloudApiUrl) || ownerToken.length < 32)
    return null;
  return { cloudApiUrl, ownerToken };
}

export function shouldProxy(pathname: string): boolean {
  return PROXIED.test(pathname);
}

function json(status: number, detail: string): Response {
  return new Response(JSON.stringify({ detail }), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

export async function proxyToCloud(
  request: Request,
  env: ProxyEnv,
  fetchImpl: typeof fetch = fetch,
): Promise<Response> {
  const url = new URL(request.url);
  if (BLOCKED.test(url.pathname)) return json(404, "Not found.");
  const headers = new Headers();
  for (const name of FORWARD_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  headers.set("authorization", `Bearer ${env.ownerToken}`);
  let body: ArrayBuffer | undefined;
  if (request.method !== "GET" && request.method !== "HEAD") {
    const declared = Number(request.headers.get("content-length") ?? "0");
    if (declared > MAX_PROXY_BODY_BYTES) return json(413, "Request body too large.");
    body = await request.arrayBuffer();
    if (body.byteLength > MAX_PROXY_BODY_BYTES) return json(413, "Request body too large.");
  }
  let upstream: Response;
  try {
    upstream = await fetchImpl(`${env.cloudApiUrl}${url.pathname}${url.search}`, {
      method: request.method,
      headers,
      body,
      redirect: "manual",
      // Render's free instance takes about a minute to wake up.
      signal: AbortSignal.timeout(75_000),
    });
  } catch {
    return json(
      502,
      "The cloud API could not be reached. It may be starting up; try again shortly.",
    );
  }
  const out = new Headers({ "cache-control": "no-store" });
  for (const name of FORWARD_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) out.set(name, value);
  }
  return new Response(upstream.body, { status: upstream.status, headers: out });
}

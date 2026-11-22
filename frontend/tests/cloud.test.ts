import assert from "node:assert/strict";
import { test } from "node:test";
import {
  cloudSafeName,
  runPool,
  uploadOneFile,
  UploadRejectedError,
  type SendResult,
} from "@/lib/cloudUpload";
import { MAX_PROXY_BODY_BYTES, proxyEnvFrom, proxyToCloud, shouldProxy } from "@/lib/cloudProxy";
import { cloudBudgetBanner } from "@/lib/cloudUsage";

const noSleep = async () => {};

test("cloudSafeName produces server-accepted, unique names", () => {
  const taken = new Set<string>();
  assert.equal(cloudSafeName("IMG 0001.JPG", taken), "IMG_0001.jpg");
  assert.equal(cloudSafeName("IMG 0001.jpg", taken), "IMG_0001_2.jpg");
  assert.equal(cloudSafeName(".hidden.png", taken), "img_.hidden.png");
  assert.match(cloudSafeName("фото.jpg", taken), /^[A-Za-z0-9][A-Za-z0-9._-]*\.jpg$/);
  assert.ok(cloudSafeName(`${"a".repeat(300)}.jpg`, taken).length <= 128);
});

function deps(
  responses: SendResult[],
  grants: { status: "ready" | "done" | "error"; token?: string; detail?: string }[] = [],
) {
  const sent: string[] = [];
  let grantNo = 0;
  return {
    sent,
    deps: {
      requestGrant: async () =>
        grants[grantNo++] ?? { status: "ready" as const, token: `t${grantNo}` },
      send: async (token: string) => {
        sent.push(token);
        return responses.shift() ?? { status: 201 };
      },
      isCommitted: async () => true,
      sleep: noSleep,
      confirmPollMs: 1,
      confirmTimeoutMs: 5,
    },
  };
}

test("a busy server (503) is retried with the same, unused token", async () => {
  const { sent, deps: d } = deps([
    { status: 503, retryAfterSeconds: 1 },
    { status: 503 },
    { status: 201 },
  ]);
  assert.equal(await uploadOneFile(d), "uploaded");
  assert.deepEqual(sent, ["t1", "t1", "t1"]);
});

test("an interrupted transfer gets a new token, at most three in total", async () => {
  const { sent, deps: d } = deps([{ status: 408 }, { status: 0 }, { status: 201 }]);
  assert.equal(await uploadOneFile(d), "uploaded");
  assert.deepEqual(sent, ["t1", "t2", "t3"]);
  const failing = deps([{ status: 408 }, { status: 408 }, { status: 408 }]);
  await assert.rejects(uploadOneFile(failing.deps), /Gave up after 3 attempts/);
});

test("a rejected file is final and a pending upload waits for confirmation", async () => {
  await assert.rejects(
    uploadOneFile(deps([{ status: 422, detail: "SHA-256 mismatch" }]).deps),
    UploadRejectedError,
  );
  assert.equal(await uploadOneFile(deps([{ status: 202 }]).deps), "uploaded");
  assert.equal(await uploadOneFile(deps([], [{ status: "done" }]).deps), "already");
  await assert.rejects(
    uploadOneFile(deps([{ status: 429, detail: "budget used" }]).deps),
    /budget used/,
  );
});

test("runPool keeps order and limits concurrency", async () => {
  let active = 0;
  let peak = 0;
  const out = await runPool([1, 2, 3, 4, 5], 2, async (n) => {
    active += 1;
    peak = Math.max(peak, active);
    await new Promise((r) => setTimeout(r, 5));
    active -= 1;
    return n * 10;
  });
  assert.deepEqual(out, [10, 20, 30, 40, 50]);
  assert.equal(peak, 2);
});

const ENV = { cloudApiUrl: "https://api.example.invalid", ownerToken: "o".repeat(40) };

test("proxy env needs cloud mode, an https API URL and a real token", () => {
  assert.equal(
    proxyEnvFrom({
      CLOUD_MODE: "1",
      CLOUD_API_URL: "https://x.invalid/",
      OWNER_TOKEN: "t".repeat(40),
    })?.cloudApiUrl,
    "https://x.invalid",
  );
  assert.equal(
    proxyEnvFrom({ CLOUD_API_URL: "https://x.invalid", OWNER_TOKEN: "t".repeat(40) }),
    null,
  );
  assert.equal(
    proxyEnvFrom({
      CLOUD_MODE: "1",
      CLOUD_API_URL: "http://x.invalid",
      OWNER_TOKEN: "t".repeat(40),
    }),
    null,
  );
  assert.equal(
    proxyEnvFrom({ CLOUD_MODE: "1", CLOUD_API_URL: "https://x.invalid", OWNER_TOKEN: "short" }),
    null,
  );
  assert.ok(
    shouldProxy("/api/jobs") &&
      shouldProxy("/health") &&
      !shouldProxy("/jobs") &&
      !shouldProxy("/healthz"),
  );
});

test("proxy adds the owner token, drops browser credentials and passes redirects through", async () => {
  let seen: { url: string; init: RequestInit } | null = null;
  const fakeFetch = (async (url: string, init: RequestInit) => {
    seen = { url, init };
    return new Response(null, {
      status: 302,
      headers: { location: "https://b2.example/x?versionId=v", "set-cookie": "a=b" },
    });
  }) as unknown as typeof fetch;
  const request = new Request("https://site.example/api/jobs/job_000001/mesh?x=1", {
    headers: {
      authorization: "Bearer stolen",
      cookie: "_vercel_jwt=abc",
      accept: "application/json",
    },
  });
  const response = await proxyToCloud(request, ENV, fakeFetch);
  assert.equal(response.status, 302);
  assert.equal(response.headers.get("location"), "https://b2.example/x?versionId=v");
  assert.equal(response.headers.get("set-cookie"), null);
  assert.equal(response.headers.get("cache-control"), "no-store");
  const init = seen!.init;
  const headers = new Headers(init.headers);
  assert.equal(seen!.url, "https://api.example.invalid/api/jobs/job_000001/mesh?x=1");
  assert.equal(headers.get("authorization"), `Bearer ${ENV.ownerToken}`);
  assert.equal(headers.get("cookie"), null);
  assert.equal(init.redirect, "manual");
});

test("proxy blocks transfer and worker routes, oversized bodies and reports an unreachable API", async () => {
  const never = (async () => {
    throw new Error("should not be called");
  }) as unknown as typeof fetch;
  assert.equal(
    (
      await proxyToCloud(
        new Request("https://s/api/worker/v1/claim", { method: "POST" }),
        ENV,
        never,
      )
    ).status,
    404,
  );
  assert.equal(
    (
      await proxyToCloud(
        new Request("https://s/api/transfer/upload", { method: "POST" }),
        ENV,
        never,
      )
    ).status,
    404,
  );
  const big = new Request("https://s/api/jobs", {
    method: "POST",
    body: "x".repeat(MAX_PROXY_BODY_BYTES + 1),
  });
  assert.equal((await proxyToCloud(big, ENV, never)).status, 413);
  const down = (async () => {
    throw new TypeError("fetch failed");
  }) as unknown as typeof fetch;
  assert.equal((await proxyToCloud(new Request("https://s/health"), ENV, down)).status, 502);
});

test("budget banner text for exhausted budget, meter stop and full storage", () => {
  const base = {
    storage: { logical_bytes: 1, budget_bytes: 100 },
    bandwidth: {
      effective_used_bytes: 3.5 * 1024 ** 3,
      limit_bytes: 3.5 * 1024 ** 3,
      blocked: false,
      resets_at: "2026-12-01T00:00:00Z",
      meter_bytes: null as number | null,
      meter_stop_bytes: 4.5e9,
    },
  };
  assert.equal(cloudBudgetBanner(base), null);
  assert.match(
    cloudBudgetBanner({ ...base, bandwidth: { ...base.bandwidth, blocked: true } })!,
    /Monthly cloud transfer budget used \(3\.50 GiB of 3\.50 GiB\)\. New uploads and processing resume on .+, 00:00 UTC\. Existing models can still be viewed and downloaded\./,
  );
  assert.match(
    cloudBudgetBanner({ ...base, bandwidth: { ...base.bandwidth, meter_bytes: 4.6e9 } })!,
    /bandwidth meter/,
  );
  assert.match(
    cloudBudgetBanner({ ...base, storage: { logical_bytes: 99, budget_bytes: 100 } })!,
    /storage is full/,
  );
});

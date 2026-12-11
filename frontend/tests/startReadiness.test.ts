// Start-button readiness with unfinished cloud uploads (run with `npm test`).
// Reproduces production job_000004: 118 committed uploads and 2 left pending (r_80, r_87).
import assert from "node:assert/strict";
import { test } from "node:test";
import { uploadOneFile } from "../src/lib/cloudUpload.ts";
import { mapUploadsUnfinished } from "../src/lib/mapJob.ts";
import {
  startReadiness,
  unfinishedUploadsMessage,
  UPLOAD_IN_PROGRESS_REASON,
  type StartReadinessInput,
} from "../src/lib/startReadiness.ts";

const JOB_000004 = { count: 2, files: ["r_80.png", "r_87.png"], truncated: false };

const ready: StartReadinessInput = {
  hasJob: true,
  offlineReason: null,
  uploading: false,
  unfinished: null,
  photoBlock: null,
  imageCount: 118,
  pipelineReady: true,
  pipelineRunning: false,
  pipelineComplete: false,
};

test("a job with every upload committed can start from every button", () => {
  const state = startReadiness(ready);
  assert.equal(state.blockReason, null);
  assert.equal(state.headerDisabled, false);
  assert.equal(state.panelDisabled, false);
  assert.equal(state.inlineDisabled, false);
  assert.equal(state.showReady, true);
});

test("118 committed and 2 unfinished uploads: every start button is disabled, with the names", () => {
  // As the backend reports it: Upload stays incomplete, so the pipeline is not ready either.
  const state = startReadiness({ ...ready, unfinished: JOB_000004, pipelineReady: false });
  const message =
    "2 uploads unfinished: r_80.png, r_87.png. Retry these files before starting reconstruction.";
  assert.equal(state.unfinishedMessage, message);
  assert.equal(state.blockReason, message);
  assert.equal(state.headerDisabled, true);
  assert.equal(state.panelDisabled, true);
  assert.equal(state.inlineDisabled, true);
  assert.equal(state.showReady, false); // never claims "ready to reconstruct"
  // Even if the pipeline view lagged and still said ready, the buttons stay disabled.
  const lagging = startReadiness({ ...ready, unfinished: JOB_000004 });
  assert.equal(lagging.headerDisabled && lagging.panelDisabled && !lagging.showReady, true);
});

test("an upload in progress disables every start button", () => {
  const state = startReadiness({ ...ready, uploading: true });
  assert.equal(state.blockReason, UPLOAD_IN_PROGRESS_REASON);
  assert.equal(state.headerDisabled, true);
  assert.equal(state.panelDisabled, true);
  assert.equal(state.inlineDisabled, true);
  assert.equal(state.showReady, false);
});

test("reasons are ordered: offline, uploading, unfinished, then too few photos", () => {
  const all = {
    ...ready,
    offlineReason: "API offline",
    uploading: true,
    unfinished: JOB_000004,
    photoBlock: "too few",
  };
  assert.equal(startReadiness(all).blockReason, "API offline");
  assert.equal(
    startReadiness({ ...all, offlineReason: null }).blockReason,
    UPLOAD_IN_PROGRESS_REASON,
  );
  assert.match(
    startReadiness({ ...all, offlineReason: null, uploading: false }).blockReason!,
    /^2 uploads unfinished/,
  );
  const photos = startReadiness({ ...ready, photoBlock: "too few", imageCount: 3 });
  assert.equal(photos.blockReason, "too few");
  assert.equal(photos.showReady, false);
});

test("the unfinished message lists a few names and counts the rest", () => {
  assert.equal(unfinishedUploadsMessage(null), null);
  assert.equal(unfinishedUploadsMessage({ count: 0, files: [], truncated: false }), null);
  assert.equal(
    unfinishedUploadsMessage({ count: 1, files: ["a.png"], truncated: false }),
    "1 upload unfinished: a.png. Retry this file before starting reconstruction.",
  );
  const many = Array.from({ length: 50 }, (_, i) => `f${i}.png`);
  assert.equal(
    unfinishedUploadsMessage({ count: 60, files: many, truncated: true }),
    "60 uploads unfinished: f0.png, f1.png, f2.png, f3.png, f4.png and 55 more. " +
      "Retry these files before starting reconstruction.",
  );
});

test("the job mapping reads the backend's uploads_unfinished", () => {
  assert.deepEqual(mapUploadsUnfinished(JOB_000004), JOB_000004);
  assert.equal(mapUploadsUnfinished({ count: 0, files: [], truncated: false }), null);
  assert.equal(mapUploadsUnfinished(undefined), null); // local mode: no such field
  assert.deepEqual(mapUploadsUnfinished({ count: 3, files: ["a.png"] }), {
    count: 3,
    files: ["a.png"],
    truncated: true,
  });
});

test("a 202 upload that is never confirmed fails the file instead of counting it", async () => {
  const sent: string[] = [];
  let grants = 0;
  let polls = 0;
  await assert.rejects(
    uploadOneFile({
      requestGrant: async () => {
        grants += 1;
        return { status: "ready", token: `t${grants}` };
      },
      send: async (token) => {
        sent.push(token);
        return { status: 202, detail: "Saved status is being confirmed. Check again shortly." };
      },
      isCommitted: async () => {
        polls += 1;
        return false; // the reconciler never confirms it (nothing reached B2)
      },
      sleep: async () => undefined,
      confirmPollMs: 1,
      confirmTimeoutMs: 5,
    }),
    /still confirming this upload/,
  );
  assert.deepEqual(sent, ["t1"]); // no second token while the outcome is unknown
  assert.equal(grants, 1);
  assert.ok(polls >= 1);
});

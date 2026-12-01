// Photo minimum, capture guide, accepted formats and duplicate detection.
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  dHashFromGrey,
  duplicateNotes,
  findNearDuplicates,
  hammingDistance,
  type Fingerprinted,
} from "@/lib/duplicates";
import {
  declaredKind,
  isAcceptedKind,
  sniffImageKind,
  unsupportedReason,
} from "@/lib/imageFormats";
import {
  CAPTURE_TIPS,
  CAPTURE_VIEWS,
  DEFAULT_MIN_PHOTOS,
  nextCaptureView,
  photoProgress,
  startBlockedByPhotos,
  tooFewPhotosMessage,
} from "@/lib/photoRules";

// ---------------------------------------------------------------- minimum and guide
test("fewer than six photos block the start; six are accepted", () => {
  assert.equal(DEFAULT_MIN_PHOTOS, 6);
  for (const count of [0, 1, 5]) assert.ok(startBlockedByPhotos(count));
  assert.equal(startBlockedByPhotos(6), null);
  assert.equal(startBlockedByPhotos(250), null); // no upper limit on photos
  assert.match(startBlockedByPhotos(5) ?? "", /5 photos; at least 6 are needed/);
  assert.match(tooFewPhotosMessage(1), /^This job has 1 photo;/);
});

test("progress counts what is still needed", () => {
  assert.deepEqual(photoProgress(4), {
    count: 4,
    minimum: 6,
    remaining: 2,
    ready: false,
    label: "4 of 6 photos · 2 more needed",
  });
  assert.equal(photoProgress(6).label, "6 photos · ready");
  assert.equal(photoProgress(1, 1).label, "1 photo · ready");
  assert.equal(photoProgress(3, 8).remaining, 5); // the backend's minimum is used when known
});

test("the capture guide covers six directions and promises nothing", () => {
  assert.deepEqual(
    CAPTURE_VIEWS.map((v) => v.id),
    ["front", "right", "back", "left", "top", "low"],
  );
  assert.equal(nextCaptureView(0)?.label, "Front");
  assert.equal(nextCaptureView(5)?.id, "low");
  assert.equal(nextCaptureView(6), null);
  const advice = CAPTURE_TIPS.join(" ");
  assert.match(advice, /overlap/);
  assert.match(advice, /does not guarantee/);
});

// ---------------------------------------------------------------- formats
const bytes = (...values: (number | string)[]) =>
  new Uint8Array(
    values.flatMap((v) => (typeof v === "string" ? [...v].map((c) => c.charCodeAt(0)) : [v])),
  );

test("JPEG and PNG are recognised from their first bytes", () => {
  assert.equal(sniffImageKind(bytes(0xff, 0xd8, 0xff, 0xe1)), "jpeg");
  assert.equal(sniffImageKind(bytes(0x89, "PNG", 0x0d, 0x0a, 0x1a, 0x0a)), "png");
});

test("common phone formats are identified and refused with advice", () => {
  assert.equal(sniffImageKind(bytes(0, 0, 0, 0x18, "ftypheic")), "heic");
  assert.equal(sniffImageKind(bytes(0, 0, 0, 0x18, "ftypmif1")), "heic");
  assert.equal(sniffImageKind(bytes(0, 0, 0, 0x1c, "ftypavif")), "avif");
  assert.equal(sniffImageKind(bytes("RIFF", 0, 0, 0, 0, "WEBP")), "webp");
  assert.equal(sniffImageKind(bytes("GIF89a")), "gif");
  assert.equal(sniffImageKind(bytes(1, 2, 3)), "unknown");
  assert.ok(!isAcceptedKind("heic") && isAcceptedKind("jpeg") && isAcceptedKind("png"));
  assert.match(unsupportedReason("heic"), /HEIC\/HEIF photos are not supported.*JPEG/);
  assert.match(unsupportedReason("webp"), /WEBP images are not supported/);
});

test("Android pickers: a type without an extension, or an extension without a type", () => {
  assert.equal(declaredKind({ name: "1000123456", type: "image/jpeg" }), "jpeg");
  assert.equal(declaredKind({ name: "IMG_1.JPG", type: "" }), "jpeg");
  assert.equal(declaredKind({ name: "IMG_2.heic", type: "image/heic" }), "heic");
  assert.equal(declaredKind({ name: "photo", type: "" }), "unknown");
});

// ---------------------------------------------------------------- duplicates
const grey = (fn: (x: number, y: number) => number) =>
  Array.from({ length: 72 }, (_, i) => fn(i % 9, Math.floor(i / 9)));

test("dHash fingerprints and distances", () => {
  const ramp = dHashFromGrey(grey((x) => 255 - x * 20)); // every left pixel brighter
  assert.equal(ramp, "ffffffffffffffff");
  assert.equal(dHashFromGrey(grey((x) => x * 20)), "0000000000000000");
  assert.equal(hammingDistance("ffffffffffffffff", "0000000000000000"), 64);
  assert.equal(hammingDistance("ffffffffffffffff", "fffffffffffffffe"), 1);
  assert.throws(() => dHashFromGrey([1, 2, 3]));
});

test("nearly identical photos are paired, distinct views are not", () => {
  const items: Fingerprinted[] = [
    { key: "1", name: "front.jpg", hash: "f0f0f0f0f0f0f0f0", size: 10 },
    { key: "2", name: "front-again.jpg", hash: "f0f0f0f0f0f0f0f1", size: 11 },
    { key: "3", name: "back.jpg", hash: "0f0f0f0f0f0f0f0f", size: 12 },
    { key: "4", name: "copy.jpg", hash: "0f0f0f0f0f0f0f0f", size: 12 },
  ];
  const pairs = findNearDuplicates(items);
  assert.deepEqual(
    pairs.map((p) => [p.a.name, p.b.name, p.identical]),
    [
      ["front.jpg", "front-again.jpg", false],
      ["back.jpg", "copy.jpg", true],
    ],
  );
  assert.match(duplicateNotes(pairs)[0], /2 pair\(s\) of photos look nearly identical/);
  assert.deepEqual(duplicateNotes([]), []);
  assert.deepEqual(findNearDuplicates(items.slice(0, 1)), []);
});

// ---------------------------------------------------------------- screening real File objects
test("screening checks the bytes, not only the name", async () => {
  const { screenImageFile, screenImageFiles, rejectionNotes } = await import("@/lib/imageFormats");
  const jpeg = new File([new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2])], "a.jpg", {
    type: "image/jpeg",
  });
  const heicNamedJpg = new File([bytes(0, 0, 0, 0x18, "ftypheic", 0, 0)], "b.jpg", {
    type: "image/jpeg",
  });
  const heic = new File([bytes(0, 0, 0, 0x18, "ftypheic")], "c.HEIC", { type: "image/heic" });
  const empty = new File([], "d.jpg", { type: "image/jpeg" });
  const noExtJpeg = new File([new Uint8Array([0xff, 0xd8, 0xff, 0xdb])], "1000123", { type: "" });
  const text = new File(["hello"], "notes.txt", { type: "text/plain" });
  assert.deepEqual(await screenImageFile(jpeg), { ok: true });
  assert.match(((await screenImageFile(heicNamedJpg)) as { reason: string }).reason, /HEIC/);
  assert.match(((await screenImageFile(heic)) as { reason: string }).reason, /HEIC/);
  assert.match(((await screenImageFile(empty)) as { reason: string }).reason, /empty/);
  assert.deepEqual(await screenImageFile(noExtJpeg), { ok: true }); // Android picker, no extension
  assert.equal((await screenImageFile(text)).ok, false);
  const { accepted, rejected } = await screenImageFiles(
    [jpeg, heicNamedJpg, heic, noExtJpeg].map((file) => ({ file })),
  );
  assert.deepEqual(
    accepted.map((a) => a.file.name),
    ["a.jpg", "1000123"],
  );
  const notes = rejectionNotes(rejected.map((r) => ({ name: r.item.file.name, reason: r.reason })));
  assert.equal(notes.length, 1);
  assert.match(notes[0], /^Skipped 2 file\(s\) \(b\.jpg, c\.HEIC\): HEIC/);
});

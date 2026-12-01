import assert from "node:assert/strict";
import { test } from "node:test";
import {
  buildSelection,
  candidatesFromFileList,
  emptyReport,
  filesForUpload,
  MAX_DEPTH,
  removeFromSelection,
  selectionNotes,
  traverseDirectoryHandle,
  traverseEntries,
  type DirectoryHandleLike,
  type FileEntryLike,
  type FileHandleLike,
  type TraversalResult,
} from "@/lib/datasetSelection";
import { checkJobBudget, chunkUploadFiles, validateUploadFiles } from "@/lib/uploadLimits";

const img = (name: string, size = 1000, lastModified = 1) =>
  new File([new Uint8Array(size)], name, {
    type: name.endsWith(".png")
      ? "image/png"
      : name.match(/\.jpe?g$/i)
        ? "image/jpeg"
        : "text/plain",
    lastModified,
  });

// ---------------------------------------------------------------- fake FileSystemEntry trees
type Tree = { [name: string]: Tree | File | "unreadable" };

function entry(
  name: string,
  node: Tree | File | "unreadable",
  parent: string,
  batchSize = 2,
): FileEntryLike {
  const fullPath = `${parent}/${name}`;
  if (node instanceof File) {
    return { isFile: true, isDirectory: false, name, fullPath, file: (ok) => ok(node) };
  }
  if (node === "unreadable") {
    return {
      isFile: false,
      isDirectory: true,
      name,
      fullPath,
      createReader: () => ({
        readEntries: (_ok, fail) => fail?.(new DOMException("denied", "NotReadableError")),
      }),
    };
  }
  const children = Object.entries(node).map(([n, child]) => entry(n, child, fullPath, batchSize));
  return {
    isFile: false,
    isDirectory: true,
    name,
    fullPath,
    createReader: () => {
      let offset = 0;
      // readEntries returns children in batches, then an empty batch (like Chromium's 100).
      return {
        readEntries: (ok) => {
          const batch = children.slice(offset, offset + batchSize);
          offset += batchSize;
          setTimeout(() => ok(batch), 0);
        },
      };
    },
  };
}

function handle(name: string, node: Tree): DirectoryHandleLike {
  return {
    kind: "directory",
    name,
    values: async function* () {
      for (const [childName, child] of Object.entries(node)) {
        if (child instanceof File) {
          yield { kind: "file", name: childName, getFile: async () => child } as FileHandleLike;
        } else if (child === "unreadable") {
          yield {
            kind: "directory",
            name: childName,
            values: () => ({
              [Symbol.asyncIterator]: () => ({
                next: () => Promise.reject(new DOMException("denied", "NotAllowedError")),
              }),
            }),
          } as DirectoryHandleLike;
        } else {
          yield handle(childName, child);
        }
      }
    },
  };
}

const dataset: Tree = {
  "IMG_0001.JPG": img("IMG_0001.JPG"),
  "notes.txt": img("notes.txt"),
  left: { "0001.jpg": img("0001.jpg", 2000), deeper: { "0002.png": img("0002.png", 3000) } },
  right: { "0001.jpg": img("0001.jpg", 2500) },
  empty: {},
  locked: "unreadable",
};

test("multiple image selection from Browse files", () => {
  const files = [img("a.jpg"), img("b.png"), img("c.jpeg"), img("readme.md")];
  const report = buildSelection(
    emptyReport(),
    {
      candidates: candidatesFromFileList(files),
      inaccessible: [],
      emptyFolders: [],
      truncated: false,
    },
    500,
  );
  assert.deepEqual(
    report.images.map((i) => i.relativePath),
    ["a.jpg", "b.png", "c.jpeg"],
  );
  assert.deepEqual(report.unsupported, ["readme.md"]);
  assert.equal(report.totalBytes, 3000);
});

test("Browse folder keeps webkitRelativePath for nested files", () => {
  const nested = img("0001.jpg");
  Object.defineProperty(nested, "webkitRelativePath", { value: "scan/left/deep/0001.jpg" });
  const [candidate] = candidatesFromFileList([nested]);
  assert.equal(candidate.relativePath, "scan/left/deep/0001.jpg");
});

test("folder drag and drop walks nested folders, batches, empty and unreadable folders", async () => {
  const result = await traverseEntries([entry("scan", dataset, "")]);
  assert.deepEqual(result.candidates.map((c) => c.relativePath).sort(), [
    "scan/IMG_0001.JPG",
    "scan/left/0001.jpg",
    "scan/left/deeper/0002.png",
    "scan/notes.txt",
    "scan/right/0001.jpg",
  ]);
  assert.deepEqual(result.emptyFolders, ["scan/empty"]);
  assert.deepEqual(result.inaccessible, ["scan/locked"]);
  const report = buildSelection(emptyReport(), result, 500);
  assert.equal(report.images.length, 4);
  // Same name in two folders: the second gets a folder-qualified, unique upload name
  const names = report.images.map((i) => i.uploadName).sort();
  assert.equal(new Set(names.map((n) => n.toLowerCase())).size, 4);
  assert.ok(names.includes("right__0001.jpg") || names.includes("left__0001.jpg"));
  const notes = selectionNotes(report, 500).join(" ");
  assert.match(notes, /unsupported/);
  assert.match(notes, /empty folder/);
  assert.match(notes, /Could not read 1 item/);
});

test("dropping individual images still works alongside folders", async () => {
  const result = await traverseEntries([
    entry("x.jpg", img("x.jpg"), ""),
    entry("set", { "y.jpg": img("y.jpg") }, ""),
  ]);
  assert.deepEqual(
    result.candidates.map((c) => c.relativePath),
    ["x.jpg", "set/y.jpg"],
  );
});

test("File System Access directory handles: nested, empty and denied folders", async () => {
  const result = await traverseDirectoryHandle(handle("scan", dataset));
  assert.equal(result.candidates.length, 5);
  assert.deepEqual(result.emptyFolders, ["scan/empty"]);
  assert.deepEqual(result.inaccessible, ["scan/locked"]);
});

test("an empty folder produces no images and a clear note", async () => {
  const result = await traverseEntries([entry("nothing", {}, "")]);
  const report = buildSelection(emptyReport(), result, 500);
  assert.equal(report.images.length, 0);
  assert.deepEqual(report.emptyFolders, ["nothing"]);
});

test("unsupported formats and oversized images are skipped with notes", () => {
  const big = img("huge.jpg", 51 * 1024 * 1024);
  const report = buildSelection(
    emptyReport(),
    {
      candidates: candidatesFromFileList([img("a.gif"), img("b.heic"), big, img("ok.jpg")]),
      inaccessible: [],
      emptyFolders: [],
      truncated: false,
    },
    500,
  );
  assert.deepEqual(
    report.images.map((i) => i.relativePath),
    ["ok.jpg"],
  );
  assert.deepEqual(report.unsupported, ["a.gif", "b.heic"]);
  assert.deepEqual(report.oversized, ["huge.jpg"]);
});

test("duplicates are ignored across repeated picks and drop-then-pick", async () => {
  const a = img("a.jpg", 10, 5);
  const first = buildSelection(
    emptyReport(),
    {
      candidates: [{ file: a, relativePath: "a.jpg" }],
      inaccessible: [],
      emptyFolders: [],
      truncated: false,
    },
    500,
  );
  const again = buildSelection(
    first,
    {
      candidates: [{ file: a, relativePath: "a.jpg" }],
      inaccessible: [],
      emptyFolders: [],
      truncated: false,
    },
    500,
  );
  assert.equal(again.images.length, 1);
  assert.equal(again.duplicates, 1);
  // The same file reached through its folder after being picked on its own
  const viaFolder = buildSelection(
    again,
    {
      candidates: [{ file: a, relativePath: "set/a.jpg" }],
      inaccessible: [],
      emptyFolders: [],
      truncated: false,
    },
    500,
  );
  assert.equal(viaFolder.images.length, 1);
  // Different files that share a name in different folders are both kept
  const two = buildSelection(
    emptyReport(),
    {
      candidates: [
        { file: img("same.jpg", 10, 1), relativePath: "set/a/same.jpg" },
        { file: img("same.jpg", 11, 2), relativePath: "set/b/same.jpg" },
      ],
      inaccessible: [],
      emptyFolders: [],
      truncated: false,
    },
    500,
  );
  assert.equal(two.images.length, 2);
  assert.deepEqual(
    filesForUpload(two).map((f) => f.name),
    ["same.jpg", "b__same.jpg"],
  );
});

test("deeply nested datasets are read to depth, and a depth bomb is cut off safely", async () => {
  let tree: Tree = { "leaf.jpg": img("leaf.jpg") };
  for (let i = 30; i > 0; i -= 1) tree = { [`d${i}`]: tree };
  const deep = await traverseEntries([entry("root", tree, "")]);
  assert.equal(deep.candidates.length, 1);
  assert.match(deep.candidates[0].relativePath, /^root\/d1\/d2\/.*\/d30\/leaf\.jpg$/);
  assert.equal(deep.truncated, false);
  let bomb: Tree = { "x.jpg": img("x.jpg") };
  for (let i = 0; i < MAX_DEPTH + 5; i += 1) bomb = { [`n${i}`]: bomb };
  const cut = await traverseEntries([entry("bomb", bomb, "")]);
  assert.equal(cut.truncated, true);
  assert.equal(cut.candidates.length, 0);
});

test("a backend per-job limit stops the selection with a note that names it", () => {
  const candidates = Array.from({ length: 120 }, (_, i) => ({
    file: img(`f${i}.jpg`, 10, i),
    relativePath: `set/f${i}.jpg`,
  }));
  const report = buildSelection(
    emptyReport(),
    { candidates, inaccessible: [], emptyFolders: [], truncated: false } as TraversalResult,
    100,
  );
  assert.equal(report.images.length, 100);
  assert.equal(report.overLimit, 20);
  assert.match(
    selectionNotes(report, 100).join(" "),
    /at most 100 photos \(a limit set by the backend\)/,
  );
});

test("without a backend limit there is no cap: 1000 photos are all selected", () => {
  const candidates = Array.from({ length: 1000 }, (_, i) => ({
    file: img(`f${i}.jpg`, 10, i),
    relativePath: `set/f${i}.jpg`,
  }));
  const report = buildSelection(
    emptyReport(),
    { candidates, inaccessible: [], emptyFolders: [], truncated: false } as TraversalResult,
    Infinity,
  );
  assert.equal(report.images.length, 1000);
  assert.equal(report.overLimit, 0);
  assert.equal(validateUploadFiles(report.images.map((i) => i.file)).accepted.length, 1000);
  assert.equal(chunkUploadFiles(report.images.map((i) => i.file)).length, 50); // batches of 20
});

test("selections accumulate across picks and single photos can be removed", () => {
  const pick = (names: string[]) =>
    ({
      candidates: names.map((n, i) => ({ file: img(n, 100 + i, i), relativePath: n })),
      inaccessible: [],
      emptyFolders: [],
      truncated: false,
    }) as TraversalResult;
  let report = buildSelection(emptyReport(), pick(["a.jpg", "b.jpg"]), Infinity);
  report = buildSelection(report, pick(["c.jpg"]), Infinity); // a second gallery pick
  // Phones may name every camera capture "image.jpg": both are kept, under unique names.
  report = buildSelection(report, pick(["image.jpg"]), Infinity);
  report = buildSelection(
    report,
    { ...pick([]), candidates: [{ file: img("image.jpg", 555, 99), relativePath: "image.jpg" }] },
    Infinity,
  );
  assert.deepEqual(
    report.images.map((i) => i.uploadName),
    ["a.jpg", "b.jpg", "c.jpg", "image.jpg", "image_2.jpg"],
  );
  const without = removeFromSelection(report, "b.jpg");
  assert.deepEqual(
    without.images.map((i) => i.uploadName),
    ["a.jpg", "c.jpg", "image.jpg", "image_2.jpg"],
  );
  assert.equal(without.totalBytes, report.totalBytes - 101);
  assert.equal(removeFromSelection(without, "missing.jpg"), without);
});

test("the per-job budget check names the limit that would be exceeded", () => {
  const files = Array.from({ length: 10 }, () => ({ size: 30 * 1024 * 1024 }));
  assert.equal(checkJobBudget(files, { maxPhotosPerJob: null, maxJobBytes: null }), null);
  assert.match(
    checkJobBudget(files, { maxPhotosPerJob: 12, maxJobBytes: null }, 5) ?? "",
    /at most 12 photos .* would have 15\. Remove 3/,
  );
  assert.match(
    checkJobBudget(files, { maxPhotosPerJob: null, maxJobBytes: 200 * 1024 * 1024 }) ?? "",
    /at most 200 MB; these would make 300 MB/,
  );
  assert.equal(
    checkJobBudget(files, { maxPhotosPerJob: 2000, maxJobBytes: 500 * 1024 * 1024 }),
    null,
  );
});

test("existing upload validation and batching are unchanged", () => {
  const files = [img("a.jpg"), img("b.txt"), img("c.png")];
  const result = validateUploadFiles(files);
  assert.equal(result.accepted.length, 2);
  assert.match(result.warnings[0], /Skipped 1 unsupported/);
  assert.equal(chunkUploadFiles(Array.from({ length: 45 }, (_, i) => img(`${i}.jpg`))).length, 3);
  // Renamed upload copies keep content and type
  const renamed = filesForUpload({
    ...emptyReport(),
    images: [{ file: img("a.jpg", 7), relativePath: "s/a.jpg", uploadName: "s__a.jpg" }],
  });
  assert.equal(renamed[0].name, "s__a.jpg");
  assert.equal(renamed[0].size, 7);
  assert.equal(renamed[0].type, "image/jpeg");
});

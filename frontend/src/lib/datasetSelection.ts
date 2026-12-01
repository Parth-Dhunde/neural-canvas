// Dataset selection: turn picked or dropped files and folders into a reviewed list of images.
// Runtime-import free (only pure helpers) so it is unit-tested with node --test using fakes.
//
// Sources, all produced by native browser pickers (a web page cannot browse arbitrary paths):
// - <input type="file" multiple>                     → FileList (relative path = file name)
// - <input type="file" webkitdirectory>              → FileList with webkitRelativePath
// - drag and drop                                    → FileSystemEntry trees (webkitGetAsEntry)
// - window.showDirectoryPicker (File System Access)  → FileSystemDirectoryHandle trees

import { isSupportedImageFile } from "@/lib/uploadValidation";

export const MAX_FILE_BYTES = 50 * 1024 * 1024;
/** Stop walking huge trees: entries visited (files and folders) per selection. */
export const MAX_ENTRIES_VISITED = 20_000;
export const MAX_DEPTH = 64;

export interface Candidate {
  file: File;
  /** Path inside the picked or dropped folder, "/"-separated, e.g. "scan/left/IMG_0001.jpg". */
  relativePath: string;
}

export interface TraversalResult {
  candidates: Candidate[];
  /** Folders that could not be read (permission denied, removed while reading). */
  inaccessible: string[];
  /** Folders (at any depth) that contained no files at all. */
  emptyFolders: string[];
  /** True when the walk stopped early at MAX_ENTRIES_VISITED or MAX_DEPTH. */
  truncated: boolean;
}

export interface SelectedImage {
  file: File;
  relativePath: string;
  /** Name sent to the backend; unique within the selection, folder-qualified on collisions. */
  uploadName: string;
}

export interface SelectionReport {
  images: SelectedImage[];
  unsupported: string[];
  oversized: string[];
  duplicates: number;
  inaccessible: string[];
  emptyFolders: string[];
  /** Images left out because the job would exceed the backend's per-job photo limit. */
  overLimit: number;
  truncated: boolean;
  totalBytes: number;
}

export function emptyReport(): SelectionReport {
  return {
    images: [],
    unsupported: [],
    oversized: [],
    duplicates: 0,
    inaccessible: [],
    emptyFolders: [],
    overLimit: 0,
    truncated: false,
    totalBytes: 0,
  };
}

function normalisePath(path: string): string {
  return path
    .replace(/\\/g, "/")
    .replace(/^\/+/, "")
    .replace(/\/{2,}/g, "/");
}

function identity(file: File, relativePath: string): string {
  return `${normalisePath(relativePath).toLowerCase()}\u0000${file.size}\u0000${file.lastModified}`;
}

/** Candidates from an <input type="file"> FileList (with or without webkitdirectory). */
export function candidatesFromFileList(files: ArrayLike<File>): Candidate[] {
  return Array.from(files).map((file) => {
    const rel = (file as File & { webkitRelativePath?: string }).webkitRelativePath;
    return { file, relativePath: normalisePath(rel || file.name) };
  });
}

// ----------------------------------------------------------------------------- entry trees
export interface FileEntryLike {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  fullPath: string;
  file?: (success: (file: File) => void, error?: (err: unknown) => void) => void;
  createReader?: () => {
    readEntries: (
      success: (entries: FileEntryLike[]) => void,
      error?: (err: unknown) => void,
    ) => void;
  };
}

function readFile(entry: FileEntryLike): Promise<File | null> {
  return new Promise((resolve) => {
    if (!entry.file) return resolve(null);
    entry.file(resolve, () => resolve(null));
  });
}

/** All children of a directory: readEntries returns batches until an empty one. */
function readAllEntries(entry: FileEntryLike): Promise<FileEntryLike[] | null> {
  return new Promise((resolve) => {
    if (!entry.createReader) return resolve(null);
    const reader = entry.createReader();
    const all: FileEntryLike[] = [];
    const next = () =>
      reader.readEntries(
        (batch) => {
          if (batch.length === 0) return resolve(all);
          all.push(...batch);
          next();
        },
        () => resolve(all.length ? all : null),
      );
    next();
  });
}

/** Walk dropped entries (files and folders, nested to any depth up to MAX_DEPTH). */
export async function traverseEntries(roots: FileEntryLike[]): Promise<TraversalResult> {
  const result: TraversalResult = {
    candidates: [],
    inaccessible: [],
    emptyFolders: [],
    truncated: false,
  };
  let visited = 0;
  const walk = async (entry: FileEntryLike, depth: number): Promise<void> => {
    if (visited >= MAX_ENTRIES_VISITED || depth > MAX_DEPTH) {
      result.truncated = true;
      return;
    }
    visited += 1;
    const path = normalisePath(entry.fullPath || entry.name);
    if (entry.isFile) {
      const file = await readFile(entry);
      if (file) result.candidates.push({ file, relativePath: path });
      else result.inaccessible.push(path);
      return;
    }
    if (!entry.isDirectory) return;
    const children = await readAllEntries(entry);
    if (children === null) {
      result.inaccessible.push(path);
      return;
    }
    if (children.length === 0) result.emptyFolders.push(path);
    for (const child of children) await walk(child, depth + 1);
  };
  for (const root of roots) await walk(root, 0);
  return result;
}

// ----------------------------------------------------------------------------- directory handles
export interface DirectoryHandleLike {
  kind: "directory";
  name: string;
  values: () => AsyncIterable<DirectoryHandleLike | FileHandleLike>;
}

export interface FileHandleLike {
  kind: "file";
  name: string;
  getFile: () => Promise<File>;
}

/** Walk a folder chosen with window.showDirectoryPicker (File System Access API). */
export async function traverseDirectoryHandle(root: DirectoryHandleLike): Promise<TraversalResult> {
  const result: TraversalResult = {
    candidates: [],
    inaccessible: [],
    emptyFolders: [],
    truncated: false,
  };
  let visited = 0;
  const walk = async (dir: DirectoryHandleLike, path: string, depth: number): Promise<void> => {
    if (visited >= MAX_ENTRIES_VISITED || depth > MAX_DEPTH) {
      result.truncated = true;
      return;
    }
    visited += 1;
    let count = 0;
    try {
      for await (const child of dir.values()) {
        count += 1;
        const childPath = `${path}/${child.name}`;
        if (child.kind === "file") {
          visited += 1;
          try {
            result.candidates.push({ file: await child.getFile(), relativePath: childPath });
          } catch {
            result.inaccessible.push(childPath);
          }
        } else {
          await walk(child, childPath, depth + 1);
        }
        if (visited >= MAX_ENTRIES_VISITED) {
          result.truncated = true;
          return;
        }
      }
    } catch {
      result.inaccessible.push(path);
      return;
    }
    if (count === 0) result.emptyFolders.push(path);
  };
  await walk(root, root.name, 0);
  return result;
}

// ----------------------------------------------------------------------------- building the list
function sanitise(segment: string): string {
  return segment.replace(/[^A-Za-z0-9._-]/g, "_");
}

function folderQualifiedName(relativePath: string): string {
  const parts = normalisePath(relativePath).split("/");
  // Drop the picked folder's own name; keep the sub-folders that make the name unique.
  const meaningful = parts.length > 1 ? parts.slice(1) : parts;
  return meaningful.map(sanitise).join("__");
}

/**
 * Merge new candidates into an existing selection: keep supported images under the size limit,
 * drop exact duplicates (same path, size and modification time), give each image a unique
 * upload name, and stop at `maxFiles` (the backend's per-job limit; Infinity when it sets none).
 */
export function buildSelection(
  existing: SelectionReport,
  added: TraversalResult,
  maxFiles: number,
): SelectionReport {
  const report: SelectionReport = {
    ...existing,
    images: [...existing.images],
    unsupported: [...existing.unsupported],
    oversized: [...existing.oversized],
    inaccessible: [...existing.inaccessible, ...added.inaccessible],
    emptyFolders: [...existing.emptyFolders, ...added.emptyFolders],
    truncated: existing.truncated || added.truncated,
  };
  const seen = new Set(report.images.map((image) => identity(image.file, image.relativePath)));
  // The same file reached twice (e.g. dropped, then picked again from its folder).
  const fileKeyOf = (file: File) => `${file.name}\u0000${file.size}\u0000${file.lastModified}`;
  const seenFiles = new Set(report.images.map((image) => fileKeyOf(image.file)));
  const seenLoose = new Set(
    report.images
      .filter((image) => !image.relativePath.includes("/"))
      .map((image) => fileKeyOf(image.file)),
  );
  const names = new Set(report.images.map((image) => image.uploadName.toLowerCase()));

  for (const candidate of added.candidates) {
    const { file } = candidate;
    const relativePath = normalisePath(candidate.relativePath || file.name);
    if (!isSupportedImageFile(file)) {
      report.unsupported.push(relativePath);
      continue;
    }
    if (file.size > MAX_FILE_BYTES) {
      report.oversized.push(relativePath);
      continue;
    }
    const key = identity(file, relativePath);
    const fileKey = fileKeyOf(file);
    const loose = !relativePath.includes("/");
    // A loose file (picked on its own) matching a file already selected, from any folder, or
    // any file matching a loose one, is the same file reached twice.
    if (seen.has(key) || (seenFiles.has(fileKey) && (loose || seenLoose.has(fileKey)))) {
      report.duplicates += 1;
      continue;
    }
    if (report.images.length >= maxFiles) {
      report.overLimit += 1;
      continue;
    }
    let uploadName = file.name;
    if (names.has(uploadName.toLowerCase())) uploadName = folderQualifiedName(relativePath);
    for (let n = 2; names.has(uploadName.toLowerCase()); n += 1) {
      const dot = uploadName.lastIndexOf(".");
      uploadName =
        dot > 0 ? `${uploadName.slice(0, dot)}_${n}${uploadName.slice(dot)}` : `${uploadName}_${n}`;
    }
    seen.add(key);
    seenFiles.add(fileKey);
    if (loose) seenLoose.add(fileKey);
    names.add(uploadName.toLowerCase());
    report.images.push({ file, relativePath, uploadName });
    report.totalBytes += file.size;
  }
  return report;
}

/** The selection without one image (identified by its unique upload name). */
export function removeFromSelection(report: SelectionReport, uploadName: string): SelectionReport {
  const removed = report.images.find((image) => image.uploadName === uploadName);
  if (!removed) return report;
  return {
    ...report,
    images: report.images.filter((image) => image !== removed),
    totalBytes: report.totalBytes - removed.file.size,
    overLimit: 0,
  };
}

/** Files to upload, renamed where needed so names stay unique (File contents are not copied). */
export function filesForUpload(report: SelectionReport): File[] {
  return report.images.map(({ file, uploadName }) =>
    uploadName === file.name
      ? file
      : new File([file], uploadName, { type: file.type, lastModified: file.lastModified }),
  );
}

/** Short human-readable notes about what was left out. */
export function selectionNotes(report: SelectionReport, maxFiles: number): string[] {
  const notes: string[] = [];
  const list = (items: string[]) =>
    items.slice(0, 3).join(", ") + (items.length > 3 ? ` and ${items.length - 3} more` : "");
  if (report.unsupported.length)
    notes.push(
      `Skipped ${report.unsupported.length} unsupported file(s) (only JPG, JPEG and PNG): ${list(report.unsupported)}`,
    );
  if (report.oversized.length)
    notes.push(`Skipped ${report.oversized.length} image(s) over 50 MB: ${list(report.oversized)}`);
  if (report.duplicates) notes.push(`Ignored ${report.duplicates} duplicate file(s).`);
  if (report.inaccessible.length)
    notes.push(
      `Could not read ${report.inaccessible.length} item(s), probably due to permissions: ${list(report.inaccessible)}`,
    );
  if (report.emptyFolders.length)
    notes.push(`${report.emptyFolders.length} empty folder(s): ${list(report.emptyFolders)}`);
  if (report.overLimit)
    notes.push(
      `${report.overLimit} more image(s) were not added: this job can hold at most ${maxFiles} ` +
        "photos (a limit set by the backend).",
    );
  if (report.truncated)
    notes.push(
      "Stopped reading a very large or very deep folder tree; not every file was examined.",
    );
  return notes;
}

import { traverseEntries, type FileEntryLike, type TraversalResult } from "@/lib/datasetSelection";

/**
 * Read a drop: files and whole folders (nested to any depth). Entries must be taken from the
 * DataTransfer synchronously, before the first await, or the browser empties it.
 */
export function collectFromDataTransfer(dataTransfer: DataTransfer): Promise<TraversalResult> {
  const entries: FileEntryLike[] = [];
  const loose: File[] = [];
  const items = dataTransfer.items ? Array.from(dataTransfer.items) : [];
  for (const item of items) {
    if (item.kind !== "file") continue;
    const entry = (item.webkitGetAsEntry?.() ?? null) as FileEntryLike | null;
    if (entry) entries.push(entry);
    else {
      const file = item.getAsFile();
      if (file) loose.push(file);
    }
  }
  if (entries.length === 0 && loose.length === 0) loose.push(...Array.from(dataTransfer.files));
  return traverseEntries(entries).then((result) => ({
    ...result,
    candidates: [...result.candidates, ...loose.map((file) => ({ file, relativePath: file.name }))],
  }));
}

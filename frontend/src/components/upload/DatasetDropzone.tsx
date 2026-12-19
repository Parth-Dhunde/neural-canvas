import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Camera, FileImage, FolderOpen, Images, Upload, X } from "lucide-react";
import { toast } from "sonner";
import { ButtonPro } from "@/components/ui-pro/Panel";
import { CaptureGuide } from "@/components/upload/CaptureGuide";
import { PhotoTray } from "@/components/upload/PhotoTray";
import {
  clearStoredPhotos,
  deleteStoredPhoto,
  loadStoredPhotos,
  newPhotoId,
  storePhotos,
} from "@/lib/captureStore";
import { collectFromDataTransfer } from "@/lib/collectUploadFiles";
import { formatBytes } from "@/lib/dashboardStats";
import {
  buildSelection,
  candidatesFromFileList,
  emptyReport,
  filesForUpload,
  removeFromSelection,
  selectionNotes,
  traverseDirectoryHandle,
  type Candidate,
  type DirectoryHandleLike,
  type SelectionReport,
  type TraversalResult,
} from "@/lib/datasetSelection";
import {
  duplicateNotes,
  findNearDuplicates,
  photoFingerprint,
  type Fingerprinted,
} from "@/lib/duplicates";
import { rejectionNotes, screenImageFiles } from "@/lib/imageFormats";
import { openFilePicker } from "@/lib/openFilePicker";
import { photoProgress } from "@/lib/photoRules";
import { useAppStore } from "@/store/useAppStore";
import { cn } from "@/lib/utils";

/** Desktop picker filter; the phone camera and gallery use image/* so Android shows them. */
const IMAGE_ACCEPT = ".jpg,.jpeg,.png,image/jpeg,image/png";
/** Duplicate check: fingerprints are computed one photo at a time, up to this many photos. */
const DUPLICATE_CHECK_LIMIT = 400;

type DirectoryPicker = (options?: { mode?: "read" }) => Promise<DirectoryHandleLike>;
type Source = "selection" | "folder" | "drop" | "camera" | "gallery" | "restored";

/** Camera and gallery picks are kept in IndexedDB until uploaded (they survive a page reload). */
const PERSISTED_SOURCES = new Set<Source>(["camera", "gallery"]);

interface Props {
  /** Why uploads cannot start right now (backend offline), or null. */
  blockedReason: string | null;
  uploading: boolean;
  hasJob: boolean;
  /** Photos already on the current job (counted towards the minimum). */
  existingCount?: number;
  /** Upload the reviewed files; resolves true when the upload succeeded. */
  onUpload: (files: File[]) => Promise<boolean>;
  children?: ReactNode;
}

/** True on phones and tablets (touch as the main pointer); decided after hydration. */
function useTouchDevice(): boolean {
  const [touch, setTouch] = useState(false);
  useEffect(() => {
    const query = window.matchMedia?.("(pointer: coarse)");
    const update = () => setTouch(Boolean(query?.matches));
    update();
    query?.addEventListener?.("change", update);
    return () => query?.removeEventListener?.("change", update);
  }, []);
  return touch;
}

export function DatasetDropzone({
  blockedReason,
  uploading,
  hasJob,
  existingCount = 0,
  onUpload,
  children,
}: Props) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const galleryInputRef = useRef<HTMLInputElement>(null);
  const [report, setReportState] = useState<SelectionReport>(emptyReport);
  const reportRef = useRef<SelectionReport>(report);
  const setReport = useCallback((next: SelectionReport) => {
    reportRef.current = next;
    setReportState(next);
  }, []);
  const [drag, setDrag] = useState(false);
  const [reading, setReading] = useState<string | null>(null);
  const [rejected, setRejected] = useState<{ name: string; reason: string }[]>([]);
  const [duplicates, setDuplicates] = useState<string[]>([]);
  /** uploadName → IndexedDB id, for photos kept across reloads. */
  const storedIds = useRef(new Map<string, string>());
  const fingerprints = useRef(new WeakMap<File, string | null>());
  const touch = useTouchDevice();
  const minPhotos = useAppStore((s) => s.photoRules.minPhotos);
  const maxPhotosPerJob = useAppStore((s) => s.photoRules.maxPhotosPerJob);

  const add = useCallback(
    async (result: TraversalResult, source: Source) => {
      // Check the first bytes as well as the name: phones can save HEIC under a .jpg name.
      const screened = await screenImageFiles(result.candidates);
      if (screened.rejected.length) {
        setRejected((current) => [
          ...current,
          ...screened.rejected.map(({ item, reason }) => ({
            name: item.relativePath || item.file.name,
            reason,
          })),
        ]);
      }
      const current = reportRef.current;
      const limit =
        maxPhotosPerJob === null ? Infinity : Math.max(0, maxPhotosPerJob - existingCount);
      const next = buildSelection(current, { ...result, candidates: screened.accepted }, limit);
      setReport(next);
      const added = next.images.slice(current.images.length);
      if (added.length === 0 && screened.rejected.length === 0) {
        toast.warning(
          result.candidates.length === 0
            ? `No files found in the ${source}${result.emptyFolders.length ? " (the folder is empty)" : ""}.`
            : `No new photos in the ${source} (JPEG or PNG, not already selected).`,
        );
      }
      if (PERSISTED_SOURCES.has(source) && added.length) {
        const records = added.map((image) => ({
          id: newPhotoId(),
          file: image.file,
          name: image.uploadName,
        }));
        records.forEach((r) => storedIds.current.set(r.name, r.id));
        if (!(await storePhotos(records))) {
          records.forEach((r) => storedIds.current.delete(r.name));
          toast.warning("Photos are kept only while this page stays open", {
            id: "nc-capture-storage",
            description: "The browser did not allow saving them (private mode or storage full).",
          });
        }
      }
      return added.length;
    },
    [setReport, maxPhotosPerJob, existingCount],
  );

  // Restore a capture session the browser discarded (e.g. while the camera app was open).
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const stored = await loadStoredPhotos();
      if (cancelled || stored.length === 0) return;
      const candidates: Candidate[] = stored.map(({ file }) => ({ file, relativePath: file.name }));
      const before = reportRef.current.images.length;
      const next = buildSelection(
        reportRef.current,
        { candidates, inaccessible: [], emptyFolders: [], truncated: false },
        Infinity,
      );
      const idOf = new Map(stored.map(({ id, file }) => [file, id]));
      for (const image of next.images.slice(before)) {
        const id = idOf.get(image.file);
        if (id) storedIds.current.set(image.uploadName, id);
      }
      setReport(next);
      toast.info(`Restored ${stored.length} photo(s) from your capture session`, {
        id: "nc-capture-restored",
      });
    })();
    return () => {
      cancelled = true;
    };
  }, [setReport]);

  // Warn about photos that look the same (background, one photo at a time, cancelled on change).
  useEffect(() => {
    const images = report.images;
    if (images.length < 2 || images.length > DUPLICATE_CHECK_LIMIT) {
      setDuplicates([]);
      return;
    }
    let cancelled = false;
    void (async () => {
      const items: Fingerprinted[] = [];
      for (const image of images) {
        if (cancelled) return;
        let hash = fingerprints.current.get(image.file);
        if (hash === undefined) {
          hash = await photoFingerprint(image.file);
          fingerprints.current.set(image.file, hash);
        }
        if (hash)
          items.push({
            key: image.uploadName,
            name: image.uploadName,
            hash,
            size: image.file.size,
          });
      }
      if (!cancelled) setDuplicates(duplicateNotes(findNearDuplicates(items)));
    })();
    return () => {
      cancelled = true;
    };
  }, [report.images]);

  const readWith = useCallback(
    async (label: string, read: () => Promise<TraversalResult>, source: Source) => {
      setReading(label);
      try {
        await add(await read(), source);
      } catch {
        toast.error(`Could not read the ${source}.`);
      } finally {
        setReading(null);
      }
    },
    [add],
  );

  const browseFolder = async () => {
    const picker = (window as unknown as { showDirectoryPicker?: DirectoryPicker })
      .showDirectoryPicker;
    if (picker) {
      let handle: DirectoryHandleLike;
      try {
        handle = await picker({ mode: "read" });
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") return; // cancelled
        // Blocked (e.g. a sandboxed frame or a system folder): fall back to the folder input.
        if (!openFilePicker(folderInputRef.current))
          toast.error("Could not open the folder chooser");
        return;
      }
      await readWith("Reading folder…", () => traverseDirectoryHandle(handle), "folder");
      return;
    }
    if (!openFilePicker(folderInputRef.current)) toast.error("Could not open the folder chooser");
  };

  const fromInput = async (files: FileList | null, source: Source) => {
    if (!files || files.length === 0) return;
    const result: TraversalResult = {
      candidates: candidatesFromFileList(files),
      inaccessible: [],
      emptyFolders: [],
      truncated: false,
    };
    setReading("Checking photos…");
    try {
      const added = await add(result, source);
      if (source === "camera" && added > 0) {
        toast.success(`Photo ${reportRef.current.images.length + existingCount} added`, {
          id: "nc-camera-added",
          description: "Take another from a different direction, or review the photos below.",
        });
      }
    } finally {
      setReading(null);
    }
  };

  const openCamera = () => {
    if (!openFilePicker(cameraInputRef.current)) toast.error("Could not open the camera");
  };

  const remove = (uploadName: string) => {
    setReport(removeFromSelection(reportRef.current, uploadName));
    const id = storedIds.current.get(uploadName);
    if (id) {
      storedIds.current.delete(uploadName);
      void deleteStoredPhoto(id);
    }
  };

  const retake = (uploadName: string) => {
    remove(uploadName);
    openCamera(); // still inside the click, so the browser allows opening the camera
  };

  const clear = () => {
    setReport(emptyReport());
    setRejected([]);
    storedIds.current.clear();
    void clearStoredPhotos();
  };

  const upload = async () => {
    const ok = await onUpload(filesForUpload(report));
    if (ok) clear();
  };

  const limit = maxPhotosPerJob === null ? Infinity : maxPhotosPerJob - existingCount;
  const notes = [...selectionNotes(report, limit), ...rejectionNotes(rejected), ...duplicates];
  const busy = uploading || reading !== null;
  const renamed = report.images.filter((image) => image.uploadName !== image.file.name).length;
  const total = existingCount + report.images.length;
  const progress = photoProgress(total, minPhotos);

  return (
    <div className="space-y-3">
      <input
        ref={fileInputRef}
        type="file"
        accept={IMAGE_ACCEPT}
        multiple
        className="hidden"
        aria-hidden
        tabIndex={-1}
        onChange={(e) => {
          void fromInput(e.target.files, "selection");
          e.target.value = "";
        }}
      />
      {/* No `accept` here: with webkitdirectory it breaks folder navigation in some system
          pickers (Linux portals). Unsupported files are filtered after selection instead. */}
      <input
        ref={folderInputRef}
        type="file"
        multiple
        className="hidden"
        aria-hidden
        tabIndex={-1}
        {...({ webkitdirectory: "" } as React.InputHTMLAttributes<HTMLInputElement>)}
        onChange={(e) => {
          void fromInput(e.target.files, "folder");
          e.target.value = "";
        }}
      />
      {/* One photo per capture: `multiple` with `capture` is unreliable on Android browsers, so
          each tap of "Take photo" opens the camera again and the photos accumulate. */}
      <input
        ref={cameraInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        className="hidden"
        aria-hidden
        tabIndex={-1}
        onChange={(e) => {
          void fromInput(e.target.files, "camera");
          e.target.value = "";
        }}
      />
      <input
        ref={galleryInputRef}
        type="file"
        accept="image/*"
        multiple
        className="hidden"
        aria-hidden
        tabIndex={-1}
        onChange={(e) => {
          void fromInput(e.target.files, "gallery");
          e.target.value = "";
        }}
      />

      {touch && (
        <div className="grid grid-cols-1 gap-2 min-[480px]:grid-cols-2" aria-label="Add photos">
          <button
            type="button"
            disabled={busy}
            onClick={openCamera}
            className="nc-cta flex min-h-16 items-center justify-center gap-2.5 rounded-sm border border-warm/80 px-4 text-md font-medium whitespace-nowrap text-warm-foreground disabled:opacity-60"
          >
            <Camera className="h-5 w-5" strokeWidth={1.7} aria-hidden />
            {report.images.length + existingCount > 0 ? "Take another photo" : "Take photos"}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              if (!openFilePicker(galleryInputRef.current))
                toast.error("Could not open the gallery");
            }}
            className="flex min-h-16 items-center justify-center gap-2.5 rounded-sm border border-border-strong bg-surface-2 px-4 text-md font-medium whitespace-nowrap text-ivory disabled:opacity-60"
          >
            <Images className="h-5 w-5" strokeWidth={1.7} aria-hidden />
            Choose from gallery
          </button>
        </div>
      )}

      <div
        onDragOver={(e) => {
          e.preventDefault();
          e.dataTransfer.dropEffect = "copy";
          setDrag(true);
        }}
        onDragLeave={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDrag(false);
        }}
        onDrop={(e) => {
          e.preventDefault();
          setDrag(false);
          if (busy) return;
          const pending = collectFromDataTransfer(e.dataTransfer); // must start synchronously
          void readWith("Reading dropped files…", () => pending, "drop");
        }}
        className={cn(
          "group relative flex flex-col items-center justify-center rounded-md border-[1.5px] border-dashed p-6 text-center transition-[border-color,background-color,box-shadow] duration-200 sm:p-9",
          drag
            ? "border-violet bg-violet/10 shadow-[inset_0_0_0_4px_color-mix(in_oklch,var(--violet)_14%,transparent)]"
            : "nc-dropzone border-bronze/45 hover:border-bronze/80 hover:shadow-[inset_0_0_0_4px_color-mix(in_oklch,var(--bronze)_8%,transparent)]",
        )}
      >
        <div
          className={cn(
            "nc-cta grid h-14 w-14 place-items-center rounded-md shadow-[0_8px_20px_-10px_var(--bronze)] transition-transform duration-200 motion-reduce:transition-none",
            drag ? "-translate-y-0.5 scale-105" : "group-hover:-translate-y-0.5",
          )}
        >
          <Upload className="h-6 w-6 text-warm-foreground" strokeWidth={1.8} />
        </div>
        <div className="mt-4 text-lg font-semibold text-ivory">
          {touch ? "Or pick photo files" : "Drop images or folders to begin"}
        </div>
        <div className="mt-1.5 max-w-md text-sm text-muted-foreground">
          JPEG or PNG, up to 50 MB each · at least {minPhotos} photos per job, as many more as you
          like
          {maxPhotosPerJob !== null ? ` (this server allows up to ${maxPhotosPerJob})` : ""}
          {touch ? "" : " · sub-folders are included"}
        </div>
        <div className="mt-4 flex flex-wrap justify-center gap-2">
          <ButtonPro
            variant={touch ? "outline" : "bronze"}
            size="sm"
            disabled={busy}
            onClick={() => {
              if (!openFilePicker(fileInputRef.current))
                toast.error("Could not open the file chooser");
            }}
          >
            <FileImage className="h-3 w-3" /> Browse files
          </ButtonPro>
          {!touch && (
            <ButtonPro
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => void browseFolder()}
            >
              <FolderOpen className="h-3 w-3" /> Browse folder
            </ButtonPro>
          )}
          {children}
        </div>
        {reading && (
          <div className="mt-2 text-xs text-muted-foreground" role="status">
            {reading}
          </div>
        )}
      </div>

      <CaptureGuide count={total} minimum={minPhotos} defaultOpen={touch || total < minPhotos} />

      {(report.images.length > 0 || notes.length > 0) && (
        <section
          aria-label="Selected images"
          className="rounded-sm border border-border bg-surface-2/60 p-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="mono min-w-0 text-sm text-ivory">
              {report.images.length} photo(s) selected · {formatBytes(report.totalBytes)}
              {existingCount > 0 && (
                <span className="text-muted-foreground"> · {existingCount} already on the job</span>
              )}
              {renamed > 0 && (
                <span className="text-muted-foreground">
                  {" "}
                  · {renamed} renamed to keep names unique
                </span>
              )}
              <span className={cn("block", progress.ready ? "text-success" : "text-warning")}>
                {progress.label}
              </span>
            </div>
            <div className="flex flex-wrap gap-2">
              <ButtonPro size="sm" variant="ghost" disabled={busy} onClick={clear}>
                <X className="h-3 w-3" /> Clear
              </ButtonPro>
              <ButtonPro
                size="sm"
                variant="warm"
                loading={uploading}
                reason={blockedReason}
                disabled={busy || report.images.length === 0}
                onClick={() => void upload()}
              >
                <Upload className="h-3 w-3" />
                {hasJob
                  ? `Upload ${report.images.length}`
                  : `Create job and upload ${report.images.length}`}
              </ButtonPro>
            </div>
          </div>
          {blockedReason && report.images.length > 0 && (
            <p className="mt-2 text-xs text-warning">{blockedReason} Your selection is kept.</p>
          )}
          {report.images.length > 0 && (
            <div className="mt-3">
              <PhotoTray
                images={report.images}
                busy={busy}
                canRetake={touch}
                onRemove={remove}
                onRetake={retake}
              />
            </div>
          )}
          {notes.length > 0 && (
            <ul className="mt-2 space-y-0.5 text-xs text-warning" aria-label="Selection notes">
              {notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}

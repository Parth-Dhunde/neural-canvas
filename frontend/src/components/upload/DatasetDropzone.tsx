import { useCallback, useRef, useState, type ReactNode } from "react";
import { FileImage, FolderOpen, Upload, X } from "lucide-react";
import { toast } from "sonner";
import { ButtonPro } from "@/components/ui-pro/Panel";
import { CLOUD_MODE } from "@/lib/cloudMode";
import { collectFromDataTransfer } from "@/lib/collectUploadFiles";
import { formatBytes } from "@/lib/dashboardStats";
import {
  buildSelection,
  candidatesFromFileList,
  emptyReport,
  filesForUpload,
  selectionNotes,
  traverseDirectoryHandle,
  type DirectoryHandleLike,
  type SelectionReport,
  type TraversalResult,
} from "@/lib/datasetSelection";
import { openFilePicker } from "@/lib/openFilePicker";
import { MAX_UPLOAD_FILES } from "@/lib/uploadLimits";
import { cn } from "@/lib/utils";

/** Cloud jobs accept at most 100 images; a local upload session at most MAX_UPLOAD_FILES. */
const MAX_FILES = CLOUD_MODE ? 100 : MAX_UPLOAD_FILES;
const LIST_LIMIT = 200;
const IMAGE_ACCEPT = ".jpg,.jpeg,.png,image/jpeg,image/png";

type DirectoryPicker = (options?: { mode?: "read" }) => Promise<DirectoryHandleLike>;

interface Props {
  /** Why uploads cannot start right now (backend offline), or null. */
  blockedReason: string | null;
  uploading: boolean;
  hasJob: boolean;
  /** Upload the reviewed files; resolves true when the upload succeeded. */
  onUpload: (files: File[]) => Promise<boolean>;
  children?: ReactNode;
}

export function DatasetDropzone({ blockedReason, uploading, hasJob, onUpload, children }: Props) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  const [report, setReportState] = useState<SelectionReport>(emptyReport);
  const reportRef = useRef<SelectionReport>(report);
  const setReport = useCallback((next: SelectionReport) => {
    reportRef.current = next;
    setReportState(next);
  }, []);
  const [drag, setDrag] = useState(false);
  const [reading, setReading] = useState<string | null>(null);

  const add = useCallback(
    (result: TraversalResult, source: string) => {
      const current = reportRef.current;
      const next = buildSelection(current, result, MAX_FILES);
      setReport(next);
      if (next.images.length === current.images.length) {
        toast.warning(
          result.candidates.length === 0
            ? `No files found in the ${source}${result.emptyFolders.length ? " (the folder is empty)" : ""}.`
            : `No new supported images in the ${source} (JPG, JPEG or PNG).`,
        );
      }
    },
    [setReport],
  );

  const readWith = useCallback(
    async (label: string, read: () => Promise<TraversalResult>, source: string) => {
      setReading(label);
      try {
        add(await read(), source);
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

  const fromInput = (files: FileList | null, source: string) => {
    if (!files || files.length === 0) return;
    add(
      {
        candidates: candidatesFromFileList(files),
        inaccessible: [],
        emptyFolders: [],
        truncated: false,
      },
      source,
    );
  };

  const upload = async () => {
    const ok = await onUpload(filesForUpload(report));
    if (ok) setReport(emptyReport());
  };

  const notes = selectionNotes(report, MAX_FILES);
  const busy = uploading || reading !== null;
  const renamed = report.images.filter((image) => image.uploadName !== image.file.name).length;

  return (
    <div>
      <input
        ref={fileInputRef}
        type="file"
        accept={IMAGE_ACCEPT}
        multiple
        className="hidden"
        aria-hidden
        tabIndex={-1}
        onChange={(e) => {
          fromInput(e.target.files, "selection");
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
          fromInput(e.target.files, "folder");
          e.target.value = "";
        }}
      />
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
          "relative flex flex-col items-center justify-center rounded-sm border border-dashed p-8 transition-colors",
          drag
            ? "border-selected bg-selected/6"
            : "border-border-strong bg-surface-2/60 hover:bg-surface-2",
        )}
      >
        <div className="grid h-12 w-12 place-items-center rounded-sm border border-border-strong bg-surface-3">
          <Upload className="h-5 w-5 text-bronze" strokeWidth={1.6} />
        </div>
        <div className="mt-3 mono text-[13px] text-ivory">Drop images or folders to begin</div>
        <div className="mt-1 text-[11px] text-muted-foreground">
          JPG · JPEG · PNG, up to 50 MB each · sub-folders are included · up to {MAX_FILES} images
          per upload
        </div>
        <div className="mt-4 flex flex-wrap justify-center gap-2">
          <ButtonPro
            variant="bronze"
            size="sm"
            disabled={busy}
            onClick={() => {
              if (!openFilePicker(fileInputRef.current))
                toast.error("Could not open the file chooser");
            }}
          >
            <FileImage className="h-3 w-3" /> Browse files
          </ButtonPro>
          <ButtonPro
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => void browseFolder()}
          >
            <FolderOpen className="h-3 w-3" /> Browse folder
          </ButtonPro>
          {children}
        </div>
        {reading && <div className="mt-2 text-[11px] text-muted-foreground">{reading}</div>}
      </div>

      {(report.images.length > 0 || notes.length > 0) && (
        <section
          aria-label="Selected images"
          className="mt-3 rounded-sm border border-border bg-surface-2/60 p-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="mono text-[12px] text-ivory">
              {report.images.length} image(s) selected · {formatBytes(report.totalBytes)}
              {renamed > 0 && (
                <span className="text-muted-foreground">
                  {" "}
                  · {renamed} renamed to keep names unique
                </span>
              )}
            </div>
            <div className="flex gap-2">
              <ButtonPro
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={() => setReport(emptyReport())}
              >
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
          {report.images.length > 0 && (
            <ul
              className="mono mt-2 max-h-48 overflow-y-auto text-[11px] text-muted-foreground"
              aria-label="Files to upload"
            >
              {report.images.slice(0, LIST_LIMIT).map((image) => (
                <li key={`${image.relativePath}-${image.file.size}`} className="truncate">
                  {image.relativePath}
                  {image.uploadName !== image.file.name && (
                    <span className="text-subtle"> → {image.uploadName}</span>
                  )}
                </li>
              ))}
              {report.images.length > LIST_LIMIT && (
                <li>… and {report.images.length - LIST_LIMIT} more</li>
              )}
            </ul>
          )}
          {notes.length > 0 && (
            <ul className="mt-2 space-y-0.5 text-[11px] text-warning" aria-label="Selection notes">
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

import { Camera, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { SelectedImage } from "@/lib/datasetSelection";

/** Thumbnails decoded at once; the rest are listed by name (keeps memory flat for big sets). */
export const THUMBNAIL_LIMIT = 48;

/**
 * Object URLs for the files on screen, created on demand and revoked when a file leaves the
 * selection or the tray unmounts. The browser decodes each thumbnail lazily.
 */
function useObjectUrls(files: File[]): Map<File, string> {
  const cache = useRef(new Map<File, string>());
  const [, setVersion] = useState(0);
  useEffect(() => {
    const wanted = new Set(files);
    let changed = false;
    for (const [file, url] of cache.current) {
      if (!wanted.has(file)) {
        URL.revokeObjectURL(url);
        cache.current.delete(file);
        changed = true;
      }
    }
    for (const file of files) {
      if (!cache.current.has(file)) {
        cache.current.set(file, URL.createObjectURL(file));
        changed = true;
      }
    }
    if (changed) setVersion((v) => v + 1);
  }, [files]);
  useEffect(() => {
    const urls = cache.current;
    return () => {
      for (const url of urls.values()) URL.revokeObjectURL(url);
      urls.clear();
    };
  }, []);
  return cache.current;
}

export function PhotoTray({
  images,
  busy,
  canRetake,
  onRemove,
  onRetake,
}: {
  images: SelectedImage[];
  busy: boolean;
  /** Whether a camera is offered (touch devices); retake removes the photo and opens it. */
  canRetake: boolean;
  onRemove: (uploadName: string) => void;
  onRetake: (uploadName: string) => void;
}) {
  const shown = images.slice(0, THUMBNAIL_LIMIT);
  const shownFiles = shown.map((image) => image.file);
  const urls = useObjectUrls(shownFiles);
  const rest = images.length - shown.length;

  return (
    <div>
      <ul
        aria-label="Selected photos"
        className="grid grid-cols-3 gap-2 min-[420px]:grid-cols-4 sm:grid-cols-6 lg:grid-cols-8"
      >
        {shown.map((image, index) => (
          <li
            key={image.uploadName}
            className="group relative aspect-square overflow-hidden rounded-sm border border-border bg-surface-3"
          >
            {urls.get(image.file) && (
              <img
                src={urls.get(image.file)}
                alt={`Photo ${index + 1}: ${image.uploadName}`}
                className="h-full w-full object-cover"
                loading="lazy"
                decoding="async"
                draggable={false}
              />
            )}
            <span className="mono absolute left-1 top-1 rounded-sm bg-background/75 px-1 text-[9px] text-bronze">
              {String(index + 1).padStart(2, "0")}
            </span>
            <div className="absolute inset-x-0 bottom-0 flex items-center justify-end gap-1 bg-gradient-to-t from-background/90 to-transparent p-1">
              {canRetake && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onRetake(image.uploadName)}
                  aria-label={`Retake photo ${index + 1}`}
                  className="grid h-8 w-8 place-items-center rounded-sm bg-background/80 text-ivory hover:text-bronze disabled:opacity-50"
                >
                  <Camera className="h-3.5 w-3.5" aria-hidden />
                </button>
              )}
              <button
                type="button"
                disabled={busy}
                onClick={() => onRemove(image.uploadName)}
                aria-label={`Remove photo ${index + 1} (${image.uploadName})`}
                className="grid h-8 w-8 place-items-center rounded-sm bg-background/80 text-ivory hover:text-destructive disabled:opacity-50"
              >
                <X className="h-3.5 w-3.5" aria-hidden />
              </button>
            </div>
          </li>
        ))}
      </ul>
      {rest > 0 && (
        <details className="mt-2">
          <summary className="mono cursor-pointer text-[11px] text-muted-foreground">
            … and {rest} more photo(s)
          </summary>
          <ul className="mono mt-1 max-h-48 overflow-y-auto text-[11px] text-muted-foreground">
            {images.slice(THUMBNAIL_LIMIT).map((image) => (
              <li key={image.uploadName} className="flex items-center justify-between gap-2">
                <span className="truncate">{image.relativePath}</span>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onRemove(image.uploadName)}
                  className="shrink-0 px-2 py-1 text-subtle hover:text-destructive"
                  aria-label={`Remove ${image.uploadName}`}
                >
                  <X className="h-3 w-3" aria-hidden />
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

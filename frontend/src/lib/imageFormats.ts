// Which photo formats the pipeline accepts, and clear reasons for the ones it does not.
// Runtime-import free so it is unit-tested with node --test.
//
// COLMAP and the cloud transfer route accept JPEG and PNG. Phones also produce HEIC/HEIF
// (Samsung "high efficiency" mode, iPhones), WebP and RAW; those are refused with advice rather
// than silently skipped. The first bytes are checked too, because a file can carry a ".jpg"
// name while holding HEIC data.

export type ImageKind =
  "jpeg" | "png" | "heic" | "webp" | "gif" | "avif" | "bmp" | "tiff" | "unknown";

const EXTENSION_KIND: Record<string, ImageKind> = {
  jpg: "jpeg",
  jpeg: "jpeg",
  jfif: "jpeg",
  png: "png",
  heic: "heic",
  heif: "heic",
  hif: "heic",
  webp: "webp",
  gif: "gif",
  avif: "avif",
  bmp: "bmp",
  tif: "tiff",
  tiff: "tiff",
  dng: "tiff",
};

const MIME_KIND: Record<string, ImageKind> = {
  "image/jpeg": "jpeg",
  "image/jpg": "jpeg",
  "image/pjpeg": "jpeg",
  "image/png": "png",
  "image/heic": "heic",
  "image/heif": "heic",
  "image/heic-sequence": "heic",
  "image/heif-sequence": "heic",
  "image/webp": "webp",
  "image/gif": "gif",
  "image/avif": "avif",
  "image/bmp": "bmp",
  "image/tiff": "tiff",
  "image/x-adobe-dng": "tiff",
};

export function kindFromName(name: string): ImageKind {
  const dot = name.lastIndexOf(".");
  if (dot < 0) return "unknown";
  return EXTENSION_KIND[name.slice(dot + 1).toLowerCase()] ?? "unknown";
}

export function kindFromMime(type: string): ImageKind {
  return MIME_KIND[type.toLowerCase()] ?? "unknown";
}

/** Identify a file from its first bytes (12 are enough for every format here). */
export function sniffImageKind(head: Uint8Array): ImageKind {
  const b = head;
  if (b.length >= 3 && b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return "jpeg";
  if (
    b.length >= 8 &&
    b[0] === 0x89 &&
    b[1] === 0x50 &&
    b[2] === 0x4e &&
    b[3] === 0x47 &&
    b[4] === 0x0d &&
    b[5] === 0x0a &&
    b[6] === 0x1a &&
    b[7] === 0x0a
  )
    return "png";
  const ascii = (start: number, end: number) => String.fromCharCode(...b.slice(start, end));
  if (b.length >= 12 && ascii(4, 8) === "ftyp") {
    const brand = ascii(8, 12);
    if (brand.startsWith("avi")) return "avif";
    if (["heic", "heix", "hevc", "hevx", "heim", "heis", "mif1", "msf1"].includes(brand))
      return "heic";
  }
  if (b.length >= 12 && ascii(0, 4) === "RIFF" && ascii(8, 12) === "WEBP") return "webp";
  if (b.length >= 4 && ascii(0, 4) === "GIF8") return "gif";
  if (b.length >= 2 && ascii(0, 2) === "BM") return "bmp";
  if (b.length >= 4 && (ascii(0, 4) === "II*\u0000" || ascii(0, 4) === "MM\u0000*")) return "tiff";
  return "unknown";
}

export function isAcceptedKind(kind: ImageKind): boolean {
  return kind === "jpeg" || kind === "png";
}

/** One sentence explaining why a format cannot be used, with what to do instead. */
export function unsupportedReason(kind: ImageKind): string {
  switch (kind) {
    case "heic":
      return (
        "HEIC/HEIF photos are not supported. Set the camera to save JPEG (Android: Camera " +
        "settings → Picture format / High efficiency off; iPhone: Settings → Camera → Formats → " +
        "Most Compatible), or export the photos as JPEG."
      );
    case "webp":
    case "avif":
    case "gif":
    case "bmp":
      return `${kind.toUpperCase()} images are not supported; save or export them as JPEG or PNG.`;
    case "tiff":
      return "TIFF and RAW (DNG) images are not supported; export them as JPEG or PNG.";
    default:
      return "Not a JPEG or PNG photo.";
  }
}

/**
 * The format of a file from its name and type alone (used before the first bytes are read).
 * Android pickers sometimes give a file no extension but a correct type, or the reverse.
 */
export function declaredKind(file: { name: string; type: string }): ImageKind {
  const byName = kindFromName(file.name);
  const byType = kindFromMime(file.type || "");
  if (isAcceptedKind(byName) || isAcceptedKind(byType))
    return isAcceptedKind(byName) ? byName : byType;
  return byName !== "unknown" ? byName : byType;
}

export type ScreenResult = { ok: true } | { ok: false; reason: string };

/**
 * Accept a file only if its name/type and its first bytes agree that it is JPEG or PNG.
 * Reads 16 bytes, so screening thousands of photos stays cheap. A file whose bytes are not
 * recognised (unusual JPEG variants) is let through; the backend validates it on upload.
 */
export async function screenImageFile(
  file: Blob & { name: string; type: string },
): Promise<ScreenResult> {
  const declared = declaredKind(file);
  if (!isAcceptedKind(declared) && declared !== "unknown")
    return { ok: false, reason: unsupportedReason(declared) };
  if (file.size === 0) return { ok: false, reason: "The file is empty." };
  let head: Uint8Array;
  try {
    head = new Uint8Array(await file.slice(0, 16).arrayBuffer());
  } catch {
    return { ok: false, reason: "The file could not be read (it may have been moved or deleted)." };
  }
  const actual = sniffImageKind(head);
  if (actual === "unknown") {
    return declared === "unknown"
      ? { ok: false, reason: unsupportedReason("unknown") }
      : { ok: true };
  }
  return isAcceptedKind(actual) ? { ok: true } : { ok: false, reason: unsupportedReason(actual) };
}

/** Screen many files with bounded parallelism; rejected ones come back with their reason. */
export async function screenImageFiles<T extends { file: Blob & { name: string; type: string } }>(
  items: readonly T[],
  concurrency = 16,
): Promise<{ accepted: T[]; rejected: { item: T; reason: string }[] }> {
  const results: (ScreenResult | undefined)[] = new Array(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const index = next;
      next += 1;
      results[index] = await screenImageFile(items[index].file);
    }
  };
  await Promise.all(Array.from({ length: Math.min(concurrency, items.length) }, worker));
  const accepted: T[] = [];
  const rejected: { item: T; reason: string }[] = [];
  items.forEach((item, i) => {
    const result = results[i];
    if (result && !result.ok) rejected.push({ item, reason: result.reason });
    else accepted.push(item);
  });
  return { accepted, rejected };
}

/** Group rejections by reason for a compact note: "2 file(s): a.heic, b.heic — HEIC/HEIF …". */
export function rejectionNotes(
  rejected: readonly { name: string; reason: string }[],
  perReason = 3,
): string[] {
  const byReason = new Map<string, string[]>();
  for (const { name, reason } of rejected)
    byReason.set(reason, [...(byReason.get(reason) ?? []), name]);
  return [...byReason].map(([reason, names]) => {
    const shown =
      names.slice(0, perReason).join(", ") +
      (names.length > perReason ? ` and ${names.length - perReason} more` : "");
    return `Skipped ${names.length} file(s) (${shown}): ${reason}`;
  });
}

// Spot photos that are (almost) the same shot, so the user can retake them from another angle.
// The comparison helpers are pure and unit-tested; `photoFingerprint` runs only in the browser.
//
// A fingerprint is a 64-bit difference hash (dHash) of a 9×8 greyscale thumbnail: neighbouring
// pixels are compared left to right. Photos from the same spot differ in only a few bits;
// photos taken from different directions differ in many. This is a warning, never a rejection:
// similar-looking photos can still be useful.

export const DHASH_WIDTH = 9;
export const DHASH_HEIGHT = 8;
/** At most this many differing bits counts as "nearly identical". */
export const NEAR_DUPLICATE_BITS = 4;

/** dHash of a 9×8 greyscale image (row-major, 72 values) as 16 hex characters. */
export function dHashFromGrey(grey: ArrayLike<number>): string {
  if (grey.length !== DHASH_WIDTH * DHASH_HEIGHT) throw new Error("expected a 9×8 greyscale image");
  let bits = "";
  for (let y = 0; y < DHASH_HEIGHT; y += 1) {
    for (let x = 0; x < DHASH_WIDTH - 1; x += 1) {
      const left = grey[y * DHASH_WIDTH + x];
      const right = grey[y * DHASH_WIDTH + x + 1];
      bits += left > right ? "1" : "0";
    }
  }
  let hex = "";
  for (let i = 0; i < 64; i += 4) hex += parseInt(bits.slice(i, i + 4), 2).toString(16);
  return hex;
}

/** Number of differing bits between two 16-hex-character fingerprints. */
export function hammingDistance(a: string, b: string): number {
  let distance = 0;
  for (let i = 0; i < Math.min(a.length, b.length); i += 1) {
    let x = parseInt(a[i], 16) ^ parseInt(b[i], 16);
    while (x) {
      distance += x & 1;
      x >>= 1;
    }
  }
  return distance;
}

export interface Fingerprinted {
  key: string;
  name: string;
  hash: string;
  size: number;
}

export interface DuplicatePair {
  a: Fingerprinted;
  b: Fingerprinted;
  /** Same fingerprint and byte size: almost certainly the same file. */
  identical: boolean;
}

/** Pairs of photos that look nearly the same (each photo is reported at most once). */
export function findNearDuplicates(
  items: readonly Fingerprinted[],
  maxBits: number = NEAR_DUPLICATE_BITS,
): DuplicatePair[] {
  const pairs: DuplicatePair[] = [];
  const reported = new Set<string>();
  for (let i = 0; i < items.length; i += 1) {
    if (reported.has(items[i].key)) continue;
    for (let j = i + 1; j < items.length; j += 1) {
      if (reported.has(items[j].key)) continue;
      const distance = hammingDistance(items[i].hash, items[j].hash);
      if (distance <= maxBits) {
        pairs.push({
          a: items[i],
          b: items[j],
          identical: distance === 0 && items[i].size === items[j].size,
        });
        reported.add(items[j].key);
        break;
      }
    }
  }
  return pairs;
}

/** Short warning lines for the selection panel. */
export function duplicateNotes(pairs: readonly DuplicatePair[], limit = 3): string[] {
  if (pairs.length === 0) return [];
  const shown = pairs.slice(0, limit).map((p) => `${p.a.name} ↔ ${p.b.name}`);
  const more = pairs.length > limit ? ` and ${pairs.length - limit} more` : "";
  const identical = pairs.every((p) => p.identical);
  return [
    `${pairs.length} pair(s) of photos look ${identical ? "identical" : "nearly identical"}: ` +
      `${shown.join(", ")}${more}. Move around the object between shots; repeated views add little.`,
  ];
}

/**
 * Browser only: fingerprint one photo by decoding it straight to a 9×8 thumbnail. Returns null
 * when the browser cannot decode it (the upload still goes ahead; the backend validates).
 */
export async function photoFingerprint(file: Blob): Promise<string | null> {
  if (typeof createImageBitmap !== "function") return null;
  let bitmap: ImageBitmap | null = null;
  try {
    bitmap = await createImageBitmap(file, {
      resizeWidth: DHASH_WIDTH,
      resizeHeight: DHASH_HEIGHT,
      resizeQuality: "low",
    });
    const canvas =
      typeof OffscreenCanvas === "function"
        ? new OffscreenCanvas(DHASH_WIDTH, DHASH_HEIGHT)
        : Object.assign(document.createElement("canvas"), {
            width: DHASH_WIDTH,
            height: DHASH_HEIGHT,
          });
    const context = canvas.getContext("2d") as
      CanvasRenderingContext2D | OffscreenCanvasRenderingContext2D | null;
    if (!context) return null;
    context.drawImage(bitmap, 0, 0, DHASH_WIDTH, DHASH_HEIGHT);
    const { data } = context.getImageData(0, 0, DHASH_WIDTH, DHASH_HEIGHT);
    const grey = new Array<number>(DHASH_WIDTH * DHASH_HEIGHT);
    for (let i = 0; i < grey.length; i += 1) {
      grey[i] = 0.299 * data[i * 4] + 0.587 * data[i * 4 + 1] + 0.114 * data[i * 4 + 2];
    }
    return dHashFromGrey(grey);
  } catch {
    return null;
  } finally {
    bitmap?.close();
  }
}

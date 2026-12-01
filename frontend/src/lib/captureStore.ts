// Keep photos taken with the camera (or picked from the gallery) in IndexedDB until they are
// uploaded. On Android, opening the camera app can make the browser discard the page; without
// this the photos taken so far would be lost when the page reloads. Browser only.
//
// Only camera and gallery picks are kept (a phone capture session); large desktop folder
// selections are not copied into browser storage. Every call fails soft: if storage is
// unavailable or full, the selection simply lives in memory as before.

const DB_NAME = "neuralcanvas-capture";
const STORE = "photos";
const VERSION = 1;

export interface StoredPhoto {
  /** Insertion order key, so a reload rebuilds the selection in the same order. */
  id: string;
  name: string;
  type: string;
  lastModified: number;
  blob: Blob;
}

function openDb(): Promise<IDBDatabase | null> {
  if (typeof indexedDB === "undefined") return Promise.resolve(null);
  return new Promise((resolve) => {
    let request: IDBOpenDBRequest;
    try {
      request = indexedDB.open(DB_NAME, VERSION);
    } catch {
      resolve(null);
      return;
    }
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(STORE)) {
        request.result.createObjectStore(STORE, { keyPath: "id" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => resolve(null);
    request.onblocked = () => resolve(null);
  });
}

async function withStore<T>(
  mode: IDBTransactionMode,
  run: (store: IDBObjectStore) => IDBRequest<T> | void,
): Promise<T | null> {
  const db = await openDb();
  if (!db) return null;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE, mode);
      const request = run(tx.objectStore(STORE));
      tx.oncomplete = () => {
        db.close();
        resolve(request ? (request.result as T) : null);
      };
      tx.onerror = () => {
        db.close();
        resolve(null);
      };
      tx.onabort = () => {
        db.close();
        resolve(null);
      };
    } catch {
      db.close();
      resolve(null);
    }
  });
}

let counter = 0;
/** A sortable id: time, then a per-page counter. */
export function newPhotoId(): string {
  counter += 1;
  return `${Date.now().toString(36).padStart(9, "0")}-${counter.toString(36).padStart(4, "0")}`;
}

/** Store photos; returns false when they could not be stored (quota, private mode). */
export async function storePhotos(photos: { id: string; file: File }[]): Promise<boolean> {
  if (photos.length === 0) return true;
  const db = await openDb();
  if (!db) return false;
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE, "readwrite");
      const store = tx.objectStore(STORE);
      for (const { id, file } of photos) {
        const record: StoredPhoto = {
          id,
          name: file.name,
          type: file.type,
          lastModified: file.lastModified,
          blob: file,
        };
        store.put(record);
      }
      tx.oncomplete = () => {
        db.close();
        resolve(true);
      };
      tx.onerror = tx.onabort = () => {
        db.close();
        resolve(false);
      };
    } catch {
      db.close();
      resolve(false);
    }
  });
}

/** Photos kept from an earlier visit, oldest first, as Files again. */
export async function loadStoredPhotos(): Promise<{ id: string; file: File }[]> {
  const records = (await withStore<StoredPhoto[]>("readonly", (store) => store.getAll())) ?? [];
  return records
    .sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
    .map((r) => ({
      id: r.id,
      file: new File([r.blob], r.name, { type: r.type, lastModified: r.lastModified }),
    }));
}

export async function deleteStoredPhoto(id: string): Promise<void> {
  await withStore("readwrite", (store) => {
    store.delete(id);
  });
}

export async function clearStoredPhotos(): Promise<void> {
  await withStore("readwrite", (store) => {
    store.clear();
  });
}

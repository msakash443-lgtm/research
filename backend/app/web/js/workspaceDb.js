const DB_NAME = "research-workspace-captures";
const VERSION = 3;
export const OUTBOX_STORE = "outbox";
export const OUTBOX_ORDER_INDEX = "owner_created_at";
export const DRAFT_STORE = "drafts";
const META_STORE = "meta";
const IMPORTED_DRAFTS = "legacy-drafts-imported";

function openWorkspace() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, VERSION);
    request.onupgradeneeded = ({ oldVersion }) => {
      const db = request.result;
      const outbox = oldVersion === 0
        ? db.createObjectStore(OUTBOX_STORE, { keyPath: ["owner_id", "client_id"] })
        : request.transaction.objectStore(OUTBOX_STORE);
      if (oldVersion > 0) outbox.deleteIndex("owner_id");
      outbox.createIndex(OUTBOX_ORDER_INDEX, ["owner_id", "created_at"]);
      if (oldVersion < 2) {
        db.createObjectStore(DRAFT_STORE, { keyPath: "document_id" });
        db.createObjectStore(META_STORE);
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function transact(db, stores, mode, action) {
  return new Promise((resolve, reject) => {
    try {
      const tx = db.transaction(stores, mode);
      tx.onabort = () => reject(tx.error);
      const result = action(tx);
      tx.oncomplete = () => resolve(result?.result);
    } catch (error) {
      reject(error);
    }
  }).finally(() => db.close());
}

export async function workspaceTransaction(stores, mode, action) {
  return transact(await openWorkspace(), stores, mode, action);
}

function openLegacyDrafts() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("research-workspace");
    // Abort initial creation so a fresh browser doesn't get an empty legacy database.
    request.onupgradeneeded = () => request.transaction.abort();
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => {
      if (request.error.name === "AbortError") resolve(null);
      else reject(request.error);
    };
  });
}

export async function importLegacyDrafts() {
  const imported = (tx) => tx.objectStore(META_STORE).get(IMPORTED_DRAFTS);
  if (await workspaceTransaction(META_STORE, "readonly", imported)) return;
  const legacy = await openLegacyDrafts();
  let drafts = [];
  // Never inspect the legacy outbox: it has no account ownership information.
  if (legacy?.objectStoreNames.contains(DRAFT_STORE)) {
    drafts = await transact(legacy, DRAFT_STORE, "readonly", (tx) => tx.objectStore(DRAFT_STORE).getAll());
  } else legacy?.close();
  await workspaceTransaction([DRAFT_STORE, META_STORE], "readwrite", (tx) => {
    const marker = imported(tx);
    marker.onsuccess = () => {
      // A different tab may have imported these (and since cleared a draft) while we read them.
      if (marker.result) return;
      const store = tx.objectStore(DRAFT_STORE);
      for (const draft of drafts) store.put(draft);
      tx.objectStore(META_STORE).put(true, IMPORTED_DRAFTS);
    };
  });
}

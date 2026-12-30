const DB_NAME = "research-workspace-captures";
const VERSION = 4;
const LEGACY_DB_NAME = "research-workspace";
export const OUTBOX_STORE = "outbox";
export const OUTBOX_ORDER_INDEX = "owner_created_at";
// Drafts written before this store have no owner, nor do captures queued in the older database. They stay where they
// were and are never used by themselves, because nothing says whose text they hold. `readOwnerless` reaches them.
export const DRAFT_STORE = "account_drafts";

function openWorkspace() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, VERSION);
    request.onupgradeneeded = ({ oldVersion }) => {
      const db = request.result;
      const outbox = oldVersion === 0
        ? db.createObjectStore(OUTBOX_STORE, { keyPath: ["owner_id", "client_id"] })
        : request.transaction.objectStore(OUTBOX_STORE);
      if (oldVersion === 1 || oldVersion === 2) outbox.deleteIndex("owner_id");
      if (oldVersion < 3) outbox.createIndex(OUTBOX_ORDER_INDEX, ["owner_id", "created_at"]);
      db.createObjectStore(DRAFT_STORE, { keyPath: ["owner_id", "document_id"] });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

// Opens a database only if this browser already has it: a missing one is not created.
function openExisting(name) {
  return new Promise((resolve) => {
    const request = indexedDB.open(name);
    request.onupgradeneeded = () => request.transaction.abort();
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => resolve(null);
  });
}

// Runs a read on each `store` that holds records from before accounts were recorded, and returns the results.
export async function readOwnerless(store, action) {
  const results = [];
  for (const name of [DB_NAME, LEGACY_DB_NAME]) {
    if (name === DB_NAME && store === OUTBOX_STORE) continue; // every record in this one has an owner
    const db = await openExisting(name);
    if (!db) continue;
    try {
      if (!db.objectStoreNames.contains(store)) continue;
      results.push(await new Promise((resolve, reject) => {
        const request = action(db.transaction(store, "readonly").objectStore(store));
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      }));
    } finally {
      db.close();
    }
  }
  return results;
}

export async function workspaceTransaction(stores, mode, action) {
  const db = await openWorkspace();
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

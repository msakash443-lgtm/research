const DB_NAME = "research-workspace-captures";
const VERSION = 4;
export const OUTBOX_STORE = "outbox";
export const OUTBOX_ORDER_INDEX = "owner_created_at";
// Drafts written before this store have no owner. They stay where they were ("drafts" here, or in the older
// "research-workspace" database) and are never read, because nothing says whose text they hold.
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

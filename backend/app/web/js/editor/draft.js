import { DRAFT_STORE, importLegacyDrafts, workspaceTransaction } from "../workspaceDb.js";

// Sequence operations for a section in this tab so reopening it immediately after navigation
// cannot read before the departing editor's last checkpoint commits.
const pending = new Map();
let initialized;

function run(documentId, mode, action) {
  const prior = pending.get(documentId);
  const next = Promise.resolve(prior).catch(() => {}).then(async () => {
    initialized ??= importLegacyDrafts().catch((error) => {
      initialized = undefined;
      throw error;
    });
    await initialized;
    return workspaceTransaction(DRAFT_STORE, mode, (tx) => action(tx.objectStore(DRAFT_STORE)));
  }).finally(() => {
    if (pending.get(documentId) === next) pending.delete(documentId);
  });
  pending.set(documentId, next);
  return next;
}

// Returns true when the draft is on disk.
export async function saveDraft(draft) {
  try {
    await run(draft.document_id, "readwrite", (store) => store.put(draft));
    return true;
  } catch {
    return false;
  }
}

export async function loadDraft(documentId) {
  try {
    return (await run(documentId, "readonly", (store) => store.get(documentId))) || null;
  } catch {
    return null;
  }
}

export async function clearDraft(documentId, clientSaveId) {
  try {
    await run(documentId, "readwrite", (store) => {
      const row = store.get(documentId);
      row.onsuccess = () => {
        if (row.result?.client_save_id === clientSaveId) store.delete(documentId);
      };
    });
  } catch {
    // If local storage fails, compare this draft with the server version on the next open.
  }
}

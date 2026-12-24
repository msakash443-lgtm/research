import { DRAFT_STORE, workspaceTransaction } from "../workspaceDb.js";

// Sequence operations for one account's section in this tab so reopening it immediately after
// navigation cannot read before the departing editor's last checkpoint commits.
const pending = new Map();

function run(ownerId, documentId, mode, action) {
  const key = `${ownerId}/${documentId}`;
  const next = Promise.resolve(pending.get(key)).catch(() => {}).then(
    () => workspaceTransaction(DRAFT_STORE, mode, (tx) => action(tx.objectStore(DRAFT_STORE))),
  ).finally(() => {
    if (pending.get(key) === next) pending.delete(key);
  });
  pending.set(key, next);
  return next;
}

// Returns true when the draft is on disk. A draft is only ever offered back to the account in `owner_id`.
export async function saveDraft(draft) {
  if (!draft.owner_id) return false;
  try {
    await run(draft.owner_id, draft.document_id, "readwrite", (store) => store.put(draft));
    return true;
  } catch {
    return false;
  }
}

export async function loadDraft(ownerId, documentId) {
  try {
    return (await run(ownerId, documentId, "readonly", (store) => store.get([ownerId, documentId]))) || null;
  } catch {
    return null;
  }
}

export async function clearDraft(ownerId, documentId, clientSaveId) {
  try {
    await run(ownerId, documentId, "readwrite", (store) => {
      const key = [ownerId, documentId];
      const row = store.get(key);
      row.onsuccess = () => {
        if (row.result?.client_save_id === clientSaveId) store.delete(key);
      };
    });
  } catch {
    // If local storage fails, compare this draft with the server version on the next open.
  }
}

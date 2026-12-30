import { request } from "./api.js";
import { OUTBOX_ORDER_INDEX, OUTBOX_STORE, readOwnerless, workspaceTransaction } from "./workspaceDb.js";

function transaction(mode, action) {
  return workspaceTransaction(OUTBOX_STORE, mode, (tx) => action(tx.objectStore(OUTBOX_STORE)));
}

export function sendCapture(ownerId, path, payload, method = "POST") {
  return request(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Capture-Owner": ownerId },
    body: JSON.stringify(payload),
  });
}

function ownerRange(ownerId) {
  return IDBKeyRange.bound([ownerId, -Infinity], [ownerId, Infinity]);
}

async function enqueue(ownerId, path, method, clientId, payload) {
  if (!ownerId) return false;
  try {
    await transaction("readwrite", (store) => {
      // Read the tail and append in one transaction so tabs cannot allocate the same position.
      const tail = store.index(OUTBOX_ORDER_INDEX).openKeyCursor(ownerRange(ownerId), "prev");
      tail.onsuccess = () => {
        const previous = tail.result?.key[1] ?? -Infinity;
        store.put({
          owner_id: ownerId, client_id: clientId, path, method, payload,
          created_at: Math.max(Date.now(), previous + 1), write_id: crypto.randomUUID(),
        });
      };
    });
    return true;
  } catch {
    return false;
  }
}

export function enqueueCapture(ownerId, payload) {
  return enqueue(ownerId, "/api/notes", "POST", payload.client_id, payload);
}

// An edit made offline to a saved note: replayed as PATCH against the revision it was made from, so a
// server-side change in the meantime surfaces as the 409 that flushOutbox hands to the conflict resolver.
// The PATCH body is exactly the API's schema (no client_id); the outbox key is kept separately.
export function noteEditItem(note, body) {
  return { clientId: `edit-${note.id}-${note.revision}`, payload: { body, base_revision: note.revision } };
}

export function enqueueNoteEdit(ownerId, note, body) {
  const { clientId, payload } = noteEditItem(note, body);
  // Replace an edit to the same revision atomically, and only within the originating account.
  return enqueue(ownerId, `/api/notes/${note.id}`, "PATCH", clientId, payload);
}

// After a keep-mine/keep-both choice the retried edit is rebased onto the server's current revision.
export function rebaseEdit(payload, serverCopy) {
  return serverCopy?.revision ? { ...payload, base_revision: serverCopy.revision } : payload;
}

export async function listOutbox(ownerId) {
  if (!ownerId) return [];
  try {
    return await transaction("readonly", (store) => store.index(OUTBOX_ORDER_INDEX).getAll(ownerRange(ownerId)));
  } catch {
    return [];
  }
}

export async function pendingCount(ownerId) {
  if (!ownerId) return 0;
  try {
    return await transaction("readonly", (store) => store.index(OUTBOX_ORDER_INDEX).count(ownerRange(ownerId)));
  } catch {
    return 0;
  }
}

// How many captures were queued here before the queue recorded an account (X.326). They are never sent, because nothing
// says whose they are, and only their number is read.
export async function ownerlessCount() {
  try {
    return (await readOwnerless(OUTBOX_STORE, (store) => store.count())).reduce((sum, count) => sum + count, 0);
  } catch {
    return 0;
  }
}

async function acknowledge(item, replacement) {
  try {
    await transaction("readwrite", (store) => {
      const key = [item.owner_id, item.client_id];
      const current = store.get(key);
      current.onsuccess = () => {
        // Another edit may have replaced this revision while the request was in flight.
        if (current.result?.write_id !== item.write_id) return;
        if (replacement) store.put({ ...item, payload: replacement, write_id: crypto.randomUUID() });
        else store.delete(key);
      };
      return current;
    });
  } catch {
    // If storage fails, leave the original queued. A later flush can retry it.
  }
}

export function resolveConflict(mine, theirs, choice) {
  if (choice === "mine") return { action: "retry", payload: mine };
  if (choice === "theirs") return { action: "drop", payload: theirs };
  if (choice === "both") return { action: "retry", payload: { ...mine, body: `${mine.body || ""}\n\n[Server copy]\n${theirs.body || ""}`.trim() } };
  throw new Error("Unknown conflict choice");
}

export async function flushOutbox(ownerId, chooseConflict = () => "mine", send = sendCapture) {
  const items = await listOutbox(ownerId);
  const result = { sent: 0, blocked: 0, failed: 0 };
  const undecided = new Set(); // notes with a conflict the person left open: later edits to the same note wait behind it
  for (const item of items) {
    if (undecided.has(item.path)) continue;
    try {
      await send(item.owner_id, item.path, item.payload, item.method);
      await acknowledge(item);
      result.sent += 1;
    } catch (error) {
      if (!error?.status || error.status === 401 || error.detail?.code === "capture_account_mismatch") {
        result.failed += 1;
        break; // Offline or no longer signed into this account. Leave the queue intact.
      }
      if (error.status !== 409) {
        result.failed += 1;
        continue;
      }
      result.blocked += 1;
      const serverCopy = error.detail?.current;
      if (!serverCopy) continue;
      const choice = chooseConflict(item.payload, serverCopy);
      if (!choice) {
        if (item.method === "PATCH") undecided.add(item.path);
        continue;
      }
      const resolution = resolveConflict(item.payload, serverCopy, choice);
      if (resolution.action === "drop") await acknowledge(item);
      else await acknowledge(item, item.method === "PATCH" ? rebaseEdit(resolution.payload, serverCopy) : resolution.payload);
    }
  }
  return result;
}

export function registerOfflineSync(onSync) {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
    navigator.serviceWorker.addEventListener("message", (event) => {
      if (event.data?.type === "outbox-sync") onSync();
    });
  }
  window.addEventListener("online", onSync);
}

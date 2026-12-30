// Run with: node --test backend/app/web/js/test/draftRecovery.test.mjs
// Exercise real IndexedDB transaction semantics through fake-indexeddb, including upgrades.
import test from "node:test";
import assert from "node:assert/strict";
import "fake-indexeddb/auto";
import { IDBFactory } from "fake-indexeddb";
import { saveDraft, loadDraft, clearDraft, hasOwnerlessDraft, readOwnerlessDraft } from "../editor/draft.js";
import { enqueueCapture, flushOutbox } from "../offlineOutbox.js";

const content = (text) => ({ type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text }] }] });

function checkpoint(owner_id, document_id, client_save_id, text) {
  return { owner_id, document_id, client_save_id, base_number: 3, content_json: content(text), saved_at: "2026-10-19T12:00:00.000Z" };
}

function open(name, version, upgrade) {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(name, version);
    request.onupgradeneeded = () => upgrade(request.result);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function storedDrafts(name) {
  const db = await open(name, undefined, () => {});
  try {
    return await new Promise((resolve, reject) => {
      const request = db.transaction("drafts").objectStore("drafts").getAll();
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  } finally {
    db.close();
  }
}

test("an autosaved draft survives a reload: a fresh IndexedDB connection reads back the exact content", async () => {
  const draft = checkpoint("alice", "doc-1", "save-1", "mid-sentence when the tab closed");
  assert.equal(await saveDraft(draft), true);

  // A real crash/reload opens a brand new IndexedDB connection; nothing in this process's memory survives it.
  assert.deepEqual(await loadDraft("alice", "doc-1"), draft);
});

test("a draft for one section never leaks into the recovery of another", async () => {
  await saveDraft(checkpoint("alice", "doc-a", "s-a", "a"));
  await saveDraft(checkpoint("alice", "doc-b", "s-b", "b"));
  assert.equal((await loadDraft("alice", "doc-a")).client_save_id, "s-a");
  assert.equal((await loadDraft("alice", "doc-b")).client_save_id, "s-b");
});

test("co-authors sharing a browser cannot see, overwrite or clear each other's draft of the same section", async () => {
  const alices = checkpoint("alice", "doc-shared", "alice-save", "alice's private wording");
  await saveDraft(alices);
  assert.equal(await loadDraft("bob", "doc-shared"), null);

  const bobs = checkpoint("bob", "doc-shared", "bob-save", "bob's wording");
  await saveDraft(bobs);
  await clearDraft("bob", "doc-shared", "alice-save");
  assert.deepEqual(await loadDraft("alice", "doc-shared"), alices);
  assert.deepEqual(await loadDraft("bob", "doc-shared"), bobs);

  await clearDraft("bob", "doc-shared", "bob-save");
  assert.equal(await loadDraft("bob", "doc-shared"), null);
  assert.deepEqual(await loadDraft("alice", "doc-shared"), alices);
});

test("text without a known account is reported as not kept instead of being stored ownerless", async () => {
  assert.equal(await saveDraft(checkpoint("", "doc-anonymous", "s", "whose?")), false);
  assert.equal(await loadDraft("", "doc-anonymous"), null);
});

test("once the server confirms a save, the recovered draft is cleared and no longer offered back", async () => {
  await saveDraft(checkpoint("alice", "doc-2", "s-2", "saved"));
  assert.ok(await loadDraft("alice", "doc-2"));
  await clearDraft("alice", "doc-2", "s-2");
  assert.equal(await loadDraft("alice", "doc-2"), null);
});

test("loadDraft recovers nothing for a section that was never autosaved", async () => {
  assert.equal(await loadDraft("alice", "doc-never-saved"), null);
});

test("reopening waits for the departing checkpoint, and an older server acknowledgement cannot clear it", async () => {
  const older = checkpoint("alice", "doc-race", "older", "already in flight");
  const newer = checkpoint("alice", "doc-race", "newer", "typed just before navigating");
  await saveDraft(older);
  const leaving = saveDraft(newer);
  const reopening = loadDraft("alice", "doc-race");
  const acknowledgement = clearDraft("alice", "doc-race", "older");
  assert.deepEqual(await reopening, newer);
  await leaving;
  await acknowledgement;
  assert.deepEqual(await loadDraft("alice", "doc-race"), newer);
  await clearDraft("alice", "doc-race", "newer");
  assert.equal(await loadDraft("alice", "doc-race"), null);
});

for (const version of [1, 2, 3]) {
  test(`upgrading workspace v${version} keeps queued captures in order and never offers ownerless drafts`, async (t) => {
    const original = globalThis.indexedDB;
    globalThis.indexedDB = new IDBFactory();
    t.after(() => { globalThis.indexedDB = original; });
    t.mock.method(Date, "now", () => 100);
    const { owner_id: _, ...ownerless } = checkpoint("", "old-doc", "old-save", "written before drafts had an owner");
    (await open("research-workspace", 1, (db) => {
      db.createObjectStore("drafts", { keyPath: "document_id" }).put(ownerless);
    })).close();
    (await open("research-workspace-captures", version, (db) => {
      const outbox = db.createObjectStore("outbox", { keyPath: ["owner_id", "client_id"] });
      if (version === 3) outbox.createIndex("owner_created_at", ["owner_id", "created_at"]);
      else outbox.createIndex("owner_id", "owner_id");
      outbox.put({
        owner_id: "alice", client_id: "z-old", write_id: "old", created_at: 100,
        path: "/api/notes", method: "POST", payload: { body: "queued before upgrade" },
      });
      if (version > 1) {
        db.createObjectStore("drafts", { keyPath: "document_id" }).put(ownerless);
        db.createObjectStore("meta");
      }
    })).close();

    assert.equal(await enqueueCapture("alice", { client_id: "a-new", body: "queued after upgrade" }), true);
    const sent = [];
    await flushOutbox("alice", undefined, async (_owner, _path, payload) => sent.push(payload.body));
    assert.deepEqual(sent, ["queued before upgrade", "queued after upgrade"]);

    assert.equal(await loadDraft("alice", "old-doc"), null);
    const fresh = checkpoint("alice", "old-doc", "new-save", "written after the upgrade");
    assert.equal(await saveDraft(fresh), true);
    assert.deepEqual(await loadDraft("alice", "old-doc"), fresh);
    // The old text is still on the device for a deliberate recovery, which leaves it there (X.319).
    assert.equal(await hasOwnerlessDraft("old-doc"), true);
    assert.equal(await hasOwnerlessDraft("another-doc"), false);
    assert.deepEqual(await readOwnerlessDraft("old-doc"), ownerless);
    assert.deepEqual(await storedDrafts("research-workspace"), [ownerless]);
    if (version > 1) assert.deepEqual(await storedDrafts("research-workspace-captures"), [ownerless]);
  });
}

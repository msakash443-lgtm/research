// Run with: node --test backend/app/web/js/test/draftRecovery.test.mjs
// Exercise real IndexedDB transaction semantics through fake-indexeddb, including legacy upgrades.
import test from "node:test";
import assert from "node:assert/strict";
import "fake-indexeddb/auto";
import { IDBFactory } from "fake-indexeddb";
import { saveDraft, loadDraft, clearDraft } from "../editor/draft.js";
import { listOutbox, enqueueCapture, flushOutbox } from "../offlineOutbox.js";

const content = (text) => ({ type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text }] }] });

function checkpoint(document_id, client_save_id, text) {
  return { document_id, client_save_id, base_number: 3, content_json: content(text), saved_at: "2026-10-19T12:00:00.000Z" };
}

function open(name, version, upgrade) {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(name, version);
    request.onupgradeneeded = () => upgrade(request.result);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

test("an autosaved draft survives a reload: a fresh IndexedDB connection reads back the exact content", async () => {
  const draft = {
    document_id: "doc-1", base_number: 3, client_save_id: "save-1",
    content_json: { type: "doc", content: [{ type: "paragraph", content: [{ type: "text", text: "mid-sentence when the tab closed" }] }] },
    saved_at: "2026-10-19T12:00:00.000Z",
  };
  const kept = await saveDraft(draft);
  assert.equal(kept, true);

  // A real crash/reload opens a brand new IndexedDB connection; nothing in this process's memory survives it.
  const recovered = await loadDraft("doc-1");
  assert.deepEqual(recovered, draft);
});

test("a draft for one section never leaks into the recovery of another", async () => {
  await saveDraft({ document_id: "doc-a", base_number: 0, client_save_id: "s-a", content_json: { type: "doc", content: [] }, saved_at: "x" });
  await saveDraft({ document_id: "doc-b", base_number: 0, client_save_id: "s-b", content_json: { type: "doc", content: [] }, saved_at: "y" });
  const a = await loadDraft("doc-a");
  const b = await loadDraft("doc-b");
  assert.equal(a.client_save_id, "s-a");
  assert.equal(b.client_save_id, "s-b");
});

test("once the server confirms a save, the recovered draft is cleared and no longer offered back", async () => {
  await saveDraft({ document_id: "doc-2", base_number: 1, client_save_id: "s-2", content_json: { type: "doc", content: [] }, saved_at: "z" });
  assert.ok(await loadDraft("doc-2"));
  await clearDraft("doc-2", "s-2");
  const recovered = await loadDraft("doc-2");
  assert.equal(recovered, null);
});

test("loadDraft recovers nothing for a section that was never autosaved", async () => {
  const recovered = await loadDraft("doc-never-saved");
  assert.equal(recovered, null);
});

test("reopening waits for the departing checkpoint, and an older server acknowledgement cannot clear it", async () => {
  const older = checkpoint("doc-race", "older", "already in flight");
  const newer = checkpoint("doc-race", "newer", "typed just before navigating");
  await saveDraft(older);
  const leaving = saveDraft(newer);
  const reopening = loadDraft(newer.document_id);
  const acknowledgement = clearDraft(older.document_id, older.client_save_id);
  assert.deepEqual(await reopening, newer);
  await leaving;
  await acknowledgement;
  assert.deepEqual(await loadDraft(newer.document_id), newer);
  await clearDraft(newer.document_id, newer.client_save_id);
  assert.equal(await loadDraft(newer.document_id), null);
});

test("upgrading the workspace preserves drafts and replays a queued capture before a new one", async (t) => {
  const original = globalThis.indexedDB;
  globalThis.indexedDB = new IDBFactory();
  t.after(() => { globalThis.indexedDB = original; });
  t.mock.method(Date, "now", () => 100);
  const draft = checkpoint("existing-draft", "existing-save", "recover me");
  const db = await open("research-workspace-captures", 2, (database) => {
    const outbox = database.createObjectStore("outbox", { keyPath: ["owner_id", "client_id"] });
    outbox.createIndex("owner_id", "owner_id");
    outbox.put({
      owner_id: "owner", client_id: "z-old", write_id: "old", created_at: 100,
      path: "/api/notes", method: "POST", payload: { body: "queued before upgrade" },
    });
    database.createObjectStore("drafts", { keyPath: "document_id" }).put(draft);
    database.createObjectStore("meta");
  });
  db.close();

  assert.equal(await enqueueCapture("owner", { client_id: "a-new", body: "queued after upgrade" }), true);
  assert.deepEqual(await loadDraft(draft.document_id), draft);
  const sent = [];
  await flushOutbox("owner", undefined, async (_owner, _path, payload) => sent.push(payload.body));
  assert.deepEqual(sent, ["queued before upgrade", "queued after upgrade"]);
});

for (const version of [1, 2]) {
  for (const first of ["drafts", "outbox"]) {
    test(`legacy v${version} drafts and the owned queue survive when ${first} initialize first`, async (t) => {
      const original = globalThis.indexedDB;
      globalThis.indexedDB = new IDBFactory();
      t.after(() => { globalThis.indexedDB = original; });
      const legacy = checkpoint(`migration-${version}-${first}`, "old-draft-id", "previously unsaved draft");
      const oldDb = await open("research-workspace", version, (db) => {
        db.createObjectStore("drafts", { keyPath: "document_id" }).put(legacy);
        if (version === 2) {
          db.createObjectStore("outbox", { keyPath: "id" }).put({ id: 1, payload: { body: "quarantined" } });
        }
      });
      oldDb.close();
      const captureDb = await open("research-workspace-captures", 1, (db) => {
        const store = db.createObjectStore("outbox", { keyPath: ["owner_id", "client_id"] });
        store.createIndex("owner_id", "owner_id");
        store.put({
          owner_id: "owner", client_id: "owned", write_id: "old-capture-id", created_at: 1,
          path: "/api/notes", method: "POST", payload: { body: "owned capture" },
        });
      });
      captureDb.close();
      const drafts = await import(`../editor/draft.js?test=${version}-${first}`);
      const resumed = () => drafts.loadDraft(legacy.document_id);
      if (first === "outbox") await enqueueCapture("owner", { client_id: "new", body: "new capture" });
      assert.deepEqual(await resumed(), legacy);
      if (first === "drafts") await enqueueCapture("owner", { client_id: "new", body: "new capture" });
      assert.deepEqual((await listOutbox("owner")).map((row) => row.payload.body).sort(), ["new capture", "owned capture"]);
      const sent = [];
      await flushOutbox("owner", undefined, async (_owner, _path, payload) => { sent.push(payload.body); });
      assert.deepEqual(sent.sort(), ["new capture", "owned capture"]);
      assert.deepEqual(await listOutbox("owner"), []);

      await drafts.clearDraft(legacy.document_id, legacy.client_save_id);
      const reloaded = await import(`../editor/draft.js?reload=${version}-${first}`);
      assert.equal(await reloaded.loadDraft(legacy.document_id), null, "cleared legacy drafts must not be imported twice");
    });
  }
}

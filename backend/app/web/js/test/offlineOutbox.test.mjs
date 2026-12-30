import test from "node:test";
import assert from "node:assert/strict";
import "fake-indexeddb/auto";
import { IDBFactory } from "fake-indexeddb";
import { enqueueCapture, enqueueNoteEdit, flushOutbox, listOutbox, noteEditItem, ownerlessCount, pendingCount, rebaseEdit, resolveConflict } from "../offlineOutbox.js";
import { ownerlessNotice } from "../inboxLogic.js";

test("conflict resolver keeps the local capture when the researcher chooses mine", () => {
  const mine = { client_id: "c1", body: "local" };
  const theirs = { client_id: "c1", body: "server" };
  assert.deepEqual(resolveConflict(mine, theirs, "mine"), { action: "retry", payload: mine });
});

test("conflict resolver can discard the local copy", () => {
  const mine = { client_id: "c1", body: "local" };
  const theirs = { client_id: "c1", body: "server" };
  assert.deepEqual(resolveConflict(mine, theirs, "theirs"), { action: "drop", payload: theirs });
});

test("conflict resolver preserves both copies without losing either body", () => {
  const mine = { client_id: "c1", body: "local" };
  const theirs = { client_id: "c1", body: "server" };
  const resolved = resolveConflict(mine, theirs, "both");
  assert.equal(resolved.action, "retry");
  assert.match(resolved.payload.body, /local/);
  assert.match(resolved.payload.body, /server/);
});

test("an offline note edit is keyed to the revision it was made from", () => {
  const item = noteEditItem({ id: "n1", revision: 3 }, "new text");
  assert.deepEqual(item, { clientId: "edit-n1-3", payload: { body: "new text", base_revision: 3 } });
});

test("a kept edit is rebased onto the server's current revision so the retry can succeed", () => {
  const mine = { body: "mine", base_revision: 3 };
  assert.deepEqual(rebaseEdit(mine, { revision: 5 }), { ...mine, base_revision: 5 });
  assert.deepEqual(rebaseEdit(mine, undefined), mine);
});

function installFakeIndexedDb(t) {
  const original = globalThis.indexedDB;
  t.after(() => { globalThis.indexedDB = original; });
  globalThis.indexedDB = new IDBFactory();
}

test("an offline note edit is replayed as PATCH; a 409 rebases it onto the server revision for the next sync", async (t) => {
  installFakeIndexedDb(t);
  assert.equal(await enqueueNoteEdit("alice", { id: "n1", revision: 3 }, "offline words"), true);

  const calls = [];
  const conflict = Object.assign(new Error("changed"), { status: 409, detail: { code: "note_conflict", current: { revision: 5, body: "server words" } } });
  const first = await flushOutbox("alice", () => "mine", async (...args) => { calls.push(args); throw conflict; });
  assert.deepEqual(calls[0], ["alice", "/api/notes/n1", { body: "offline words", base_revision: 3 }, "PATCH"]);
  assert.equal(first.blocked, 1);
  assert.deepEqual((await listOutbox("alice"))[0].payload, { body: "offline words", base_revision: 5 });

  const second = await flushOutbox("alice", undefined, async (...args) => { calls.push(args); });
  assert.equal(second.sent, 1);
  assert.deepEqual(calls[1][2], { body: "offline words", base_revision: 5 });
  assert.equal(await pendingCount("alice"), 0);
});

test("choosing the saved version drops the queued edit", async (t) => {
  installFakeIndexedDb(t);
  await enqueueNoteEdit("alice", { id: "n2", revision: 1 }, "mine");
  const conflict = Object.assign(new Error("changed"), { status: 409, detail: { current: { revision: 2, body: "theirs" } } });
  await flushOutbox("alice", () => "theirs", async () => { throw conflict; });
  assert.equal(await pendingCount("alice"), 0);
});

test("leaving one conflict undecided holds back only later edits to the same note", async (t) => {
  installFakeIndexedDb(t);
  await enqueueNoteEdit("alice", { id: "n1", revision: 1 }, "disputed");
  await enqueueNoteEdit("alice", { id: "n1", revision: 2 }, "a later edit to the disputed note");
  await enqueueNoteEdit("alice", { id: "n2", revision: 1 }, "another note");
  await enqueueCapture("alice", { client_id: "c1", body: "a new capture" });
  const conflict = Object.assign(new Error("changed"), { status: 409, detail: { current: { revision: 9, body: "theirs" } } });
  const sent = [];
  const result = await flushOutbox("alice", () => null, async (_owner, path, payload) => {
    if (path === "/api/notes/n1") throw conflict;
    sent.push(payload.body);
  });

  assert.deepEqual(sent, ["another note", "a new capture"]);
  assert.deepEqual(result, { sent: 2, blocked: 1, failed: 0 });
  assert.deepEqual((await listOutbox("alice")).map((item) => item.payload.body), ["disputed", "a later edit to the disputed note"]);
});

test("captures queued before accounts were recorded are counted, never sent, and counting creates no database", async (t) => {
  installFakeIndexedDb(t);
  assert.equal(await ownerlessCount(), 0);
  assert.deepEqual(await indexedDB.databases(), []);
  assert.equal(ownerlessNotice(0), null);

  await new Promise((resolve, reject) => {
    const request = indexedDB.open("research-workspace", 2);
    request.onupgradeneeded = () => {
      const store = request.result.createObjectStore("outbox", { keyPath: "id", autoIncrement: true });
      store.put({ path: "/api/notes", method: "POST", client_id: "old-1", payload: { body: "private wording" } });
      store.put({ path: "/api/notes", method: "POST", client_id: "old-2", payload: { body: "more private wording" } });
    };
    request.onsuccess = () => { request.result.close(); resolve(); };
    request.onerror = () => reject(request.error);
  });
  await enqueueCapture("alice", { client_id: "c1", body: "alice's" });

  const sent = [];
  await flushOutbox("alice", undefined, async (_owner, _path, payload) => sent.push(payload.body));
  assert.deepEqual(sent, ["alice's"]);
  assert.equal(await ownerlessCount(), 2);
  assert.match(ownerlessNotice(2), /^2 offline captures on this device will not sync/);
});

test("account switches cannot see, replace or replay another account's captures", async (t) => {
  installFakeIndexedDb(t);
  await enqueueCapture("alice", { client_id: "same", body: "alice's note" });
  await enqueueCapture("bob", { client_id: "same", body: "bob's note" });
  assert.equal(await enqueueCapture(null, { client_id: "anonymous", body: "unowned new note" }), false);

  const sent = [];
  const send = async (owner, _path, payload) => sent.push([owner, payload.body]);
  await flushOutbox(null, undefined, send);
  await flushOutbox("bob", undefined, send);
  assert.equal(await pendingCount("bob"), 0);
  assert.equal(await pendingCount("alice"), 1);
  await flushOutbox("alice", undefined, send);

  assert.deepEqual(sent, [["bob", "bob's note"], ["alice", "alice's note"]]);
});

test("interrupted replay stops at a session change and resumes only under the originating account", async (t) => {
  installFakeIndexedDb(t);
  let now = 100;
  t.mock.method(Date, "now", () => now);
  assert.equal(await enqueueCapture("alice", { client_id: "one" }), true);
  assert.equal(await enqueueCapture("alice", { client_id: "two" }), true);
  now -= 1; // The next capture still belongs after the two in the same millisecond.
  assert.equal(await enqueueCapture("alice", { client_id: "three" }), true);
  const requests = [];
  t.mock.method(globalThis, "fetch", async (_path, options) => {
    requests.push([options.headers["X-Capture-Owner"], JSON.parse(options.body).client_id]);
    if (requests.length === 2) {
      return new Response(JSON.stringify({ detail: { code: "capture_account_mismatch" } }), { status: 409 });
    }
    return new Response("{}", { status: 201 });
  });
  await flushOutbox("alice");
  assert.equal(await pendingCount("alice"), 2);
  await flushOutbox("bob");
  assert.equal(requests.length, 2);
  await flushOutbox("alice");
  assert.equal(await pendingCount("alice"), 0);
  assert.deepEqual(requests, [["alice", "one"], ["alice", "two"], ["alice", "two"], ["alice", "three"]]);
});

test("an acknowledgement cannot delete a newer edit queued during replay", async (t) => {
  installFakeIndexedDb(t);
  const note = { id: "n3", revision: 1 };
  await enqueueNoteEdit("alice", note, "previous edit");
  await flushOutbox("alice", undefined, async () => enqueueNoteEdit("alice", note, "newest edit"));
  assert.deepEqual((await listOutbox("alice")).map((item) => item.payload.body), ["newest edit"]);
});

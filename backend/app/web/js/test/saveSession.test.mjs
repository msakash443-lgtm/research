// Run with: node --test backend/app/web/js/test/saveSession.test.mjs
// X.324: when the writing editor saves, what it keeps on the device, and what it never sends without asking.
import test from "node:test";
import assert from "node:assert/strict";
import { createSaveSession, draftIsOlder } from "../editor/saveSession.js";
import { textOf } from "../editor/conflictLogic.js";

const doc = (text) => ({ type: "doc", content: [{ type: "paragraph", content: text ? [{ type: "text", text }] : [] }] });
const version = (number, text, client_save_id = `save-of-v${number}`) => ({ number, id: `v${number}`, client_save_id, content_json: doc(text), content_text: text });
const refusal = (status, detail) => Object.assign(new Error("refused"), { status, detail });
const settle = () => new Promise((resolve) => setImmediate(resolve));

// An editor on `latest`. Requests wait in `requests` until the test answers them.
function open(latest = version(1, "saved")) {
  const h = { requests: [], stored: null, statuses: [], notices: [], conflicts: [], clock: 1000, text: latest?.content_text ?? "", opened: true };
  let ids = 0;
  h.saver = createSaveSession({
    ownerId: "me",
    documentId: "doc",
    latest,
    newId: () => `id-${++ids}`,
    now: () => h.clock,
    editor: { isOpen: () => h.opened, read: () => doc(h.text), show: (json) => { h.text = textOf(json); } },
    ui: {
      status: (text) => h.statuses.push(text),
      notify: (text) => h.notices.push(text),
      changed() {},
      conflict: (mine, theirs) => h.conflicts.push({ mine: textOf(mine), theirs }),
      conflictClosed() {},
    },
    drafts: {
      save: async (draft) => { h.stored = draft; return true; },
      clear: async (_owner, _doc, id) => { if (h.stored?.client_save_id === id) h.stored = null; },
    },
    send: (path, body, options) => new Promise((resolve, reject) => h.requests.push({ path, body, options, resolve, reject })),
  });
  h.type = (text) => { h.text = text; h.saver.markDirty(); };
  h.wait = async (ms) => { h.clock += ms; h.saver.tick(); await settle(); };
  h.answer = async (saved) => { h.requests.at(-1).resolve({ version: saved }); await settle(); };
  h.refuse = async (error) => { h.requests.at(-1).reject(error); await settle(); };
  // What the server would store for the last save request.
  h.accepted = (number) => version(number, textOf(h.requests.at(-1).body.content_json), h.requests.at(-1).body.client_save_id);
  return h;
}

test("typing is saved after a pause, on top of the version it was built on, and the device copy is then removed", async () => {
  const h = open();
  h.type("first words");
  await h.wait(500);
  assert.equal(h.requests.length, 0);
  assert.equal(textOf(h.stored.content_json), "first words");

  await h.wait(2000);
  const [{ path, body }] = h.requests;
  assert.deepEqual([path, body.base_number, textOf(body.content_json)], ["/versions", 1, "first words"]);
  await h.answer(h.accepted(2));
  assert.equal(h.saver.dirty, false);
  assert.equal(h.stored, null);
  assert.equal(h.statuses.at(-1), "Saved · version 2");
});

test("typing without a pause is still sent every twenty seconds", async () => {
  const h = open();
  for (let second = 0; second < 20; second += 1) {
    h.type(`word ${second}`);
    await h.wait(1000);
  }
  assert.equal(h.requests.length, 1);
});

test("text typed while a restore is in flight waits for a choice instead of replacing the restored version", async () => {
  const h = open(version(4, "current"));
  const restoring = h.saver.restore(2);
  await settle();
  h.type("current, plus new words");
  await h.wait(1000);
  await h.answer(version(5, "restored wording", "restore-2"));
  await restoring;

  assert.equal(h.text, "current, plus new words");
  assert.equal(h.conflicts.length, 1);
  assert.equal(h.conflicts[0].mine, "current, plus new words");
  h.type("current, plus more new words");
  await h.wait(60_000);
  assert.equal(h.requests.length, 1, "nothing is sent until the person chooses");
  assert.equal(draftIsOlder(h.stored, version(5, "restored wording", "restore-2")), true, "a reload says the draft predates the restore");

  const keeping = h.saver.resolveConflict(h.conflicts[0].theirs, "mine");
  await settle();
  assert.deepEqual([h.requests[1].body.base_number, textOf(h.requests[1].body.content_json)], [5, "current, plus more new words"]);
  await h.answer(h.accepted(6));
  await keeping;
  assert.equal(h.saver.base, 6);
});

test("choosing the restored version shows it, sends nothing and drops the device copy", async () => {
  const h = open(version(4, "current"));
  const restoring = h.saver.restore(2);
  await settle();
  h.type("typed too late");
  await h.answer(version(5, "restored wording", "restore-2"));
  await restoring;
  await h.saver.resolveConflict(h.conflicts[0].theirs, "theirs");

  assert.deepEqual([h.text, h.saver.base, h.saver.dirty, h.stored, h.requests.length], ["restored wording", 5, false, null, 1]);
});

test("a restore with nothing typed meanwhile shows the restored text and later saves build on it", async () => {
  const h = open(version(4, "current"));
  const restoring = h.saver.restore(2);
  await settle();
  await h.answer(version(5, "restored wording", "restore-2"));
  await restoring;
  assert.deepEqual([h.text, h.conflicts.length], ["restored wording", 0]);
  h.type("restored wording, edited");
  await h.wait(2000);
  assert.equal(h.requests[1].body.base_number, 5);
});

test("a restore first saves unsaved text, and does not start when that save fails", async () => {
  const h = open(version(4, "current"));
  h.type("unsaved");
  const restoring = h.saver.restore(2);
  await settle();
  assert.equal(h.requests[0].path, "/versions");
  await h.refuse(new Error("offline"));
  await restoring;
  assert.equal(h.requests.length, 1);
  assert.match(h.notices.at(-1), /Save your changes before restoring/);
});

for (const left of [false, true]) {
  test(`a checkpoint made during a save is not older than the version that save makes${left ? ", also when the section is left at once" : ""}`, async () => {
    const h = open(version(3, "saved"));
    h.type("one");
    await h.wait(2000);
    h.type("one two");
    if (left) { h.saver.leave(); h.opened = false; } else await h.wait(500);
    const latest = h.accepted(4);
    await h.answer(latest);

    assert.equal(textOf(h.stored.content_json), "one two");
    assert.equal(draftIsOlder(h.stored, latest), false);
    assert.equal(draftIsOlder(h.stored, version(5, "a co-author's save")), true, "a version saved by someone else still warns");
  });
}

test("a draft kept while a save failed is older only once somebody else has saved", async () => {
  const h = open(version(3, "saved"));
  h.type("one");
  await h.wait(2000);
  h.type("one two");
  await h.refuse(new Error("offline"));
  assert.equal(draftIsOlder(h.stored, version(3, "saved")), false);
  assert.equal(draftIsOlder(h.stored, version(4, "a co-author's save")), true);
  assert.equal(draftIsOlder({ base_number: 3 }, { number: 4, client_save_id: undefined }), true, "drafts from before this field still warn");
});

test("a newer version by someone else pauses saving until the person chooses", async () => {
  const h = open();
  h.type("mine");
  await h.wait(2000);
  await h.refuse(refusal(409, { code: "version_conflict", current: version(2, "theirs") }));
  assert.equal(h.conflicts[0].mine, "mine");
  await h.wait(60_000);
  assert.equal(h.requests.length, 1);
});

test("a save refused because another account signed in keeps the text and is not treated as a conflict", async () => {
  const h = open();
  h.type("mine");
  await h.wait(2000);
  await h.refuse(refusal(409, { code: "capture_account_mismatch" }));
  assert.equal(h.conflicts.length, 0);
  assert.equal(textOf(h.stored.content_json), "mine");
  assert.match(h.statuses.at(-1), /different account/);
});

test("a save that breaks a rule is not repeated until the text changes, and one the server missed is retried", async () => {
  const h = open();
  h.type("a quotation without a citation");
  await h.wait(2000);
  await h.refuse(refusal(422));
  await h.wait(60_000);
  assert.equal(h.requests.length, 1);

  h.type("fixed");
  await h.wait(2000);
  await h.refuse(new Error("offline"));
  await h.wait(5000);
  assert.equal(h.requests.length, 2, "waits before trying again");
  await h.wait(5000);
  assert.equal(h.requests.length, 3);
  assert.equal(h.requests[2].body.client_save_id, h.requests[1].body.client_save_id, "the retry is the same save");
});

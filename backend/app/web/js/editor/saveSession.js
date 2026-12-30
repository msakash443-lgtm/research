// What the writing editor has saved, what it still holds, and what may be sent next (X.324). It has no DOM, editor or
// network code, so `node --test` can run every rule: `editor` reads and shows the document, `ui` tells the person what
// happened, `send` posts JSON for the signed-in account, and `drafts` keeps the copy on this device.
//
// One request runs at a time. A save is built on `base`, the newest version this editor has seen; the server refuses it
// (409) when someone else saved first. Text is never sent on top of a version the person has not seen: it waits,
// `paused`, until they choose between the two.
import { planConflictResolution } from "./conflictLogic.js";

const IDLE_MS = 2000;
const MAX_UNSAVED_MS = 20000;
const RETRY_MS = 10000;

const otherAccount = (error) => error.detail?.code === "capture_account_mismatch";

// Whether a draft was written before the latest saved version. A draft kept while a save was under way still carries
// the number that save was built on, but names the save it follows: if that save is the latest version, it is not older.
export function draftIsOlder(draft, latest) {
  if (draft.base_number === (latest?.number ?? 0)) return false;
  return !draft.follows_save_id || draft.follows_save_id !== latest?.client_save_id;
}

export function createSaveSession({ ownerId, documentId, latest, editor, ui, send, drafts, newId, now = Date.now }) {
  const sessionId = newId();
  const s = {
    base: latest?.number ?? 0,
    // The last saved version's id and plain text: a similarity flag's offsets point into this text (X.31.14).
    latestId: latest?.id ?? null,
    latestText: latest?.content_text ?? "",
    dirty: false,
  };
  let firstDirtyAt = 0;
  let lastChangeAt = 0;
  let inFlight = false;
  let paused = false;
  let checkpoint = null;
  let submittedId = null;
  let refusedId = null;
  let retryAfter = 0;

  function adopt(version) {
    s.base = version.number;
    s.latestId = version.id;
    s.latestText = version.content_text;
  }

  function clean() {
    s.dirty = false;
    firstDirtyAt = 0;
  }

  function markDirty() {
    s.dirty = true;
    checkpoint = null;
    lastChangeAt = now();
    if (!firstDirtyAt) firstDirtyAt = lastChangeAt;
    if (!paused) ui.status("Unsaved changes");
  }

  function keepDraft() {
    if (!s.dirty || !editor.isOpen()) return null;
    if (!checkpoint) {
      const local = {
        owner_id: ownerId, document_id: documentId, base_number: s.base, client_save_id: newId(),
        follows_save_id: submittedId, content_json: editor.read(), saved_at: new Date(now()).toISOString(),
      };
      checkpoint = { local, kept: drafts.save(local) };
    }
    return checkpoint;
  }

  async function save({ keepalive = false } = {}) {
    if (!s.dirty || inFlight || paused || !editor.isOpen()) return;
    const submitted = keepDraft();
    const { client_save_id, saved_at, content_json } = submitted.local;
    if (client_save_id === refusedId) return;
    const requestBase = s.base;
    inFlight = true;
    submittedId = client_save_id;
    ui.status("Saving…");
    const kept = await submitted.kept;
    if (!kept && editor.isOpen()) ui.notify("This browser could not keep a local copy of your text. The server save still goes ahead.");
    try {
      const result = await send("/versions", {
        base_number: requestBase, client_save_id, client_session_id: sessionId, client_saved_at: saved_at, content_json,
      }, { keepalive });
      adopt(result.version);
      retryAfter = 0;
      if (checkpoint === submitted) clean();
      // Protect a newer edit even if it has not reached the local checkpoint timer yet.
      keepDraft();
      await drafts.clear(ownerId, documentId, client_save_id);
      if (!editor.isOpen()) return;
      ui.status(s.dirty ? "Unsaved changes" : `Saved · version ${s.base}`);
      if (result.detected?.length) {
        ui.notify(`${result.detected.length} pasted passage(s) match this project's sources. Check them in Record.`);
      }
      ui.changed();
    } catch (error) {
      if (!editor.isOpen()) return;
      const current = keepDraft();
      if (error.status === 409 && !otherAccount(error)) {
        paused = true;
        const theirs = error.detail?.current;
        if (theirs) {
          ui.conflict(current.local.content_json, theirs);
        } else {
          ui.status("Saved elsewhere: this section has a newer version. Reload the section to continue; your text stays in this browser.", true);
        }
      } else if (error.status === 422) {
        refusedId = client_save_id;
        if (current === submitted) ui.status(`Not saved: ${error.message}. Fix it and keep writing, or see Record.`, true);
      } else {
        retryAfter = now() + RETRY_MS;
        const onDevice = await current.kept;
        if (editor.isOpen()) ui.status(!onDevice
          ? "Not saved: neither the server nor this browser kept your text. Keep this section open."
          : otherAccount(error)
            ? "Not saved: this browser is now signed in to a different account. Your text is kept on this device for the account that wrote it, and will be sent when that account signs in again."
            : "Not saved: the server is unavailable. Your text is kept on this device and will be sent again.", true);
      }
    } finally {
      inFlight = false;
    }
  }

  // Applies the researcher's keep-mine/keep-theirs/keep-both choice (`conflictLogic.js`). "theirs" shows that text and
  // stops; "mine" and "both" put the resulting text in the editor and save it on top of `theirs`, which they have now seen.
  async function resolveConflict(theirs, choice) {
    const mine = keepDraft();
    if (!mine) return;
    const plan = planConflictResolution(mine.local.content_json, theirs.content_json, choice);
    s.base = theirs.number;
    ui.conflictClosed();
    if (plan.action === "drop") {
      editor.show(plan.content_json);
      adopt(theirs);
      paused = false;
      clean();
      await drafts.clear(ownerId, documentId, mine.local.client_save_id);
      ui.status(`Kept the saved version · version ${s.base}`);
      ui.changed();
      return;
    }
    if (choice === "both") editor.show(plan.content_json);
    markDirty();
    paused = false;
    await save();
  }

  async function restore(number) {
    if (s.dirty) await save();
    if (s.dirty || inFlight || !editor.isOpen()) {
      ui.notify("Save your changes before restoring, then try again.");
      return;
    }
    inFlight = true;
    try {
      const { version } = await send(`/versions/${number}/restore`, { base_number: s.base });
      if (editor.isOpen() && s.dirty) {
        // Typed while the restore ran: that text replaces the restored version only if the person says so. `base` stays
        // behind until then, so the draft kept on this device is also known to predate the restored version.
        paused = true;
        ui.conflict(keepDraft().local.content_json, version, number);
        return;
      }
      adopt(version);
      if (!editor.isOpen()) return;
      editor.show(version.content_json);
      ui.status(`Restored version ${number} as version ${s.base}.`);
      ui.changed();
    } catch (error) {
      if (editor.isOpen()) ui.notify(error.status === 409 && !otherAccount(error) ? "This section changed while you were restoring. Reload it and try again." : error.message);
    } finally {
      inFlight = false;
    }
  }

  function tick() {
    if (!s.dirty) return;
    keepDraft();
    if (inFlight || paused || now() < retryAfter) return;
    if (now() - lastChangeAt >= IDLE_MS || now() - firstDirtyAt >= MAX_UNSAVED_MS) save();
  }

  // The page is being hidden or left: keep the text here and try once more to send it.
  function leave() {
    keepDraft();
    save({ keepalive: true });
  }

  return Object.assign(s, { markDirty, save, resolveConflict, restore, tick, leave });
}

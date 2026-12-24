// Run with: node --test backend/app/web/js/test/recoveryLock.test.mjs
// While recovered text awaits Use or Discard, nothing may change the document: a change would be checkpointed over it.
import test from "node:test";
import assert from "node:assert/strict";
import * as PM from "../../vendor/prosemirror/prosemirror.bundle.js";
import { schema } from "../editor/schema.js";
import { PROVENANCE_META, provenancePlugin } from "../editor/provenance.js";
import { RECOVERY_DECIDED, recoveryLock } from "../editor/recoveryLock.js";

function stateWith(pending) {
  return PM.state.EditorState.create({
    schema,
    doc: schema.node("doc", null, [schema.node("paragraph")]),
    plugins: [provenancePlugin({ actor: "me" }), recoveryLock(pending)],
  });
}

const editable = (state) => state.plugins.every((plugin) => plugin.props.editable?.call(plugin, state) !== false);

test("edits are refused until the recovery is decided, while server text still loads", () => {
  let state = stateWith(true);
  assert.equal(editable(state), false);
  state = state.apply(state.tr.insertText("typed over the banner", 1));
  assert.equal(state.doc.textContent, "");

  state = state.apply(state.tr.insertText("loaded", 1).setMeta(PROVENANCE_META, "load"));
  assert.equal(state.doc.textContent, "loaded");

  state = state.apply(state.tr.setMeta(RECOVERY_DECIDED, true));
  assert.equal(editable(state), true);
  state = state.apply(state.tr.insertText("!", state.doc.content.size - 1));
  assert.equal(state.doc.textContent, "loaded!");
});

test("an editor with nothing to recover is not locked", () => {
  let state = stateWith(false);
  assert.equal(editable(state), true);
  state = state.apply(state.tr.insertText("x", 1));
  assert.equal(state.doc.textContent, "x");
});

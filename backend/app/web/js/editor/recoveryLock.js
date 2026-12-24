// Locks the document while recovered text awaits the person's choice (Use or Discard). A change made meanwhile
// would be checkpointed under the same key as the recovered draft and replace it. Server text still loads.
import * as PM from "../../vendor/prosemirror/prosemirror.bundle.js";
import { PROVENANCE_META } from "./provenance.js";

export const recoveryKey = new PM.state.PluginKey("recovery");
export const RECOVERY_DECIDED = "recovery-decided";

const isLoad = (tr) => (tr.getMeta("appendedTransaction") || tr).getMeta(PROVENANCE_META) === "load";

export function recoveryLock(pending) {
  return new PM.state.Plugin({
    key: recoveryKey,
    state: {
      init: () => pending,
      apply: (tr, locked) => locked && !tr.getMeta(RECOVERY_DECIDED),
    },
    filterTransaction: (tr, state) => !tr.docChanged || !recoveryKey.getState(state) || isLoad(tr),
    props: { editable: (state) => !recoveryKey.getState(state) },
  });
}

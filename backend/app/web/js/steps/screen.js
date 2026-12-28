import { el, label, toast } from "../dom.js";
import { request, projectApi } from "../api.js";
import { coverageBadge, errorCard } from "./common.js";
import { newestRender } from "../inboxLogic.js";
import { suggestionPanel } from "../suggestion.js";
import { discussionBlock } from "./screeningDiscussion.js";
import { afterDecision, authorsText, confidenceText, completionMode, completionView, countsText, fetchEntireQueue, groupByPreprint, keyAction, OTHER_EXCLUSION_REASON, runBulk, safeLink, SCREENING_STAGES, typedReason, undoEntries } from "./screenLogic.js";

// Two-stage screening (M2.3.1), built from the approved wireframe docs/wireframes/screening-queue.html.
// Every decision is a person's own: the AI suggestion is withheld until the person has decided the record
// themselves (X.224), then shown beside their decision as a suggestion, never pre-selected.
// Keys: I include, E exclude (then 1-9 for the reason), M maybe, J previous, K next, U undo, A show/hide the
// AI suggestion, O open the source link, ? help. Bulk actions and the conflict queue are M2.3.2.
let keyHandler = null;
const renders = newestRender();

function reasonDialog(decision, codes) {
  const dialog = el("dialog", { attrs: { "aria-labelledby": "screen-reason-title" } });
  const form = el("form", { attrs: { method: "dialog" } });
  const verb = decision === "include" ? "Include" : "Exclude";
  form.append(el("h2", { text: `${verb}: record the reason`, attrs: { id: "screen-reason-title" } }));
  form.append(el("p", { className: "muted small", text: `Choose the matching ${decision === "include" ? "inclusion" : "exclusion"} criterion, or choose Any other and describe it.` }));
  const list = el("div", { className: "screen-reasons" });
  const note = el("input", { attrs: { name: "note", maxlength: "2000", "aria-label": "Note (optional)", placeholder: "Note (optional, stays in the audit file)" } });
  const cancel = el("button", { type: "button", className: "quiet-button", text: "Cancel (Esc)" });
  cancel.addEventListener("click", () => dialog.close());
  form.append(list, note, el("div", { className: "dialog-actions", children: [cancel] }));
  dialog.append(form);
  document.body.append(dialog);
  const pick = (code) => {
    clearTimeout(timer); // a click during a digit wait must not let the wait pick a second reason
    dialog.dispatchEvent(new CustomEvent("reason", { detail: { code, note: note.value.trim() || null } }));
    dialog.close();
  };
  codes.forEach((criterion, index) => {
    const button = el("button", { type: "button", className: "quiet-button screen-reason", text: `${index + 1}  ${criterion.code}  ${criterion.text}` });
    button.addEventListener("click", () => pick(criterion.code));
    list.append(button);
  });
  const other = el("button", { type: "button", className: "quiet-button screen-reason", text: "Any other — type a reason below" });
  other.addEventListener("click", () => {
    const detail = note.value.trim();
    if (!detail) { note.focus(); return; }
    pick(decision === "exclude" ? OTHER_EXCLUSION_REASON : null);
  });
  list.append(other);
  // Digits: 1–9 pick at once; for 10 and up, type both digits (a single "1" waits briefly in case a "0" follows).
  let typed = "";
  let timer = null;
  const fire = () => {
    if (!dialog.open) return; // closed during the wait, e.g. by moving to another view
    // A lone digit that waited (reason 1 when 10+ exist) is the reason itself once the wait runs out.
    const n = Number.parseInt(typed, 10);
    typed = "";
    if (n >= 1 && n <= codes.length) pick(codes[n - 1].code);
  };
  dialog.addEventListener("keydown", (event) => {
    if (event.target === note || event.ctrlKey || event.metaKey || event.altKey) return;
    if (!/^[0-9]$/.test(event.key)) return;
    event.preventDefault();
    clearTimeout(timer);
    typed += event.key;
    const r = typedReason(typed, codes.length);
    if (r.index !== undefined) fire();
    else if (r.wait) timer = setTimeout(fire, 800);
    else typed = ""; // the digits name no reason (e.g. "13" with 12): pick nothing, start again
  });
  dialog.addEventListener("close", () => {
    clearTimeout(timer);
    dialog.remove();
  });
  return dialog;
}

async function loadAgreement(api, stage) {
  try {
    return await request(api(`/agreement?stage=${stage}`));
  } catch (error) {
    return { error: error.message };
  }
}

// Where two reviewers disagree (M2.4.2b's `conflicts`). Nobody's answer is final for such a record until the two
// reviewers have documented a discussion and an independent owner or supervisor has ruled with a written reason
// (X.225, X.227). `who` is the signed-in person's part in it (see screeningDiscussion.js); null when dual screening is off.
async function renderConflicts(box, agreement, names, who) {
  box.replaceChildren(el("h2", { text: "Disagreements between reviewers" }));
  if (agreement.error) {
    box.append(el("p", { className: "muted small", text: `Not available: ${agreement.error}` }));
    return;
  }
  const text = agreement.n == null
    ? "Agreement figures (kappa, percent agreement) are visible to the project owner only."
    : agreement.n === 0
      ? "No record has been decided by two reviewers yet, so there is no agreement figure."
      : `Agreement on ${agreement.n} records two reviewers both decided: ${Math.round(agreement.percent_agreement * 100)}%, Cohen's kappa ${agreement.kappa == null ? "not defined yet" : agreement.kappa.toFixed(2)}${agreement.band ? ` (${agreement.band})` : ""}.`;
  box.append(el("p", { className: "muted small", text }));
  if (agreement.note) box.append(el("p", { className: "muted small", text: agreement.note }));
  if (!agreement.conflicts.length) {
    box.append(el("p", { text: "No disagreements." }));
    return;
  }
  const list = el("ul", { className: "screen-conflict-list" });
  box.append(list);
  for (const conflict of agreement.conflicts) {
    const row = el("li");
    row.append(el("strong", { text: conflict.title || "(untitled)" }));
    const decisions = el("ul");
    conflict.decisions.forEach((d) =>
      decisions.append(el("li", { className: "small", text: `${names.get(String(d.decider)) || d.decider}: ${label(d.decision)}${d.reason_code ? ` (${d.reason_code})` : ""}` }))
    );
    row.append(decisions);
    list.append(row);
    if (who) row.append(await discussionBlock(conflict, { ...who, names }));
  }
}

async function render(root, ctx, stage = "title_abstract", sort = "oldest") {
  if (keyHandler) document.removeEventListener("keydown", keyHandler, true);
  keyHandler = null;
  const token = renders.start();
  // A queue that arrives after a newer one was asked for, or after the person left, is not shown (X.297).
  const stale = () => !renders.isCurrent(token) || !root.isConnected;
  const api = (suffix) => projectApi(ctx.project.id, `/screening${suffix}`);
  // Every page of the waiting list, not just the first 200 (M2.3.4).
  const loadQueue = () => fetchEntireQueue((offset) => request(api(`/queue?stage=${stage}&limit=200&offset=${offset}&sort=${sort}`)));
  let queue;
  let savedUndoEntries;
  try {
    [queue, savedUndoEntries] = await Promise.all([
      loadQueue(),
      request(api(`/decisions?stage=${stage}&mine=true&limit=1000`)),
    ]);
  } catch (error) {
    if (!stale()) root.replaceChildren(errorCard(error.message, ctx.refresh));
    return;
  }
  if (stale()) return;
  const criteria = ctx.summary.criteria?.criteria || [];
  const exclusions = criteria.filter((c) => c.kind === "exclude");
  const state = { items: queue.items, counts: queue.counts, pending: queue.pending, index: 0, showAi: true, undoStack: undoEntries(savedUndoEntries), busy: false, selected: new Set(), revealed: null };
  const canDecide = ctx.canWrite && !queue.locked;
  const stageSelect = el("select", { attrs: { "aria-label": "Screening stage" } });
  SCREENING_STAGES.forEach((option) => {
    const node = el("option", { text: option.label, attrs: { value: option.value } });
    node.selected = option.value === stage;
    stageSelect.append(node);
  });
  stageSelect.addEventListener("change", () => render(root, ctx, stageSelect.value, sortSelect.value));
  const stageControl = el("label", { className: "screen-stage", text: "Screening stage: ", children: [stageSelect] });
  const sortSelect = el("select", { attrs: { "aria-label": "Screening order" } });
  [["oldest", "Oldest first"], ["question_match", "Question match"]].forEach(([value, text]) => {
    const node = el("option", { text, attrs: { value } });
    node.selected = value === sort;
    sortSelect.append(node);
  });
  sortSelect.addEventListener("change", () => render(root, ctx, stage, sortSelect.value));
  const sortControl = el("label", { className: "screen-sort", text: "Order: ", children: [sortSelect] });

  const header = el("p", { className: "screen-counts" });
  const notice = el("p", { className: "muted small screen-notice" });
  const list = el("ol", { className: "screen-list", attrs: { "aria-label": "Records to screen" } });
  const record = el("div", { className: "screen-record" });
  const actions = el("div", { className: "screen-actions" });
  const side = el("aside", { className: "screen-side" });
  const bulkCount = el("span", { className: "muted small", text: "0 selected" });
  const bulkMaybe = el("button", { type: "button", className: "quiet-button", text: "Mark Maybe" });
  const bulkExclude = el("button", { type: "button", className: "quiet-button", text: "Exclude…" });
  const bulkBar = el("div", { className: "screen-bulk", children: [bulkCount, bulkMaybe, bulkExclude] });
  bulkMaybe.addEventListener("click", () => bulkDecide("maybe"));
  bulkExclude.addEventListener("click", () => {
    if (state.selected.size === 0 || !canDecide || state.busy) return;
    if (exclusions.length === 0) {
      toast("Add an exclusion criterion on Criteria & seeds first: every exclusion needs a reason.");
      return;
    }
    const dialog = reasonDialog("exclude", exclusions);
    dialog.addEventListener("reason", (event) => bulkDecide("exclude", event.detail.code, event.detail.note));
    dialog.showModal();
  });
  const help = el("p", {
    className: "muted small",
    text: "Keys: I include · E exclude (then the reason's number; for 10 and up, type both digits) · M maybe · J previous · K next · U undo · A show/hide AI suggestion · O open the source link",
  });

  if (!ctx.canWrite) notice.textContent = "You can read the queue, but only an owner or co-author can screen.";
  else if (queue.locked) notice.textContent = "Screening is locked because G3 is approved. Reopen G3 on Approvals to change a decision.";
  else if (queue.dual_screen_enabled) notice.textContent = "Dual screening is on: other reviewers' decisions and AI suggestions stay hidden until you decide.";
  else if (queue.sort === "relevance") notice.textContent = "Ordered by predicted relevance, from your own earlier decisions. It is only an order, never a decision.";
  else if (queue.sort === "question_match") notice.textContent = "Ordered by how well each record's words match the research question and inclusion criteria. It is only an order, never a decision.";
  else if (sort === "question_match" && queue.sort_note) notice.textContent = queue.sort_note;
  else if (stage === "full_text") notice.textContent = "Full-text screening contains only papers that passed title/abstract screening. A final Include makes a paper eligible for the evidence base.";

  const current = () => state.items[state.index] || null;
  const mode_ = () => completionMode({ items: state.items, pending: state.pending, counts: state.counts });

  function renderList() {
    const rows = [];
    for (const group of groupByPreprint(state.items, queue.peer_reviewed_only)) {
      if (group.title) rows.push(el("li", { className: "screen-group muted small", text: group.title }));
      rows.push(...group.indices.map((i) => itemRow(state.items[i], i)));
    }
    list.replaceChildren(...rows);
  }

  function itemRow(item, i) {
    const li = el("li", { className: `screen-item${i === state.index ? " active" : ""}` });
    const box = el("input", { type: "checkbox", attrs: { "aria-label": `Select: ${item.title || "untitled"}` } });
    box.checked = state.selected.has(item.source_id);
    box.disabled = !canDecide;
    box.addEventListener("change", () => {
      if (box.checked) state.selected.add(item.source_id);
      else state.selected.delete(item.source_id);
      renderBulk();
    });
    const button = el("button", { type: "button", className: "quiet-button screen-item-button", text: item.title || "(untitled)" });
    button.addEventListener("click", () => {
      state.index = i;
      renderAll();
    });
    li.append(box, button);
    return li;
  }

  function renderBulk() {
    bulkCount.textContent = `${state.selected.size} selected`;
    const none = !canDecide || state.busy || state.selected.size === 0;
    bulkMaybe.disabled = none;
    bulkExclude.disabled = none;
  }

  // Bulk actions (wireframe: bulk Maybe and bulk Exclude with one reason): each record still gets its own
  // decision row, sent one at a time, so the audit file is the same as if they were decided singly. Leaving the queue
  // stops the run: records not sent yet stay undecided, and the message says how many were recorded (X.297).
  async function bulkDecide(decision, reasonCode = null, note = null) {
    if (!canDecide || state.busy || state.selected.size === 0) return;
    state.busy = true;
    renderBulk();
    renderActions();
    const ids = [...state.selected];
    const { done, failure } = await runBulk(ids, (id) => {
      if (!layout.isConnected) throw new Error("you left the screening queue. The rest are still waiting for a decision.");
      return request(api("/decisions"), {
        method: "POST",
        body: JSON.stringify({ source_id: id, stage, decision, reason_code: reasonCode, note }),
      });
    });
    done.forEach((id) => {
      state.selected.delete(id);
      state.undoStack.push({ sourceId: id });
      const at = state.items.findIndex((i) => i.source_id === id);
      if (at >= 0) state.items.splice(at, 1);
      state.pending = Math.max(0, state.pending - 1);
      state.counts = afterDecision(state.counts, decision);
    });
    if (state.index >= state.items.length) state.index = Math.max(0, state.items.length - 1);
    state.busy = false;
    toast(failure ? `${done.length} of ${ids.length} recorded, then stopped: ${failure}` : `${done.length} records: ${label(decision)} recorded.`);
    renderAll();
    afterAction();
  }

  function renderRecord() {
    const item = current();
    if (!item) {
      // "Nothing left" only when the server's own count says so; records it still counts but the screen did not
      // load would be a loading fault, and is said as one (X.219: completion and its route are the primary content).
      const mode = mode_();
      const view = completionView(mode, stage, { locked: queue.locked, othersPending: (state.counts.unscreened || 0) + (state.counts.conflict || 0) > 0 });
      const text = mode === "unloaded"
        ? `${state.pending} records are still waiting for your decision but did not load. Reload the page to see them.`
        : view.text;
      const nodes = [el("h2", { text: view.title })];
      if (text) nodes.push(el("p", { className: "muted", text }));
      if (view.primary) {
        const go = el("button", { type: "button", className: "screen-primary", text: view.primary.label });
        go.addEventListener("click", () => (view.primary.action === "stage" ? render(root, ctx, view.primary.stage, sort) : ctx.navigate("approvals")));
        nodes.push(go);
      }
      record.replaceChildren(...nodes);
      return;
    }
    const link = safeLink(item.doi);
    const meta = el("p", { className: "muted small", text: `${authorsText(item.authors)} · ${item.year ?? "year unknown"}` });
    const source = link
      ? el("a", { href: link, target: "_blank", rel: "noopener noreferrer", text: `DOI ${item.doi}` })
      : el("span", { className: "muted small", text: "No DOI recorded" });
    const found = item.found_via ? el("p", { className: "muted small", text: `Found via ${label(item.found_via.method || "another search")}` }) : null;
    record.replaceChildren(
      el("h2", { text: item.title || "(untitled)" }),
      meta,
      el("p", { children: [source] }),
      ...(found ? [found] : []),
      coverageBadge(item.coverage),
      ...(item.preprint ? [el("p", { className: "muted small screen-preprint", text: "Preprint, not peer reviewed" })] : []),
      ...(item.matched_terms && item.matched_terms.length
        ? [el("p", { className: "muted small screen-matched-terms", text: `Matched terms: ${item.matched_terms.join(", ")}` })]
        : []),
      el("h3", { text: "Abstract" }),
      el("p", { className: "screen-abstract", text: item.abstract || "No abstract recorded for this record." })
    );
  }

  function renderActions() {
    actions.replaceChildren();
    const item = current();
    const decide = (name, text, handler, disabled = false) => {
      const button = el("button", { type: "button", className: name === "include" || name === "exclude" || name === "maybe" ? `screen-${name}` : "quiet-button", text });
      button.disabled = disabled || state.busy;
      button.addEventListener("click", handler);
      actions.append(button);
    };
    const off = !canDecide || !item;
    if (mode_() !== "active") {
      // Nothing to decide: the decision and navigation buttons would do nothing, so only Undo stays.
      decide("undo", "Undo (U)", undo, !canDecide || state.undoStack.length === 0);
      return;
    }
    decide("include", "Include… (I)", openInclude, off);
    decide("exclude", "Exclude… (E)", openExclude, off);
    decide("maybe", "Maybe (M)", () => decideCurrent("maybe"), off);
    decide("prev", "← Previous (J)", () => step(-1), state.index <= 0);
    decide("next", "Next → (K)", () => step(1), state.index >= state.items.length - 1);
    decide("undo", "Undo (U)", undo, !canDecide || state.undoStack.length === 0);
  }

  function renderSide() {
    const box = el("section", { className: "panel screen-criteria" });
    box.append(el("h3", { text: "Criteria" }));
    box.append(el("p", { className: "muted small", text: "Inclusion criteria describe what must be present; exclusion criteria describe what disqualifies a study. Record the matching reason whenever you include or exclude a record. Use Any other to write a reason not yet listed." }));
    if (criteria.length === 0) box.append(el("p", { className: "muted small", text: "No criteria yet. Add them on Criteria & seeds." }));
    else {
      const ul = el("ul");
      criteria.forEach((c) => ul.append(el("li", { children: [el("code", { text: c.code }), document.createTextNode(` ${c.text}`)] })));
      box.append(ul);
    }
    const ai = el("section", { className: "panel screen-ai", attrs: { "aria-live": "polite" } });
    const title = el("h3", { text: "AI suggestion, not a decision" });
    const note = (text) => el("p", { className: "muted small", text });
    const r = state.revealed;
    // How sure the AI says it is, and the words of the record it points to (X.77).
    const evidenceBlock = (s) => {
      const block = el("div", { className: "screen-evidence" });
      const level = confidenceText(s.confidence_level, s.confidence);
      if (level) block.append(el("p", { className: `small confidence-${s.confidence_level}`, text: level }));
      if (s.evidence_quote) {
        block.append(note(`The AI points to this ${s.evidence_source || "text"} in the record:`), el("blockquote", { text: s.evidence_quote }));
      } else if (s.decision) block.append(note("The AI gave no quote from the record."));
      return block;
    };
    if (stage !== "title_abstract") {
      ai.append(title, note("AI suggestions are made at title/abstract screening only."));
    } else if (!state.showAi) {
      ai.append(title, note("Hidden. Press A to show it."));
    } else if (!r) {
      ai.append(title, note("Withheld until you decide a record, so the suggestion cannot sway your decision. It then appears here beside your own."));
    } else {
      const mine = `${label(r.your_decision)}${r.your_reason_code ? ` (${r.your_reason_code})` : ""}`;
      ai.append(title, el("p", { className: "small", text: `Your decision on “${r.title}”: ${mine}` }));
      const s = r.suggestion;
      if (!s) ai.append(note("The AI gave no suggestion for this record."));
      else {
        const conf = s.confidence == null ? "" : ` · confidence ${Math.round(s.confidence * 100)}%`;
        ai.append(
          el("p", { text: `AI suggested: ${label(s.decision)}${s.reason_code ? ` (${s.reason_code})` : ""}${conf}` }),
          el("p", { className: "small", text: r.agrees ? "It matches your decision." : "It differs from your decision. Your decision stands unless you change it." }),
          el("p", { className: "small", text: s.rationale || "No rationale recorded." }),
          evidenceBlock(s),
          note("A suggestion only. It counts for nothing unless you change your decision to it.")
        );
        // The shared panel (X.46.4): Accept replaces YOUR decision with the suggestion, Discard sets it aside.
        if (s.id && !r.agrees && !["discarded", "locked"].includes(s.state)) {
          const wanted = r.sourceId;
          suggestionPanel({ ...ctx, canWrite: canDecide }, {
            targetKind: "screening",
            targetId: wanted,
            onChange: async (path) => {
              if (/\/(?:accept|edit-accept)$/.test(path)) state.undoStack.push({ sourceId: wanted, suggestionId: path.split("/")[1] });
              state.revealed = null;
              await loadReveal(wanted);
              await reloadQueue();
            },
          }).then((panel) => {
            if (state.revealed?.sourceId === wanted && panel.querySelector(".suggestion-card")) ai.replaceChildren(panel, evidenceBlock(s));
          });
        }
      }
    }
    const toggle = el("button", { type: "button", className: "quiet-button", text: state.showAi ? "Hide suggestion (A)" : "Show suggestion (A)" });
    toggle.addEventListener("click", () => {
      state.showAi = !state.showAi;
      renderAll();
    });
    side.replaceChildren(box, ai, toggle);
  }

  // After the panel records something (an accepted suggestion is a decision), reload the queue so the record
  // leaves it, keeping the person's place.
  // A reload asked for while a decision or undo is in flight waits for it, so the reload never lands between that
  // request and its update (its pending count and counts would then be taken away twice).
  function afterAction() {
    if (!state.reloadWanted) return;
    state.reloadWanted = false;
    reloadQueue();
  }

  async function reloadQueue() {
    if (state.busy) {
      state.reloadWanted = true;
      return;
    }
    state.busy = true;
    try {
      const fresh = await loadQueue();
      const keep = current()?.source_id;
      state.items = fresh.items;
      state.counts = fresh.counts;
      state.pending = fresh.pending;
      const at = state.items.findIndex((i) => i.source_id === keep);
      state.index = at >= 0 ? at : Math.min(state.index, Math.max(0, state.items.length - 1));
    } catch (error) {
      toast(error.message);
    }
    state.busy = false;
    renderAll();
    afterAction();
  }

  function renderAll() {
    const active = mode_() === "active";
    queueSection.hidden = !active;
    layout.classList.toggle("screen-done", !active);
    header.textContent = countsText(state.counts, state.pending);
    renderList();
    renderBulk();
    renderRecord();
    renderActions();
    renderSide();
  }

  function step(delta) {
    const next = state.index + delta;
    if (next < 0 || next >= state.items.length) return;
    state.index = next;
    renderAll();
  }

  // Once this person has decided a record, fetch the AI's suggestion for it; the server answers 404 before that.
  async function loadReveal(sourceId, title = state.revealed?.title) {
    if (stage !== "title_abstract") return;
    try {
      state.revealed = { ...(await request(api(`/suggestion/${sourceId}`))), sourceId, title: title || "this record" };
    } catch (error) {
      state.revealed = null;
    }
    renderSide();
  }

  async function decideCurrent(decision, reasonCode = null, note = null) {
    const item = current();
    if (!item || !canDecide || state.busy) return;
    state.busy = true;
    renderActions();
    try {
      await request(api("/decisions"), {
        method: "POST",
        body: JSON.stringify({ source_id: item.source_id, stage, decision, reason_code: reasonCode, note }),
      });
      state.undoStack.push({ sourceId: item.source_id });
      // Remove by id, and keep the person on the record they are now viewing: they may have moved on while the
      // request was in flight.
      const keep = current()?.source_id;
      const at = state.items.findIndex((i) => i.source_id === item.source_id);
      if (at >= 0) state.items.splice(at, 1);
      state.pending = Math.max(0, state.pending - 1);
      state.counts = afterDecision(state.counts, decision);
      const back = state.items.findIndex((i) => i.source_id === keep);
      state.index = back >= 0 ? back : Math.min(state.index, Math.max(0, state.items.length - 1));
      toast(`${label(decision)} recorded.`);
      state.revealed = null;
      loadReveal(item.source_id, item.title);
    } catch (error) {
      toast(error.message);
    } finally {
      state.busy = false;
      renderAll();
      afterAction();
    }
  }

  function openExclude() {
    if (!current() || !canDecide || state.busy) return;
    if (exclusions.length === 0) {
      toast("Add an exclusion criterion on Criteria & seeds first: every exclusion needs a reason.");
      return;
    }
    const dialog = reasonDialog("exclude", exclusions);
    dialog.addEventListener("reason", (event) => decideCurrent("exclude", event.detail.code, event.detail.note));
    dialog.showModal();
  }

  function openInclude() {
    if (!current() || !canDecide || state.busy) return;
    const inclusions = criteria.filter((c) => c.kind === "include");
    const dialog = reasonDialog("include", inclusions);
    dialog.addEventListener("reason", (event) => decideCurrent("include", event.detail.code, event.detail.note));
    dialog.showModal();
  }

  async function undo() {
    const entry = state.undoStack[state.undoStack.length - 1];
    const sourceId = entry?.sourceId;
    if (!sourceId || !canDecide || state.busy) return;
    state.busy = true;
    try {
      const undoPath = entry.suggestionId ? `/suggestions/${entry.suggestionId}/undo` : null;
      await request(undoPath ? projectApi(ctx.project.id, undoPath) : api("/decisions/undo"), {
        method: "POST",
        ...(undoPath ? {} : { body: JSON.stringify({ source_id: sourceId, stage }) }),
      });
      state.undoStack.pop();
      state.revealed = null; // undecided again: the suggestion is withheld again
      // The undo has been recorded: the record is waiting again even if the reload below fails, so count it now.
      state.pending += 1;
      try {
        const fresh = await loadQueue();
        state.items = fresh.items;
        state.counts = fresh.counts;
        state.pending = fresh.pending;
        state.index = Math.max(0, state.items.findIndex((i) => i.source_id === sourceId));
        toast("Undone. The record is back in your queue.");
      } catch (error) {
        toast(`Undone, but the queue did not reload: ${error.message}. Reload the page to see it.`);
      }
    } catch (error) {
      toast(error.message);
    } finally {
      state.busy = false;
      renderAll();
      afterAction();
    }
  }

  const handle = (event) => {
    // The document outlives this screen, so tie the handler to this screen's own nodes: once another view
    // replaces them the keys must stop working.
    if (!layout.isConnected) {
      document.removeEventListener("keydown", handle, true);
      return;
    }
    if (layout.closest("[inert]")) return; // behind an open drawer
    const action = keyAction({
      key: event.key,
      ctrlKey: event.ctrlKey,
      metaKey: event.metaKey,
      altKey: event.altKey,
      targetTag: event.target?.tagName,
      dialogOpen: Boolean(document.querySelector("dialog[open]")),
    });
    const handlers = {
      include: openInclude,
      exclude: openExclude,
      maybe: () => decideCurrent("maybe"),
      next: () => step(1),
      previous: () => step(-1),
      undo,
      "toggle-ai": () => {
        state.showAi = !state.showAi;
        renderAll();
      },
      open: () => {
        const link = safeLink(current()?.doi);
        if (link) window.open(link, "_blank", "noopener,noreferrer");
        else toast("This record has no DOI to open.");
      },
      help: () => toast(help.textContent),
    };
    const handler = action && handlers[action];
    if (!handler) return;
    event.preventDefault();
    handler();
  };
  keyHandler = handle;
  document.addEventListener("keydown", handle, true);

  const queueSection = el("section", { className: "panel screen-queue", children: [bulkBar, list] });
  const layout = el("div", { className: "screen-layout", children: [queueSection, el("section", { className: "panel", children: [record, actions] }), side] });
  const conflicts = el("section", { className: "panel screen-conflicts" });
  root.replaceChildren(el("div", { className: "screen-controls", children: [stageControl, sortControl] }), header, notice, layout, conflicts, help);
  renderAll();
  const names = new Map((ctx.summary.members || []).map((m) => [String(m.user_id), m.display_name || m.email]));
  // Under dual screening each conflict shows its discussion thread; the two reviewers write in it and an independent
  // owner or supervisor rules with a written reason (X.227). The server enforces who may do what (X.225).
  const who = queue.dual_screen_enabled
    ? {
        userId: String(ctx.user?.id),
        canWrite: ctx.canWrite,
        canRule: ctx.role === "owner" || ctx.role === "supervisor",
        locked: queue.locked,
        criteria,
        api,
        stage,
        refresh: ctx.refresh,
      }
    : null;
  await renderConflicts(conflicts, await loadAgreement(api, stage), names, who);
}

export default { render };

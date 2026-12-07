import { $, el, label, toast, confirmAction } from "../dom.js";
import { request, projectApi } from "../api.js";
import { GATE_NAMES } from "../workflow.js";
import { coverageSummary } from "../fulltextCoverageLogic.js";

// One gate's row, reused on Scope (G1), Search (G2) and the full Approvals list.
export function gateCard(ctx, code) {
  const gate = (ctx.summary.gates || []).find((g) => g.code === code);
  const list = el("ul", { className: "gate-list" });
  if (!gate) return list;
  const row = el("li", { className: `gate-row gate-${gate.status}` });
  row.append(
    el("span", { className: "gate-code", text: gate.code }),
    el("span", { className: "gate-title", text: GATE_NAMES[gate.code] }),
    el("span", { className: "gate-status", text: label(gate.status) })
  );
  if (gate.note) row.append(el("p", { className: "small muted gate-note", text: `Note: ${gate.note}` }));
  if (gate.status !== "approved" && (gate.waiting_for || []).length > 0) {
    row.append(el("p", { className: "small muted gate-waiting", text: `Waits for ${gate.waiting_for.join(", ")}` }));
  }
  if (gate.can_reopen) {
    const reopen = el("button", { className: "quiet-button", text: "Reopen" });
    reopen.addEventListener("click", () => {
      const dialog = $("#reopen-dialog");
      dialog.dataset.gateCode = gate.code;
      $("#reopen-gate-label").textContent = `${gate.code} · ${GATE_NAMES[gate.code]}`;
      dialog.showModal();
    });
    row.append(reopen);
  }
  if (gate.can_decide && gate.status !== "approved") {
    const approve = el("button", { text: "Approve" });
    // G7 on a research type with no human participants (X.43.8, decision 5): approval needs an explicit
    // confirmation instead of a full ethics pack, so the button stays disabled until it is checked.
    const needsConfirm = gate.code === "G7" && ctx.summary.stage?.human_participants === false;
    if (needsConfirm) {
      const confirmLabel = el("label", { className: "checkbox-label" });
      const checkbox = el("input", { attrs: { type: "checkbox" } });
      confirmLabel.append(checkbox, document.createTextNode(" Confirm: this study has no human participants"));
      row.append(confirmLabel);
      approve.disabled = true;
      checkbox.addEventListener("change", () => {
        approve.disabled = !checkbox.checked;
      });
    }
    approve.addEventListener("click", async () => {
      const ok = await confirmAction(
        `Approve ${gate.code} (${GATE_NAMES[gate.code]})?`,
        "This is your decision as a person. Work waiting on this gate will start.",
        "Approve"
      );
      if (!ok) return;
      approve.disabled = true;
      try {
        const body = needsConfirm ? { confirm_no_human_participants: true } : {};
        await request(projectApi(ctx.project.id, `/gates/${gate.code}/approve`), { method: "POST", body: JSON.stringify(body) });
        await ctx.refresh();
      } catch (error) {
        toast(error.message);
        approve.disabled = false;
      }
    });
    const reject = el("button", { className: "quiet-button", text: "Reject" });
    reject.addEventListener("click", () => {
      const dialog = $("#reject-dialog");
      dialog.dataset.gateCode = gate.code;
      $("#reject-gate-label").textContent = `${gate.code} · ${GATE_NAMES[gate.code]}`;
      dialog.showModal();
    });
    row.append(approve, reject);
  }
  list.append(row);
  return list;
}

// Collects a written reason (10-500 chars) for each unmet Recommended exit condition, prompting
// one at a time; `null` if the researcher cancels any of them (X.165). A native `window.prompt` is
// used here rather than a styled dialog (see `confirmAction`'s note: CSP allows it) because the
// number of conditions to ask about is only known once the server refuses the advance.
async function collectOverrideReasons(conditions) {
  const reasons = {};
  for (const condition of conditions) {
    let reason = null;
    while (reason === null) {
      const input = window.prompt(
        `${condition.message}\n\nYou can move on without this, but write why (10-500 characters), or Cancel to stop.`
      );
      if (input === null) return null;
      const trimmed = input.trim();
      const length = Array.from(trimmed).length;
      if (length >= 10 && length <= 500) reason = trimmed;
    }
    reasons[condition.id] = reason;
  }
  return reasons;
}

// One "Next: <stage>" card from GET .../stage's `next` array.
export function advanceCard(ctx, option) {
  const box = el("div", { className: "next-option" });
  box.append(el("p", { text: `Next: ${label(option.stage)}` }));
  if (option.ready) {
    if (ctx.canWrite) {
      const go = el("button", { text: `Move to ${label(option.stage)}` });
      go.addEventListener("click", async () => {
        go.disabled = true;
        try {
          await request(projectApi(ctx.project.id, "/stage/advance"), {
            method: "POST",
            body: JSON.stringify({ stage: option.stage }),
          });
          await ctx.refresh();
        } catch (error) {
          const recommended = error.status === 409 && Array.isArray(error.detail?.recommended) ? error.detail.recommended : [];
          if (recommended.length === 0) {
            toast(error.message);
            go.disabled = false;
            return;
          }
          const overrideReasons = await collectOverrideReasons(recommended);
          if (overrideReasons === null) {
            go.disabled = false;
            return;
          }
          try {
            await request(projectApi(ctx.project.id, "/stage/advance"), {
              method: "POST",
              body: JSON.stringify({ stage: option.stage, override_reasons: overrideReasons }),
            });
            await ctx.refresh();
          } catch (retryError) {
            toast(retryError.message);
          } finally {
            go.disabled = false;
          }
          return;
        }
        go.disabled = false;
      });
      box.append(go);
    } else {
      box.append(el("p", { className: "muted small", text: "Ready to move forward; an owner or co-author can do this." }));
    }
  } else {
    const gate = option.gate && (ctx.summary.gates || []).find((g) => g.code === option.gate);
    const roles = gate?.required_roles?.map(label).join(" or ");
    box.append(
      el("p", {
        className: "muted small",
        text: `Needs gate ${option.gate} (${GATE_NAMES[option.gate]}) approved by a person${
          roles ? `: ${roles}` : ""
        }. Status: ${label(option.gate_status)}.`,
      })
    );
  }
  return box;
}

export function errorCard(message, retry) {
  const card = el("div", { className: "empty-card" });
  card.append(el("h3", { text: "Couldn't load this" }), el("p", { text: message }));
  const button = el("button", { className: "quiet-button", text: "Retry" });
  button.addEventListener("click", retry);
  card.append(button);
  return card;
}

// "Explain with AI": a read-only explanation of the current stage from POST .../stage/coach. The answer is advice
// with its model and prompt shown; nothing here approves a gate, advances the stage or verifies evidence.
export function aiCoachControl(ctx) {
  const box = el("div");
  const explanation = el("div", { attrs: { "aria-live": "polite" } });
  const ask = el("button", { className: "quiet-button", text: "Explain with AI" });
  ask.addEventListener("click", async () => {
    ask.disabled = true;
    try {
      const result = await request(projectApi(ctx.project.id, "/stage/coach"), { method: "POST", body: JSON.stringify({}) });
      explanation.replaceChildren(el("p", { text: result.explanation }),
        ...(result.actions || []).map((action) => el("p", { className: "muted small", text: `${action.condition_id}: ${action.text}` })),
        el("p", { className: "muted small", text: `AI-generated by ${result.model_id} (${result.prompt_version}). It explains only; it changes nothing.` }));
    } catch (error) {
      explanation.replaceChildren(el("p", { className: "form-error", attrs: { role: "alert" }, text: error.message }));
    } finally {
      ask.disabled = false;
    }
  });
  box.append(ask, explanation);
  return box;
}

// How much of the paper the project holds (X.76): a coloured label, what it means for the decision, the reason a
// PDF is missing, and the open-access copy to open when there is one. Shown wherever a person decides from a paper.
export function coverageBadge(coverage) {
  const summary = coverageSummary(coverage);
  const box = el("div", { className: "coverage" });
  box.append(el("span", { className: `coverage-badge coverage-${summary.tone}`, text: summary.text }));
  if (summary.advice) box.append(el("span", { className: "muted small", text: ` ${summary.advice}` }));
  if (summary.reason) box.append(el("span", { className: "muted small", text: ` (${summary.reason})` }));
  if (summary.link) {
    box.append(document.createTextNode(" "), el("a", { className: "small", text: "Open-access copy",
      attrs: { href: summary.link, target: "_blank", rel: "noopener noreferrer" } }));
  }
  return box;
}

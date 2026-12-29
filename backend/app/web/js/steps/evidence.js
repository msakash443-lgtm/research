import { el, emptyCard, label, saveOnce, toast } from "../dom.js";
import { request, projectApi } from "../api.js";
import { provenanceBadge } from "../provenance.js";
import { coverageBadge } from "./common.js";
import { aiCoachControl } from "./frame.js";
import { PAPERS_AS_COLUMNS, PAPERS_AS_ROWS, WATCH_LIMIT_MS, aiExtractionAction, aiExtractionPayload, autoExtractionAction, canVerify, cellStatusText, earlierExtractionText, extractionExclusionPayload, extractionState, manualExtractionAction, matrixNeedsWatching, normalizeOrientation, pollDelayMs, rememberedSchemaRef, startExtractionLabel, tableLayout } from "../evidenceTableLogic.js";
import { comparisonGroups, directionText, gapPrefill, saveGapPrefill, skippedText } from "../comparisonLogic.js";
import { buildManualExtractionPayload, manualExtractionError, submitManualExtraction, valueShape } from "../manualExtractionLogic.js";

function display(value) {
  if (value === null || value === undefined) return "Not reported";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function sourcePanel(panel, data, fieldText = "") {
  panel.replaceChildren(el("h2", { text: data.title }),
    ...(fieldText ? [el("p", { className: "small", text: fieldText })] : []),
    el("p", { className: "muted small", text: `Page ${data.page.join(", ")}${data.section ? ` · ${data.section}` : ""} · PDF ${data.sha256.slice(0, 12)}…` }));
  const passage = el("p", { className: "evidence-passage" });
  passage.append(document.createTextNode(data.text.slice(0, data.highlight_start)));
  passage.append(el("mark", { text: data.text.slice(data.highlight_start, data.highlight_end) }));
  passage.append(document.createTextNode(data.text.slice(data.highlight_end)));
  panel.append(passage);
}

// A superseded extraction, read-only: what it said and the quotes it rested on (X.299.1).
function earlierPanel(panel, paper, earlier, extraction) {
  panel.replaceChildren(el("h2", { text: paper.title }),
    el("p", { className: "small", text: `Earlier extraction: ${earlierExtractionText(earlier)}. It is history, not current evidence.` }));
  Object.entries(extraction.fields_json).forEach(([key, value]) => {
    panel.append(el("h3", { text: label(key) }), el("p", { text: display(value) }));
    const quote = extraction.evidence_spans[key]?.quote;
    if (quote) panel.append(el("blockquote", { text: quote }));
  });
}

function findingItem(finding, showSource) {
  const item = el("div", { className: "evidence-compare-cite" });
  item.append(el("strong", { text: finding.title }),
    el("span", { className: "muted small", text: ` · ${directionText(finding.direction)}${finding.page ? ` · page ${finding.page}` : ""}` }),
    el("blockquote", { text: finding.quote }));
  if (finding.source_text_url) {
    const view = el("button", { className: "quiet-button", text: "View source text" });
    view.addEventListener("click", () => showSource(finding.source_text_url));
    item.append(view);
  }
  return item;
}

function comparisonGroupCard(ctx, group, showSource) {
  const card = el("div", { className: "evidence-compare-group" });
  const head = el("div", { className: "evidence-compare-head" });
  head.append(el("strong", { className: `evidence-compare-kind evidence-compare-${group.tone}`, text: group.label }),
    el("span", { text: `${group.exposure} → ${group.outcome}` }));
  if (ctx.canWrite) {
    const gap = el("button", { className: "quiet-button", text: "Make this a gap" });
    gap.title = "Opens the gap form with a draft you must read and save yourself.";
    gap.addEventListener("click", () => {
      saveGapPrefill(sessionStorage, ctx.project.id, gapPrefill(group));
      ctx.navigate("gaps");
    });
    head.append(gap);
  }
  card.append(head);
  if (group.populationNote) card.append(el("p", { className: "muted small evidence-compare-cite", text: group.populationNote }));
  group.findings.forEach((finding) => card.append(findingItem(finding, showSource)));
  return card;
}

// Conflicts and agreements between human-verified findings (server: app/contradictions.py). A failure here is shown in
// the panel and never stops the evidence table from rendering.
async function comparisonPanel(ctx, base, selected, showSource) {
  const panel = el("div", { className: "panel" });
  panel.append(el("h2", { text: "Conflicts & agreements" }));
  let result;
  try {
    result = await request(`${base}/contradictions?schema_name=${encodeURIComponent(selected)}`);
  } catch (error) {
    panel.append(el("p", { className: "strategy-error", text: error.message, attrs: { role: "alert" } }));
    return panel;
  }
  const groups = comparisonGroups(result);
  if (!groups.length) panel.append(el("p", { className: "muted", text: "No conflicts or agreements found between verified key findings yet." }));
  groups.forEach((group) => panel.append(comparisonGroupCard(ctx, group, showSource)));
  const skipped = skippedText(result);
  if (skipped) panel.append(el("p", { className: "muted small", text: skipped }));
  return panel;
}

async function requestAutoExtraction(ctx, button, refresh, schemaName) {
  button.disabled = true;
  try {
    const result = await request(projectApi(ctx.project.id, "/extractions/ai/auto"), {
      method: "POST", body: JSON.stringify({ schema_name: schemaName }),
    });
    const counts = result.outcomes.reduce((map, item) => {
      map[item.status] = (map[item.status] || 0) + 1;
      return map;
    }, {});
    toast(`Automatic fetch/extraction requested: ${Object.entries(counts).map(([key, value]) => `${key} ${value}`).join(", ") || "no final included papers"}.`);
    await refresh();
  } catch (error) {
    toast(error.message);
    button.disabled = false;
  }
}

async function requestExtraction(ctx, paper, button, schemaName, refresh) {
  button.disabled = true;
  try {
    const queued = await request(projectApi(ctx.project.id, "/extractions/ai"), {
      method: "POST",
      body: JSON.stringify(aiExtractionPayload(paper.source_id, schemaName)),
    });
    toast(`Extraction requested for ${paper.title}. Task ${queued.status}.`);
    await refresh(); // the render starts polling while a task is queued or running
  } catch (error) {
    toast(error.message);
    button.disabled = false;
  }
}

// Refresh on each task transition, retaining the original deadline across partial updates.
function watchMatrix(root, ctx, selected, marker, previous, startedAt = Date.now()) {
  setTimeout(async () => {
    if (!marker.isConnected) return;
    try {
      const matrix = await request(`${projectApi(ctx.project.id, "/evidence-matrix")}?schema_name=${encodeURIComponent(selected)}`);
      if (!marker.isConnected) return;
      const changed = matrix.papers.length !== previous.length || matrix.papers.some((paper, index) => {
        const old = previous[index];
        return paper.source_id !== old.source_id || paper.task_id !== old.task_id || paper.task_status !== old.task_status ||
          paper.task_error !== old.task_error || paper.extraction_id !== old.extraction_id;
      });
      if (changed && !root.dataset.manualSource && !Array.from(root.querySelectorAll?.('input[type="file"]') ?? []).some((input) => input.files.length)) {
        await render(root, ctx, { matrix, marker, selected, startedAt });
        return;
      }
    } catch (error) {
      toast(error.message);
      return;
    }
    if (Date.now() - startedAt >= WATCH_LIMIT_MS) {
      toast("An extraction is still running. Reopen the Evidence step to check again.");
      return;
    }
    watchMatrix(root, ctx, selected, marker, previous, startedAt);
  }, pollDelayMs(Date.now() - startedAt));
}

function exclusionDialog(ctx, root, paper) {
  const dialog = el("dialog", { attrs: { "aria-labelledby": "exclude-unextractable-title" } });
  const form = el("form", { attrs: { method: "dialog" } });
  const reason = el("textarea", { attrs: {
    name: "reason", required: "", maxlength: "2000", "aria-label": "Why this paper cannot be extracted",
    placeholder: "For example: PDF is image-only or the relevant data cannot be extracted reliably.",
  } });
  const error = el("p", { className: "form-error", attrs: { role: "alert" } });
  const cancel = el("button", { type: "button", className: "quiet-button", text: "Cancel" });
  const submit = el("button", { type: "submit", text: "Exclude paper" });
  cancel.addEventListener("click", () => dialog.close());
  form.append(
    el("h2", { text: "Exclude from the review", attrs: { id: "exclude-unextractable-title" } }),
    el("p", { text: "This records a full-text exclusion. The source and its extraction history stay in the audit record; it is not deleted." }),
    reason, error, el("div", { className: "dialog-actions", children: [cancel, submit] }),
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const note = reason.value.trim();
    if (!note) { error.textContent = "Explain why this paper cannot be extracted."; reason.focus(); return; }
    submit.disabled = true;
    try {
      await request(projectApi(ctx.project.id, "/screening/decisions"), {
        method: "POST", body: JSON.stringify(extractionExclusionPayload(paper.source_id, note)),
      });
      dialog.close();
      toast("Paper excluded at full-text screening. It remains in the audit record.");
      await render(root, ctx);
    } catch (cause) {
      error.textContent = cause.message;
      submit.disabled = false;
    }
  });
  dialog.addEventListener("close", () => dialog.remove());
  dialog.append(form);
  document.body.append(dialog);
  dialog.showModal();
}

export async function uploadFulltext(ctx, paper, file) {
  if (!file || (file.type && file.type !== "application/pdf")) {
    throw new Error("Choose a PDF file first.");
  }
  return request(projectApi(ctx.project.id, `/sources/${paper.source_id}/fulltext/upload`), {
    method: "POST",
    headers: { "Content-Type": "application/pdf" },
    body: await file.arrayBuffer(),
  });
}

function manualField(field) {
  const row = el("fieldset", { className: "manual-extraction-field" });
  row.append(el("legend", { text: `${label(field.key)}${field.critical ? " (critical)" : ""}` }),
    el("p", { className: "muted small", text: `${field.description} · ${valueShape(field)}` }));
  const notReported = el("input", { attrs: { type: "checkbox", name: `${field.key}-not-reported` } });
  const value = el(field.type === "string" ? "textarea" : field.type === "integer" || field.type === "number" ? "input" : "textarea", {
    attrs: { name: `${field.key}-value`, "aria-label": `${field.key} value`, placeholder: field.type === "list" || field.type === "object" ? valueShape(field) : "Value from the stored PDF" },
  });
  if (field.type === "integer" || field.type === "number") value.type = "number";
  const quote = el("textarea", { attrs: { name: `${field.key}-quote`, "aria-label": `${field.key} supporting quote`, placeholder: "Exact quote from the stored PDF" } });
  const page = el("input", { attrs: { name: `${field.key}-page`, "aria-label": `${field.key} page number`, placeholder: "Page number" } });
  const section = el("input", { attrs: { name: `${field.key}-section`, "aria-label": `${field.key} section`, placeholder: "Or section" } });
  const evidence = el("div", { className: "form-grid" });
  evidence.append(el("label", { children: [document.createTextNode("Exact supporting PDF quote"), quote] }),
    el("label", { children: [document.createTextNode("Page number"), page] }),
    el("label", { children: [document.createTextNode("Section"), section] }));
  const toggle = () => {
    const disabled = notReported.checked;
    [value, quote, page, section].forEach((input) => { input.disabled = disabled; });
  };
  notReported.addEventListener("change", toggle);
  row.append(el("label", { className: "check-row", children: [notReported, document.createTextNode(" Not reported in this paper")] }),
    el("label", { children: [document.createTextNode("Value"), value] }), evidence);
  return row;
}

function manualExtractionForm(ctx, root, paper, schema) {
  const card = el("section", { className: "panel manual-extraction" });
  const form = el("form");
  const error = el("p", { className: "form-error", attrs: { role: "alert", hidden: "hidden" } });
  form.append(el("h3", { text: `Enter extraction manually: ${paper.title}` }),
    el("p", { className: "muted", text: "Enter only what the stored PDF reports. Every reported field needs its exact PDF quote and a page number or section. This creates an unverified extraction for human review." }),
    el("p", { className: "muted small", text: `Schema: ${schema.label} (${schema.schema_version})` }));
  schema.fields.forEach((field) => form.append(manualField(field)));
  const cancel = el("button", { type: "button", className: "quiet-button", text: "Cancel" });
  cancel.addEventListener("click", () => { delete root.dataset.manualSource; render(root, ctx).catch((cause) => toast(cause.message)); });
  form.append(error, el("div", { className: "source-actions", children: [
    el("button", { type: "submit", text: "Save unverified extraction" }), cancel,
  ] }));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    saveOnce(form, async () => {
      error.hidden = true;
      try {
        const fields = schema.fields.map((field) => ({
          field,
          notReported: form.elements[`${field.key}-not-reported`].checked,
          value: form.elements[`${field.key}-value`].value,
          quote: form.elements[`${field.key}-quote`].value,
          page: form.elements[`${field.key}-page`].value,
          section: form.elements[`${field.key}-section`].value,
        }));
        const payload = buildManualExtractionPayload({ sourceId: paper.source_id, schemaName: schema.ref, fields });
        await submitManualExtraction(request, projectApi(ctx.project.id, "/extractions"), payload);
        delete root.dataset.manualSource;
        toast("Manual extraction saved. It still needs human verification.");
        await render(root, ctx);
      } catch (cause) {
        error.textContent = manualExtractionError(cause);
        error.hidden = false;
      }
    });
  });
  card.append(form);
  return card;
}

function stageGuidance(ctx) {
  const panel = el("section", { className: "panel evidence-guidance" });
  const coachControl = aiCoachControl(ctx);
  panel.append(el("h2", { text: "How to proceed" }),
    el("p", { className: "muted", text: "These suggestions come from the project's current stage and exit conditions. They explain the next action; only an authorized person can approve gates or verify evidence." }),
    coachControl);
  const suggestions = ctx.summary.stage?.suggestions || [];
  if (!suggestions.length) {
    panel.append(el("p", { text: "No stage-level blocker is reported. Complete the evidence checks above, then open Verify extraction when a paper has an unverified extraction." }));
    return panel;
  }
  const list = el("ul", { className: "check-list" });
  suggestions.slice(0, 4).forEach((suggestion) => {
    const item = el("li");
    item.append(el("strong", { text: suggestion.message }));
    if (suggestion.meaning) item.append(el("p", { className: "muted small", text: suggestion.meaning }));
    if (suggestion.step) {
      const go = el("button", { className: "quiet-button", text: `Go to ${suggestion.step}` });
      go.addEventListener("click", () => ctx.navigate(suggestion.step));
      item.append(go);
    }
    list.append(item);
  });
  panel.append(list);
  return panel;
}

async function render(root, ctx, poll = null) {
  const base = projectApi(ctx.project.id, "/evidence-matrix");
  const schemas = await request(projectApi(ctx.project.id, "/extraction-schemas"));
  const selected = rememberedSchemaRef(root.dataset, ctx.project.id, [...schemas.built_in, ...schemas.project]);
  const orientation = normalizeOrientation(root.dataset.orientation);
  if (poll && selected !== poll.selected) return;
  const matrix = poll?.matrix ?? await request(`${base}?schema_name=${encodeURIComponent(selected)}`);
  const includedSourceIds = ctx.canWrite
    ? new Set((await request(projectApi(ctx.project.id, "/extractions/verification-queue"))).map((item) => item.source_id))
    : new Set();
  const manualSource = root.dataset.manualSource;
  const manualPaper = matrix.papers.find((paper) => paper.source_id === manualSource);
  const manualSchema = manualPaper
    ? await request(projectApi(ctx.project.id, `/extraction-schemas/${encodeURIComponent(selected)}`))
    : null;
  const heading = el("div", { className: "panel" });
  heading.append(el("h2", { text: "Evidence table" }),
    el("p", { className: "muted", text: "One extraction per paper for the selected schema version. Checked means a person verified it; matched means the quote was checked against the stored PDF but awaits human review. A newer extraction replaces an older one, even a verified one; older ones stay under Earlier extractions." }));
  const controls = el("div", { className: "evidence-controls" });
  const select = el("select", { attrs: { "aria-label": "Extraction schema" } });
  [...schemas.built_in, ...schemas.project].forEach((schema) => {
    const option = el("option", { text: `${schema.label} (${schema.schema_version})`, attrs: { value: schema.ref } });
    option.selected = schema.ref === selected;
    select.append(option);
  });
  select.addEventListener("change", () => {
    root.dataset.schemaName = select.value;
    root.dataset.schemaProject = ctx.project.id;
    render(root, ctx).catch((error) => toast(error.message));
  });
  controls.append(select);
  const flip = el("button", { className: "quiet-button", text: orientation === PAPERS_AS_ROWS ? "Show papers as columns" : "Show papers as rows" });
  flip.addEventListener("click", () => {
    root.dataset.orientation = orientation === PAPERS_AS_ROWS ? PAPERS_AS_COLUMNS : PAPERS_AS_ROWS;
    render(root, ctx).catch((error) => toast(error.message));
  });
  controls.append(flip);
  const automatic = autoExtractionAction(ctx.canWrite);
  if (automatic) {
    const autoButton = el("button", { className: "quiet-button", text: "Fetch OA PDFs and extract included papers" });
    autoButton.title = automatic.message;
    autoButton.addEventListener("click", () => requestAutoExtraction(ctx, autoButton, () => render(root, ctx), selected));
    controls.append(autoButton);
  }
  for (const [extension, label] of [["csv", "Download CSV"], ["xlsx", "Download Excel"]]) {
    controls.append(el("a", { text: label, className: "button quiet-button",
      href: `${base}/export.${extension}?schema_name=${encodeURIComponent(selected)}` }));
  }
  if (poll && (!poll.marker.isConnected || root.dataset.manualSource)) return;
  heading.append(controls);
  root.replaceChildren(heading);
  root.append(stageGuidance(ctx));
  if (manualPaper && manualSchema) root.append(manualExtractionForm(ctx, root, manualPaper, manualSchema));
  if (!matrix.papers.length) {
    root.append(emptyCard("No papers are ready for this schema", "Final-included papers appear here. For each paper, store its PDF, run extraction with the selected schema, then verify the extraction in the Verify extraction step."));
    return;
  }
  const workspace = el("div", { className: "evidence-workspace" });
  const scroll = el("div", { className: "evidence-scroll" });
  const table = el("table", { className: "versions-table evidence-table" });
  const layout = tableLayout(matrix, orientation);
  const headerLabel = (item) => item.field
    ? el("th", { text: `${label(item.field.key)}${item.field.critical ? " *" : ""}`, attrs: { title: item.field.description } })
    : el("th", { text: item.paper.title });
  const header = el("tr");
  header.append(el("th", { text: orientation === PAPERS_AS_COLUMNS ? "Field" : "Paper" }));
  layout.headers.forEach((item) => header.append(headerLabel(item)));
  table.append(header);
  const panel = el("aside", { className: "panel evidence-source", attrs: { "aria-live": "polite", tabindex: "-1" } });
  panel.append(el("h2", { text: "Source text" }), el("p", { text: "Select a populated cell to inspect its quote in the stored PDF text." }));
  const paperHead = (paper) => {
    const title = el("td");
    const state = extractionState(paper);
    const stateClass = state.tone ? `status-chip status-chip-${state.tone}` : "status-chip";
    title.append(el("strong", { text: paper.title }), coverageBadge(paper.coverage), el("p", { className: stateClass, text: state.text }));
    if (!paper.extraction_id && paper.task_status === "failed" && paper.task_error) {
      title.append(el("p", { className: "form-error", attrs: { role: "alert" }, text: paper.task_error }));
    }
    if (paper.earlier_extractions?.length) {
      const earlierList = el("details");
      earlierList.append(el("summary", { text: `Earlier extractions (${paper.earlier_extractions.length})` }));
      paper.earlier_extractions.forEach((earlier) => {
        const view = el("button", { className: "quiet-button", text: earlierExtractionText(earlier) });
        view.addEventListener("click", () => showEarlier(paper, earlier));
        earlierList.append(view);
      });
      title.append(earlierList);
    }
    if (canVerify(paper)) {
      const verify = el("button", { className: "quiet-button", text: "Verify extraction" });
      verify.addEventListener("click", () => {
        root.dataset.sourceId = paper.source_id;
        root.dataset.reviewExtraction = paper.extraction_id;
        root.dataset.reviewProject = ctx.project.id;
        root.dataset.reviewSchema = selected;
        ctx.navigate("verification");
      });
      title.append(verify);
    }
    const action = aiExtractionAction(paper, ctx.canWrite);
    if (action) {
      const uploadWrap = el("div", { className: "source-actions" });
      const file = el("input", { attrs: {
        type: "file", accept: "application/pdf", "aria-label": `PDF file to attach for ${paper.title}`,
      } });
      const upload = el("button", { className: "quiet-button", text: "Upload PDF" });
      upload.addEventListener("click", async () => {
        upload.disabled = true;
        try {
          await uploadFulltext(ctx, paper, file.files?.[0]);
          toast("PDF uploaded. AI extraction is now available.");
          await render(root, ctx);
        } catch (error) {
          toast(error.message);
          upload.disabled = false;
        }
      });
      if (!action.enabled) {
        uploadWrap.append(file, upload);
        title.append(uploadWrap);
      }
      const extract = el("button", { className: "quiet-button", text: startExtractionLabel(paper) });
      extract.disabled = !action.enabled;
      extract.title = action.message;
      if (action.enabled) {
        extract.addEventListener("click", () => requestExtraction(ctx, paper, extract, selected, () => render(root, ctx)));
        title.append(extract);
      } else {
        title.append(extract, el("p", { className: "muted small", text: action.message }));
      }
    }
    const manualAction = manualExtractionAction(paper, ctx.canWrite, includedSourceIds);
    if (manualAction) {
      const manual = el("button", { className: "quiet-button", text: "Enter extraction manually" });
      manual.title = manualAction.message;
      manual.addEventListener("click", () => {
        root.dataset.manualSource = paper.source_id;
        render(root, ctx).catch((error) => toast(error.message));
      });
      title.append(manual);
    }
    if (ctx.canWrite) {
      const exclude = el("button", { className: "quiet-button", text: "Exclude paper…" });
      exclude.title = "Record a full-text exclusion when this paper cannot be extracted reliably.";
      exclude.addEventListener("click", () => exclusionDialog(ctx, root, paper));
      title.append(exclude);
    }
    if (paper.extracted_by === "ai") title.append(provenanceBadge({ producer: "AI extraction", model: paper.model_id,
      promptVersion: paper.prompt_version, date: paper.created_at,
      approval: { text: paper.verified_by_human ? "Verified by person" : "Not verified", state: paper.verified_by_human ? "approved" : "pending" } }));
    return title;
  };
  for (const item of layout.rows) {
    const row = el("tr");
    if (item.head.paper) row.append(paperHead(item.head.paper));
    else {
      const head = el("td");
      head.append(el("strong", { text: `${label(item.head.field.key)}${item.head.field.critical ? " *" : ""}` }),
        el("p", { className: "muted small", text: item.head.field.description }));
      row.append(head);
    }
    for (const { field, cell } of item.cells) {
      const td = el("td");
      if (cell.source_text_url) {
        const button = el("button", { className: "evidence-cell", text: display(cell.value), attrs: { "aria-pressed": "false" } });
        button.append(el("small", { text: cellStatusText(cell.status) }));
        button.addEventListener("click", () => showSource(cell.source_text_url, button, `Field: ${label(field.key)}`));
        td.append(button);
      } else td.append(el("span", { className: "muted", text: cell.status === "not_extracted" ? "Not extracted" : "Not reported" }));
      const origin = el("p", { className: "muted small" });
      origin.append(cell.original_url
        ? el("a", { text: "Original paper", attrs: { href: cell.original_url, target: "_blank", rel: "noopener noreferrer" } })
        : document.createTextNode("No DOI or URL on record"));
      td.append(origin);
      row.append(td);
    }
    table.append(row);
  }
  scroll.append(table);
  workspace.append(scroll, panel);
  // The one place a quote is shown: the clicked cell stays marked, the panel is scrolled into view and takes focus
  // (so a keyboard or screen-reader user lands on the quote), and it names the field and paper it belongs to.
  let selectedCell = null;
  let panelRequest = 0; // a slow answer to an earlier click must not replace what was opened after it
  const showInPanel = async (url, draw, cellButton = null) => {
    if (selectedCell) { selectedCell.className = "evidence-cell"; selectedCell.setAttribute("aria-pressed", "false"); }
    selectedCell = cellButton;
    if (cellButton) { cellButton.className = "evidence-cell evidence-cell-selected"; cellButton.setAttribute("aria-pressed", "true"); }
    const current = ++panelRequest;
    panel.replaceChildren(el("p", { text: "Loading source text…" }));
    panel.scrollIntoView?.({ block: "nearest" });
    panel.focus?.({ preventScroll: true });
    try {
      const data = await request(url);
      if (current === panelRequest) draw(data);
    } catch (error) {
      if (current === panelRequest) panel.replaceChildren(el("p", { text: error.message }));
    }
  };
  const showSource = (url, cellButton = null, fieldText = "") => showInPanel(url, (data) => sourcePanel(panel, data, fieldText), cellButton);
  const showEarlier = (paper, earlier) => showInPanel(projectApi(ctx.project.id, `/extractions/${earlier.extraction_id}`),
    (extraction) => earlierPanel(panel, paper, earlier, extraction));
  root.append(workspace, el("p", { className: "muted small", text: "* Critical field. Export includes values, review status, quotes, pages and sections." }));
  root.append(await comparisonPanel(ctx, base, selected, showSource));
  if (heading.isConnected && matrixNeedsWatching(matrix.papers)) {
    if (poll && Date.now() - poll.startedAt >= WATCH_LIMIT_MS) toast("A task is still running. Reopen Evidence to check again.");
    else watchMatrix(root, ctx, selected, heading, matrix.papers, poll?.startedAt);
  }
}

export default { render };

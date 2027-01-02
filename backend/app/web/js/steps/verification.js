import { el, emptyCard, formatDate, toast } from "../dom.js";
import { request, projectApi } from "../api.js";
import { provenanceBadge } from "../provenance.js";
import { coverageBadge } from "./common.js";
import { suggestionPanel } from "../suggestion.js";

function show(value) {
  if (value === null || value === undefined) return "Not reported in this paper";
  return typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
}

async function renderReview(root, ctx, item) {
  const base = projectApi(ctx.project.id, `/extractions/${item.extraction_id}`);
  const extraction = await request(base);
  const schemaName = extraction.schema_version.slice(0, extraction.schema_version.lastIndexOf("@"));
  const schemaPath = schemaName.startsWith("project:") ? schemaName.slice("project:".length) : schemaName;
  const schema = await request(projectApi(ctx.project.id, `/extraction-schemas/${encodeURIComponent(schemaPath)}`));
  const work = el("div", { className: "evidence-workspace" });
  const documentPane = el("section", { className: "panel" });
  documentPane.append(el("h2", { text: `Stored PDF · ${item.title}` }),
    el("p", { className: "muted small", text: "Use the original PDF to check each value and its quoted page or section." }));
  if (item.pdf_sha256) documentPane.append(el("iframe", { className: "verification-pdf", attrs: {
    src: `${base}/pdf?sha256=${item.pdf_sha256}`, title: `Stored PDF for ${item.title}`, loading: "lazy"
  } }));
  else documentPane.append(el("p", { text: "No PDF is stored for this paper. Attach one on the Evidence step before verifying." }));
  const fieldsPane = el("section", { className: "panel" });
  fieldsPane.append(el("h2", { text: "Extraction review" }), coverageBadge(item.coverage),
    el("p", { className: "muted small", text: `${extraction.schema_version} · ${extraction.verified_by_human ? "Verified by a person" : "Awaiting human verification"}` }));
  if (!extraction.verified_by_human && extraction.verified_at) fieldsPane.append(el("p", { className: "muted small",
    text: `The review on ${formatDate(extraction.verified_at)} covered a PDF that was withdrawn or replaced, so it no longer counts.` }));
  if (extraction.extracted_by === "ai") fieldsPane.append(provenanceBadge({
    producer: "AI extraction", model: extraction.model_id, promptVersion: extraction.prompt_version,
    date: extraction.created_at, approval: { text: extraction.verified_by_human ? "Verified by person" : "Pending", state: extraction.verified_by_human ? "approved" : "pending" }
  }));
  const checks = [];
  for (const field of schema.fields) {
    const card = el("div", { className: "verification-field" });
    card.append(el("h3", { text: `${field.key}${field.critical ? " *" : ""}` }),
      el("p", { className: "muted small", text: field.description }),
      el("pre", { text: show(extraction.fields_json[field.key]) }));
    const span = extraction.evidence_spans[field.key];
    if (span) {
      card.append(el("blockquote", { text: span.quote }), el("p", { className: "muted small",
        text: `Page ${span.page ?? "—"}${span.section ? ` · ${span.section}` : ""}` }));
      const cited = span.cited_by_model;
      if (cited) card.append(el("p", { className: "muted small",
        text: `The AI cited page ${cited.page ?? "—"}${cited.section ? ` · ${cited.section}` : ""}. The app corrected this: the quote is only on page ${span.page}.` }));
    }
    if (field.critical && !extraction.verified_by_human) {
      const label = el("label", { className: "verification-check" });
      const input = el("input", { type: "checkbox", attrs: { value: field.key } });
      const notReported = extraction.fields_json[field.key] === null || extraction.fields_json[field.key] === undefined;
      input.dataset.notReported = notReported ? "true" : "false";
      label.append(input, document.createTextNode(notReported
        ? ` I searched the PDF and confirm ${field.key} is not reported in this paper`
        : ` I checked ${field.key} against the PDF`));
      card.append(label);
      checks.push(input);
    }
    fieldsPane.append(card);
  }
  if (item.pdf_sha256 && !extraction.verified_by_human && (ctx.canWrite || ctx.role === "supervisor")) {
    const verify = el("button", { text: "Verify critical fields" });
    verify.disabled = checks.length > 0;
    checks.forEach((check) => check.addEventListener("change", () => { verify.disabled = !checks.every((input) => input.checked); }));
    verify.addEventListener("click", async () => {
      verify.disabled = true;
      try {
        await request(`${base}/verify`, { method: "POST", body: JSON.stringify({
          pdf_sha256: item.pdf_sha256,
          confirmed_critical_fields: checks.map((input) => input.value),
          confirmed_not_reported_fields: checks.filter((input) => input.dataset.notReported === "true").map((input) => input.value)
        }) });
        toast("Extraction verified by you.");
        await render(root, ctx);
      } catch (error) { toast(error.message); verify.disabled = false; }
    });
    fieldsPane.append(verify);
  }
  if (extraction.extracted_by === "ai") {
    const suggestions = await suggestionPanel(ctx, {
      targetKind: "extraction", targetId: extraction.id,
      onChange: () => render(root, ctx),
    });
    fieldsPane.append(suggestions);
  }
  work.append(documentPane, fieldsPane);
  root.append(work);
}

async function render(root, ctx) {
  const targeted = root.dataset.reviewProject === ctx.project.id && root.dataset.reviewExtraction;
  const query = targeted ? `?schema_name=${encodeURIComponent(root.dataset.reviewSchema)}` : "";
  const items = await request(projectApi(ctx.project.id, `/extractions/verification-queue${query}`));
  const heading = el("div", { className: "panel" });
  heading.append(el("h2", { text: "Verify extraction" }),
    el("p", { text: "Check critical values, including sample size, measures and reported effects, against the stored PDF before G4 approval." }));
  root.replaceChildren(heading);
  if (targeted) {
    const all = el("button", { className: "quiet-button", text: "Show current verification queue" });
    all.addEventListener("click", () => {
      delete root.dataset.reviewExtraction;
      render(root, ctx).catch((error) => toast(error.message));
    });
    heading.append(all);
    if (!items.some((item) => item.source_id === root.dataset.sourceId && item.extraction_id === targeted)) {
      root.append(emptyCard("Extraction changed", "Return to Evidence and select the current extraction for this schema."));
      return;
    }
  }
  if (!items.length) {
    root.append(emptyCard("No papers to verify", "Add included sources and their extractions before G4 approval."));
    return;
  }
  const select = el("select", { attrs: { "aria-label": "Paper to verify" } });
  for (const item of items) {
    if (targeted && !item.extraction_id) continue;
    const state = item.schema_stale ? "Old schema" : item.extraction_id ? item.verified_by_human ? "Verified" : "Needs review" : "Not extracted";
    select.append(el("option", { text: `${item.title} · ${state}`, attrs: { value: item.source_id } }));
  }
  const requested = root.dataset.sourceId;
  if (requested && items.some((item) => item.source_id === requested)) select.value = requested;
  const active = items.find((item) => item.source_id === select.value) || items[0];
  const picker = el("div", { className: "panel" });
  picker.append(el("label", { text: "Paper " }), select);
  root.append(picker);
  select.addEventListener("change", () => {
    root.dataset.sourceId = select.value;
    if (targeted) root.dataset.reviewExtraction = items.find((item) => item.source_id === select.value)?.extraction_id || "";
    render(root, ctx).catch((error) => toast(error.message));
  });
  if (active.schema_stale) root.append(emptyCard("Schema changed", "Create a new extraction with the current schema before verification."));
  else if (!active.extraction_id) root.append(emptyCard("No extraction", "Extract this paper before verification."));
  else await renderReview(root, ctx, active);
}

export default { render };

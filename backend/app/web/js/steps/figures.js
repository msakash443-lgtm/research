// Research figures (M8.10, wireframe M8.9): upload a document, read what was extracted, ask for a figure, decide on the
// proposal, export the accepted version. Request building and wording are in figuresLogic.js; the server decides
// what each person may do. A proposal becomes a figure only through a person's action in the shared suggestion panel.
import { confirmAction, el, formatDate, label, toast } from "../dom.js";
import { request, projectApi } from "../api.js";
import { actorName, provenanceBadge } from "../provenance.js";
import { suggestionPanel } from "../suggestion.js";
import { renderFrame } from "./frame.js";
import {
  FIGURE_KINDS, addEdge, addNode, changeLines, checkLines, checkRequest, classifyRequest, correctRequest, emptySpec, errorText,
  exportBlocker, figureAlt, findingText, generateRequest, hasErrors, linkText, parseQuotes, passageGroups, quotesText,
  removeNode, saveVersionRequest, taskFailure, taskWaiting, taskWaitingText, uploadProblem, uploadRequest, withdrawRequest,
} from "../figuresLogic.js";

const POLL_MS = 3000;

const send = (ctx, { path, options }) => request(projectApi(ctx.project.id, path), options);
const alertText = (text) => el("p", { className: "figure-failed", text, attrs: { role: "alert" } });
const note = (text) => el("p", { className: "muted small", text });

// A button that runs one action at a time and says why it was refused.
function actionButton(text, action, { quiet = true, disabled = "" } = {}) {
  const node = el("button", { type: "button", className: quiet ? "quiet-button" : "", text, attrs: disabled ? { disabled: "disabled", title: disabled } : {} });
  node.addEventListener("click", async () => {
    node.disabled = true;
    try {
      await action();
    } catch (error) {
      toast(errorText(error));
    } finally {
      node.disabled = Boolean(disabled);
    }
  });
  return node;
}

function select(name, options, value) {
  const node = el("select", { attrs: { "aria-label": name } });
  node.append(...options.map(([id, text]) => el("option", { text, attrs: { value: id } })));
  if (value !== undefined) node.value = value;
  return node;
}

// `chosen` names the document and figure on screen; without it, the newest of each is shown.
async function render(root, ctx, chosen = {}) {
  const [documents, figures] = await Promise.all([
    request(projectApi(ctx.project.id, "/uploaded-documents")),
    request(projectApi(ctx.project.id, "/figures")),
  ]);
  if (!root.isConnected) return;
  const figure = figures.find((item) => item.id === chosen.figureId);
  const document_ = documents.find((item) => item.id === (figure?.uploaded_document_id ?? chosen.documentId))
    || [...documents].reverse().find((item) => !item.withdrawn_at) || documents.at(-1) || null;
  const ofDocument = document_ ? figures.filter((item) => item.uploaded_document_id === document_.id).reverse() : [];
  const reload = (next) => render(root, ctx, { documentId: document_?.id, figureId: figure?.id, ...next });

  const work = [uploadPanel(ctx, documents, document_, reload)];
  if (document_) {
    work.push(extractedPanel(ctx, document_), generatePanel(ctx, document_, reload));
    const shown = figure || ofDocument[0];
    if (shown) work.push(figurePanel(ctx, document_, ofDocument, shown, reload));
  }
  renderFrame(root, ctx, { stepId: "figures", work });
}

function panel(title, ...children) {
  return el("section", { className: "panel", children: [el("h2", { text: title }), ...children] });
}

// 1 · Upload
function uploadPanel(ctx, documents, document_, reload) {
  const box = panel("1 · Research document", note("Your own manuscript or proposal, as PDF or DOCX. Stored files are never replaced."));
  if (documents.length) {
    const picker = select("Document", [...documents].reverse().map((item) =>
      [item.id, `${item.filename} · ${formatDate(item.created_at)}${item.withdrawn_at ? " · withdrawn" : ""}`]), document_.id);
    picker.addEventListener("change", () => reload({ documentId: picker.value, figureId: null }).catch((error) => toast(error.message)));
    box.append(el("label", { children: [el("span", { text: "Document" }), picker] }));
  }
  if (document_) box.append(...documentFacts(ctx, document_, reload));
  if (!ctx.canWrite) {
    if (!documents.length) box.append(note("No document yet. The owner or a co-author can upload one."));
    return box;
  }

  const file = el("input", { attrs: { type: "file", accept: ".pdf,.docx", "aria-label": "PDF or DOCX file" } });
  const answer = (value, text) => {
    const input = el("input", { attrs: { type: "radio", name: "participant-data", value } });
    return el("label", { children: [input, el("span", { text })] });
  };
  const question = el("fieldset", { className: "figure-answer", children: [
    el("legend", { text: "Does it contain participant data?" }), answer("yes", "Yes, use only the local AI model"), answer("no", "No"),
  ] });
  const problem = el("div");
  const upload = actionButton("Upload document", async () => {
    const chosen = question.querySelector("input:checked")?.value;
    const refused = uploadProblem(file.files[0], chosen);
    problem.replaceChildren(...(refused ? [alertText(refused)] : []));
    if (refused) return;
    try {
      const saved = await send(ctx, uploadRequest(file.files[0], chosen));
      toast("Document uploaded.");
      await reload({ documentId: saved.id, figureId: null });
    } catch (error) {
      problem.replaceChildren(alertText(errorText(error)));
    }
  }, { quiet: false });
  box.append(el("details", {
    attrs: documents.length ? {} : { open: "" },
    children: [el("summary", { text: documents.length ? "Upload another document" : "Upload a document" }), file, question, upload, problem],
  }));
  return box;
}

function documentFacts(ctx, document_, reload) {
  const contains = document_.contains_participant_data;
  const said = contains === null ? "Nobody has said whether it contains participant data, so only the local AI model may read it."
    : contains ? "Contains participant data: only the local AI model may read it." : "Marked as free of participant data.";
  const facts = [note(`${said}${document_.withdrawn_at ? " Withdrawn: it can't be used for new figures." : ""}`)];
  if (!ctx.canWrite || document_.withdrawn_at) return facts;
  const classify = (value, text) => actionButton(text, async () => {
    await send(ctx, classifyRequest(document_.id, value));
    await reload();
  });
  facts.push(el("div", { className: "figure-actions", children: [
    ...(contains !== true ? [classify(true, "It contains participant data")] : []),
    ...(contains !== false ? [classify(false, "It has no participant data")] : []),
    withdrawButton(ctx, document_, reload),
  ] }));
  return facts;
}

function withdrawButton(ctx, document_, reload) {
  return actionButton("Exclude this document", async () => {
    const ok = await confirmAction("Exclude this document?", `${document_.filename} will not be used for new figures, and figures drawn from it can't be checked or exported. The file and its history are kept. This can't be undone.`, "Exclude");
    if (!ok) return;
    await send(ctx, withdrawRequest(document_.id));
    await reload();
  });
}

// 2 · Extracted content
function extractedPanel(ctx, document_) {
  const body = el("div", { className: "figure-passages", children: [note("Loading…")] });
  if (document_.withdrawn_at) {
    body.replaceChildren(note("This document is withdrawn."));
  } else {
    request(projectApi(ctx.project.id, `/uploaded-documents/${document_.id}/content`)).then((content) => {
      const groups = passageGroups(content);
      body.replaceChildren(...groups.map((group) => el("details", { children: [
        el("summary", { text: `${group.label} · ${group.passages.length} ${group.passages.length === 1 ? "passage" : "passages"}` }),
        ...group.passages.flatMap((passage) => [
          ...(passage.title ? [el("strong", { className: "small", text: `${passage.title}${passage.page ? ` · page ${passage.page}` : ""}` })] : []),
          el("p", { className: "small", text: passage.text }),
        ]),
      ] })));
    }).catch((error) => body.replaceChildren(alertText(errorText(error))));
  }
  return panel("2 · Extracted content", note("The text read from the document. The AI sees it as data, never as instructions."), body);
}

// 3 · Generate
function generatePanel(ctx, document_, reload) {
  const kind = select("Figure type", Object.entries(FIGURE_KINDS).map(([value, item]) => [value, item.label]));
  const reason = !ctx.canWrite ? "Read only for your role."
    : ctx.project.ai_involvement === "off" ? "AI is off for this project."
      : document_.withdrawn_at ? "This document is withdrawn." : "";
  const problem = el("div");
  const ask = actionButton("Generate suggestion", async () => {
    problem.replaceChildren();
    try {
      const queued = await send(ctx, generateRequest(document_.id, kind.value));
      toast("Figure requested.");
      await reload({ figureId: queued.figure_id });
    } catch (error) {
      problem.replaceChildren(alertText(errorText(error)));
    }
  }, { quiet: false, disabled: reason });
  return panel("3 · Generate a figure proposal",
    el("label", { children: [el("span", { text: "Figure type" }), kind] }),
    el("div", { className: "figure-actions", children: [ask, ...(reason ? [note(reason)] : [])] }),
    problem,
    note("The AI proposes elements and links, each with quotes from the document. Nothing becomes a figure until a person accepts it."));
}

// 4 · Review, and 5 · Export. Reloads itself while an AI request for this figure is under way.
function figurePanel(ctx, document_, figures, shown, reload) {
  const picker = select("Figure", figures.map((item) => [item.id, `${item.title} · ${formatDate(item.created_at)}`]), shown.id);
  picker.addEventListener("change", () => reload({ figureId: picker.value }).catch((error) => toast(error.message)));
  const body = el("div", { attrs: { "aria-live": "polite" }, children: [note("Loading…")] });
  const box = panel("4 · Review suggestion", el("label", { children: [el("span", { text: "Figure" }), picker] }), body);

  let drawn = 0;
  const draw = async () => {
    const turn = ++drawn;
    let detail;
    try {
      detail = await request(projectApi(ctx.project.id, `/figures/${shown.id}`));
      const parts = [...taskParts(ctx, document_, detail, draw, reload), await proposals(ctx, detail, draw), ...versionParts(ctx, document_, detail, draw)];
      if (turn === drawn) body.replaceChildren(...parts);
    } catch (error) {
      if (turn === drawn) body.replaceChildren(alertText(errorText(error)));
      return;
    }
    if (turn === drawn && taskWaiting(detail.task)) watch(detail.task);
  };
  const watch = (task) => window.setTimeout(async () => {
    const turn = drawn;
    if (!body.isConnected) return;
    let next = task;
    try {
      next = (await request(projectApi(ctx.project.id, `/figures/${shown.id}`))).task;
    } catch {
      // The server is unreachable for the moment; ask again.
    }
    if (!body.isConnected || turn !== drawn) return;
    const editing = [...body.querySelectorAll(".figure-editor")].some((node) => !node.closest("[hidden]"));
    if (next.status === task.status || editing) watch(task);
    else await draw();
  }, POLL_MS);
  draw();
  return box;
}

function taskParts(ctx, document_, detail, draw, reload) {
  if (taskWaiting(detail.task)) return [el("p", { className: "small", text: taskWaitingText(detail.task) })];
  const failure = taskFailure(detail.task);
  const parts = failure ? [alertText(failure)] : [];
  if (!ctx.canWrite || document_.withdrawn_at) return parts;
  const actions = [];
  if (failure && detail.task.action === "generate") {
    actions.push(
      actionButton("Retry", async () => {
        const queued = await send(ctx, generateRequest(document_.id, detail.kind));
        await reload({ figureId: queued.figure_id });
      }),
      withdrawButton(ctx, document_, reload),
    );
  }
  if (failure && !detail.versions.length) {
    const manual = editorToggle("Enter the figure manually", () => specEditor(detail.kind, emptySpec(), "Save figure", async (spec) => {
      await send(ctx, saveVersionRequest(detail.id, spec));
      await draw();
    }));
    actions.unshift(manual.button);
    parts.push(el("div", { className: "figure-actions", children: actions }), manual.holder);
  } else if (actions.length) {
    parts.push(el("div", { className: "figure-actions", children: actions }));
  }
  return parts;
}

function preview(ctx, path, spec, onFail) {
  const box = el("div", { className: "figure-preview" });
  const source = projectApi(ctx.project.id, path);
  const image = el("img", { attrs: { src: source, alt: figureAlt(spec) } });
  let tries = 0;
  // An <img> does not say why it failed, so the drawing is asked for again to read the reason. If that works (the first
  // drawing after a server start can time out), it is shown.
  image.addEventListener("error", async () => {
    tries += 1;
    let why = "The figure could not be drawn.";
    try {
      await request(source);
      if (tries === 1) {
        image.src = `${source}?retry=1`;
        return;
      }
    } catch (error) {
      why = errorText(error);
    }
    box.replaceChildren(alertText(why));
    onFail?.();
  });
  box.append(image);
  return box;
}

function findingsList(findings, spec) {
  if (!findings.length) return note("Every quote was found in the document, and the elements connect correctly.");
  return el("ul", { className: "figure-findings", children: findings.map((finding) =>
    el("li", { className: `small finding-${finding.severity}`, text: `${label(finding.severity)} · ${findingText(finding, spec)}` })) });
}

function evidenceList(spec) {
  const row = (name, evidence) => el("li", { className: "small", children: [
    el("strong", { text: name }),
    ...(evidence.length ? evidence.map((item) => el("blockquote", { text: `“${item.quote}”${item.section ? ` (${item.section})` : ""}` })) : [" · no quote"]),
  ] });
  return el("details", { children: [
    el("summary", { text: "Elements, links and their quotes" }),
    el("ul", { children: [
      ...spec.nodes.map((node) => row(`${node.label} · ${label(node.role)}`, node.evidence)),
      ...spec.edges.map((edge) => row(`${linkText(spec, edge)} · ${label(edge.kind)}`, edge.evidence)),
    ] }),
  ] });
}

// The shared panel, with the drawing and its findings in place of the proposal's raw data.
function proposals(ctx, detail, draw) {
  return suggestionPanel(ctx, {
    targetKind: "figure",
    targetId: detail.id,
    onChange: draw,
    describe(suggestion) {
      const holder = el("div", { children: [note("Loading the proposal…")] });
      const path = `/figures/${detail.id}/suggestions/${suggestion.id}`;
      const load = async () => {
        const proposal = await request(projectApi(ctx.project.id, path));
        const spec = proposal.proposed;
        if (suggestion.state !== "pending") {
          holder.replaceChildren(evidenceList(spec));
          return;
        }
        const findings = el("div", { children: [note("Checking the quotes…")] });
        const changes = changeLines(proposal);
        holder.replaceChildren(
          ...(proposal.base_number ? [note(`${proposal.action === "edit" ? "Changes" : "Corrects"} version ${proposal.base_number}.`)] : []),
          preview(ctx, `${path}/preview.svg`, spec),
          ...(changes.length ? [el("ul", { children: changes.map((text) => el("li", { className: "small", text })) })] : []),
          el("h4", { text: "Findings" }), findings, evidenceList(spec),
        );
        try {
          findings.replaceChildren(findingsList(await request(projectApi(ctx.project.id, `${path}/check`)), spec));
        } catch (error) {
          findings.replaceChildren(alertText(errorText(error)));
        }
      };
      load().catch((error) => holder.replaceChildren(alertText(errorText(error))));
      return [holder];
    },
    editBox: (suggestion, accept) => [specEditor(detail.kind, JSON.parse(suggestion.content), "Save my changes and accept", (spec) => accept(JSON.stringify(spec)))],
  });
}

function versionParts(ctx, document_, detail, draw) {
  if (!detail.versions.length) {
    return [el("h3", { text: "Accepted figure" }), note("No accepted version yet. Export becomes available after a person accepts a proposal.")];
  }
  const holder = el("div");
  const newest = detail.versions.at(-1);
  const picker = select("Version", [...detail.versions].reverse().map((version) =>
    [String(version.number), `Version ${version.number} · ${formatDate(version.created_at)}${version === newest ? " · current" : ""}`]));
  const show = () => holder.replaceChildren(...versionView(ctx, document_, detail, detail.versions.find((version) => String(version.number) === picker.value), draw));
  picker.addEventListener("change", show);
  show();
  return [el("h3", { text: "Accepted figure" }), el("label", { children: [el("span", { text: "Version" }), picker] }), holder];
}

function versionProvenance(ctx, version) {
  const person = actorName(ctx, version.created_by);
  const when = formatDate(version.created_at);
  if (version.origin !== "ai_accepted") {
    return provenanceBadge({ producer: person, date: version.created_at, approval: { state: "approved", text: `Saved by ${person} on ${when}` } });
  }
  const badge = (producer) => provenanceBadge({
    producer, model: version.model_id, promptVersion: version.prompt_version, date: version.created_at,
    approval: { state: "approved", text: `Accepted by ${person} on ${when}` },
  });
  const holder = el("div", { children: [badge("AI proposal")] });
  // Whether the person changed the proposal before accepting it is part of who made this figure.
  request(projectApi(ctx.project.id, `/figures/${version.figure_id}/suggestions/${version.suggestion_id}`)).then(({ proposed }) => {
    const edited = JSON.stringify(proposed) !== JSON.stringify(version.spec_json);
    holder.replaceChildren(badge(edited ? `AI proposal, edited by ${person} before accepting` : "AI proposal, accepted unchanged"));
  }).catch(() => {});
  return holder;
}

function versionView(ctx, document_, detail, version, draw) {
  const spec = version.spec_json;
  const path = `/figures/${detail.id}/versions/${version.number}`;
  const checks = el("div", { children: [note("Checking the quotes…")] });
  const exportBox = el("div", { className: "figure-actions" });
  const state = { check: null, previewFailed: false };
  const aiReason = ctx.project.ai_involvement === "off" ? "AI is off for this project."
    : taskWaiting(detail.task) ? "Wait for the current request to finish." : "";

  const drawExport = () => {
    const blocker = exportBlocker(state.check, state.previewFailed);
    exportBox.replaceChildren(blocker
      ? el("button", { type: "button", text: "Export SVG", attrs: { disabled: "disabled", title: blocker } })
      : el("a", { className: "quiet-button", href: projectApi(ctx.project.id, `${path}/export.svg`), text: "Export SVG", attrs: { download: "" } }),
    ...(blocker ? [note(blocker)] : []));
  };
  const ask = (text, built, done) => actionButton(text, async () => {
    await send(ctx, built);
    toast(done);
    await draw();
  }, { disabled: aiReason });
  const load = async () => {
    const check = await request(projectApi(ctx.project.id, `${path}/check`));
    state.check = check;
    const lines = check.ai ? checkLines(check.ai, spec) : [];
    checks.replaceChildren(
      findingsList(check.deterministic, spec),
      ...(check.ai ? [
        el("h4", { text: "AI check" }),
        note(`${check.ai.model_id || "Model not recorded"} · ${check.ai.prompt_version || "prompt not recorded"} · ${formatDate(check.ai.created_at)}. Advice only: it changes nothing.`),
        ...(lines.length ? [el("ul", { children: lines.map((line) => el("li", { className: "small", text: line.text })) })] : []),
        ...(check.ai.reason ? [el("p", { className: "small", text: check.ai.reason })] : []),
      ] : []),
      ...(ctx.canWrite ? [el("div", { className: "figure-actions", children: [
        ask("Ask AI to check against the document", checkRequest(detail.id, version.number), "AI check requested."),
        ...(hasErrors(check.deterministic) ? [ask("Ask AI to correct the errors", correctRequest(detail.id, version.number), "Correction requested.")] : []),
      ] })] : []),
    );
    drawExport();
  };
  load().catch((error) => checks.replaceChildren(alertText(errorText(error))));
  drawExport();

  const edit = editorToggle("Edit this version", () => specEditor(detail.kind, structuredClone(spec), "Save as a new version", async (next) => {
    await send(ctx, saveVersionRequest(detail.id, next));
    toast("Saved as a new version.");
    await draw();
  }));
  return [
    preview(ctx, `${path}/preview.svg`, spec, () => { state.previewFailed = true; drawExport(); }),
    versionProvenance(ctx, version),
    el("h4", { text: "Findings" }), checks, evidenceList(spec),
    ...(ctx.canWrite && !document_.withdrawn_at ? [el("div", { className: "figure-actions", children: [edit.button] }), edit.holder] : []),
    el("h3", { text: "5 · Export" }), exportBox,
  ];
}

// A button that opens and closes an editor built on demand.
function editorToggle(text, build) {
  const holder = el("div");
  const button = el("button", { type: "button", className: "quiet-button", text, attrs: { "aria-expanded": "false" } });
  button.addEventListener("click", () => {
    const open = !holder.children.length;
    holder.replaceChildren(...(open ? [build()] : []));
    button.setAttribute("aria-expanded", String(open));
  });
  return { button, holder };
}

// Elements and links as form rows. `spec` is this editor's own copy; `save(spec)` rejects with the server's reason.
function specEditor(kind, spec, saveLabel, save) {
  const { roles, edgeKinds } = FIGURE_KINDS[kind];
  const rows = el("div", { className: "figure-editor" });
  const problem = el("div");
  const field = (text, control, className = "") => el("label", { className, children: [el("span", { text }), control] });
  const input = (value, maxlength, onInput) => {
    const node = el("input", { attrs: { type: "text", maxlength: String(maxlength) } });
    node.value = value;
    node.addEventListener("input", () => onInput(node.value));
    return node;
  };
  const choose = (name, options, item, key) => {
    const node = select(name, options, item[key]);
    node.addEventListener("change", () => { item[key] = node.value; });
    return node;
  };
  const quotes = (item) => {
    const node = el("textarea", { attrs: { rows: "2" } });
    node.value = quotesText(item.evidence);
    node.addEventListener("change", () => { item.evidence = parseQuotes(node.value, item.evidence); });
    return field("Quotes from the document, one per line", node, "figure-quotes");
  };
  const draw = () => {
    const names = spec.nodes.map((node, index) => [node.id, node.label || `Element ${index + 1}`]);
    const addLink = el("button", { type: "button", className: "quiet-button", text: "Add link", attrs: spec.nodes.length ? {} : { disabled: "disabled" } });
    addLink.addEventListener("click", () => { addEdge(spec, kind); draw(); });
    const addElement = el("button", { type: "button", className: "quiet-button", text: "Add element" });
    addElement.addEventListener("click", () => { addNode(spec, kind); draw(); });
    const remove = (what, action) => {
      const node = el("button", { type: "button", className: "quiet-button", text: "Remove", attrs: { "aria-label": `Remove ${what}` } });
      node.addEventListener("click", () => { action(); draw(); });
      return node;
    };
    rows.replaceChildren(
      el("h4", { text: "Elements" }),
      ...spec.nodes.map((node, index) => {
        const name = input(node.label, 80, (value) => { node.label = value; });
        name.addEventListener("input", () => { // the link menus below show the new name
          rows.querySelectorAll(`option[value="${node.id}"]`).forEach((option) => { option.textContent = node.label || `Element ${index + 1}`; });
        });
        return el("div", { className: "figure-editor-row", children: [
          field(`Element ${index + 1}`, name), field("Role", choose("Role", roles.map((role) => [role, label(role)]), node, "role")),
          remove(names[index][1], () => removeNode(spec, node.id)), quotes(node),
        ] });
      }),
      addElement,
      el("h4", { text: "Links" }),
      ...spec.edges.map((edge, index) => el("div", { className: "figure-editor-row", children: [
        field("From", choose("From", names, edge, "from")), field("To", choose("To", names, edge, "to")),
        field("Kind", choose("Kind", edgeKinds.map((value) => [value, label(value)]), edge, "kind")),
        field("Label (optional)", input(edge.label, 40, (value) => { edge.label = value; })),
        remove(`link ${index + 1}`, () => { spec.edges.splice(index, 1); }), quotes(edge),
      ] })),
      addLink,
      problem,
      el("div", { className: "figure-actions", children: [saveButton] }),
    );
  };
  const saveButton = actionButton(saveLabel, async () => {
    problem.replaceChildren();
    try {
      await save(spec);
    } catch (error) {
      problem.replaceChildren(alertText(errorText(error)));
    }
  }, { quiet: false });
  draw();
  return rows;
}

export default { render };

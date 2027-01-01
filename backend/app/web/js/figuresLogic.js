// Research figures screen (M8.10): what each request sends and what each answer or refusal means in words. No DOM and
// no network, so `node --test` can run it. The server checks every rule again (app/figure_spec.py, routers/figures.py).

// Mirrors app/figure_spec.py: the kinds of figure, and what their elements and links may be.
export const FIGURE_KINDS = {
  conceptual_framework: {
    label: "Conceptual framework",
    roles: ["independent", "dependent", "mediator", "moderator", "control"],
    edgeKinds: ["direct", "mediation", "moderation"],
  },
  methodology_flowchart: {
    label: "Methodology flowchart",
    roles: ["start", "process", "decision", "data", "end"],
    edgeKinds: ["sequence"],
  },
};

const MEDIA_TYPES = {
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
};

const post = (path, body) => ({ path, options: { method: "POST", ...(body === undefined ? {} : { body: JSON.stringify(body) }) } });

function mediaType(file) {
  return MEDIA_TYPES[file.name.split(".").pop().toLowerCase()] || null;
}

// `answer` is "yes" or "no" to "does it contain participant data?". Nobody may skip it: it decides which AI may read the file.
export function uploadProblem(file, answer) {
  if (!file) return "Choose a PDF or DOCX file first.";
  if (!mediaType(file)) return "Choose a PDF or DOCX file.";
  if (answer !== "yes" && answer !== "no") return "Say whether the document contains participant data.";
  return null;
}

export function uploadRequest(file, answer) {
  const query = new URLSearchParams({ filename: file.name, contains_participant_data: String(answer === "yes") });
  return {
    path: `/uploaded-documents/upload?${query}`,
    options: { method: "POST", headers: { "Content-Type": mediaType(file) }, body: file },
  };
}

export const classifyRequest = (documentId, contains) => post(`/uploaded-documents/${documentId}/classification`, { contains_participant_data: contains });
export const withdrawRequest = (documentId) => post(`/uploaded-documents/${documentId}/withdraw`);
export const generateRequest = (documentId, kind) => post("/figures", { uploaded_document_id: documentId, kind });
export const saveVersionRequest = (figureId, spec) => post(`/figures/${figureId}/versions`, { spec });
export const checkRequest = (figureId, number) => post(`/figures/${figureId}/versions/${number}/check`);
export const correctRequest = (figureId, number) => post(`/figures/${figureId}/versions/${number}/correct`);

// The passages a figure is most likely drawn from, by the section names the server gives (app/fulltext.py). The text
// of a document without such headings is shown whole, as one passage.
const PASSAGE_GROUPS = [
  ["Methods", ["methods"]],
  ["Theory and hypotheses", ["theory", "hypotheses"]],
  ["Results", ["results"]],
];

export function passageGroups(content) {
  const sections = [...content.sections].sort((a, b) => a.start - b.start);
  const passages = sections.map((section, index) => ({
    name: section.name,
    title: section.title,
    page: section.page,
    text: content.text.slice(section.start, sections[index + 1]?.start ?? content.text.length).trim(),
  })).filter((passage) => passage.text);
  const groups = PASSAGE_GROUPS
    .map(([label, names]) => ({ label, passages: passages.filter((passage) => names.includes(passage.name)) }))
    .filter((group) => group.passages.length);
  if (groups.length) return groups;
  const whole = content.text.trim();
  return whole ? [{ label: "Whole document (no methods, theory or results heading found)", passages: [{ name: "", title: "", page: null, text: whole }] }] : [];
}

const TASK_NAMES = { generate: "The figure", check: "The AI check", correct: "The correction", edit: "The change" };

export function taskWaiting(task) {
  return ["queued", "running", "blocked", "paused"].includes(task?.status);
}

export function taskWaitingText(task) {
  if (task.status === "blocked" || task.status === "paused") return `${TASK_NAMES[task.action]} is on hold until the project is allowed to continue.`;
  return `${TASK_NAMES[task.action]} is being prepared. You can keep working; this page updates itself.`;
}

const FAILURES = {
  ai_off: "AI was switched off for this project.",
  llm_not_configured: "No AI model that may read this document is set up. Ask the person who runs this server.",
  llm_response_invalid: "The AI service could not be reached, or its answer could not be used.",
  document_withdrawn: "The document was withdrawn.",
  invalid_spec: "The AI's answer was not a valid figure.",
  leaked_prompt: "The AI's answer was refused because it repeated its instructions.",
  unsupported_element: "The AI quoted text that is not in the document.",
  invalid_structure: "The AI's flowchart had steps that do not connect.",
  correction_still_invalid: "The AI's correction still had errors.",
  edit_invalid: "The figure would have errors after that change.",
  edit_no_change: "The AI changed nothing.",
  stale_base_version: "Someone saved a newer version of this figure first.",
  figure_too_large: "This figure is too large to send to the AI whole. Edit it by hand.",
  ai_locked: "This figure is marked 'never for this item', so nothing was sent.",
  no_elements: "The figure has no elements to check.",
  invalid_reply: "The AI's answer could not be used.",
  incomplete_labels: "The AI did not judge every element.",
  no_extractable_text: "No text could be read from the document.",
  encrypted: "The document is password protected.",
  too_long: "The document is too long to read.",
  too_complex: "The document is too complex to read.",
  unreadable: "The document could not be read.",
};
const NOTHING_SAVED = {
  generate: "No figure was created and nothing was saved in its place.",
  check: "No check was saved.",
  correct: "The figure was not changed.",
  edit: "The figure was not changed.",
};

// Why the newest AI request for a figure failed, or null when it did not.
export function taskFailure(task) {
  if (task?.status !== "failed") return null;
  const why = FAILURES[task.failure_code] || (task.failure_code ? `It was refused (${task.failure_code}).` : "It stopped unexpectedly.");
  return `${why} ${NOTHING_SAVED[task.action]}`;
}

// A refused request in words. `request()` in api.js already uses the server's message; a refusal that lists findings
// has none, so they are named here.
export function errorText(error) {
  if (error.detail?.code === "figure_has_errors") {
    return `This version has errors, so it can't be exported: ${error.detail.findings.map((finding) => finding.message).join("; ")}.`;
  }
  if (error.detail?.code === "figure_renderer_unavailable") return "This server can't draw figures: Graphviz is not installed. Ask the person who runs it.";
  if (error.detail?.code === "figure_render_failed") return "The figure could not be drawn.";
  return error.message;
}

const nameOf = (spec, id) => spec.nodes.find((node) => node.id === id)?.label || id;
export const linkText = (spec, edge) => `${nameOf(spec, edge.from)} → ${nameOf(spec, edge.to)}${edge.label ? ` (${edge.label})` : ""}`;

// A finding names its element by id: a node id, or "from->to" for a link.
export function findingText(finding, spec) {
  if (!finding.element_id) return finding.message;
  const [from, to] = finding.element_id.split("->");
  return `${to === undefined ? nameOf(spec, from) : `${nameOf(spec, from)} → ${nameOf(spec, to)}`}: ${finding.message}`;
}

export const hasErrors = (findings) => findings.some((finding) => finding.severity === "error");

// What a screen reader hears in place of the drawing.
export function figureAlt(spec) {
  if (!spec.nodes.length) return "An empty figure";
  const linked = new Set(spec.edges.flatMap((edge) => [edge.from, edge.to]));
  const alone = spec.nodes.filter((node) => !linked.has(node.id)).map((node) => node.label);
  return `Figure: ${[...spec.edges.map((edge) => linkText(spec, edge)), ...alone].join("; ")}`;
}

// What a proposal changes in the version it was made from. A first draft has no such version, so it has no changes.
export function changeLines(suggestion) {
  if (suggestion.base_number === null) return [];
  const { diff } = suggestion;
  const words = [["added_nodes", "Added"], ["removed_nodes", "Removed"], ["changed_nodes", "Changed"], ["added_edges", "Added link"], ["removed_edges", "Removed link"]];
  return words.filter(([key]) => diff[key].length).map(([key, word]) => `${word}: ${diff[key].join(", ")}`);
}

// The AI check labels every element: a node by its id, a link as "edge:<position>" (app/figure_accuracy.py).
export function checkLines(check, spec) {
  return Object.entries(check.labels).map(([id, verdict]) => {
    const edge = id.startsWith("edge:") ? spec.edges[Number(id.slice(5))] : null;
    return { verdict, text: `${edge ? linkText(spec, edge) : nameOf(spec, id)}: ${verdict}` };
  });
}

// Why a version can't be exported yet, or null when it can.
export function exportBlocker(check, previewFailed) {
  if (!check) return "Export needs the checks above.";
  if (hasErrors(check.deterministic)) return "Fix the errors above first.";
  if (previewFailed) return "The figure can't be drawn, so it can't be exported.";
  return null;
}

// --- Editing a figure by hand. The editor works on a copy of the spec and sends the whole of it.

export function emptySpec() {
  return { nodes: [], edges: [] };
}

export function addNode(spec, kind) {
  const used = new Set(spec.nodes.map((node) => node.id));
  let next = 1;
  while (used.has(`n${next}`)) next += 1;
  spec.nodes.push({ id: `n${next}`, label: "", role: FIGURE_KINDS[kind].roles[0], evidence: [] });
}

// Links to a removed element go with it.
export function removeNode(spec, id) {
  spec.nodes = spec.nodes.filter((node) => node.id !== id);
  spec.edges = spec.edges.filter((edge) => edge.from !== id && edge.to !== id);
}

export function addEdge(spec, kind) {
  const [from, to = from] = spec.nodes;
  spec.edges.push({ from: from.id, to: to.id, kind: FIGURE_KINDS[kind].edgeKinds[0], label: "", evidence: [] });
}

// Quotes are edited one per line. A quote that is still there keeps the section it was found in.
export const quotesText = (evidence) => evidence.map((item) => item.quote).join("\n");

export function parseQuotes(text, previous) {
  const sections = new Map(previous.map((item) => [item.quote, item.section]));
  return text.split("\n").map((line) => line.trim()).filter(Boolean).map((quote) => ({ quote, section: sections.get(quote) ?? null }));
}

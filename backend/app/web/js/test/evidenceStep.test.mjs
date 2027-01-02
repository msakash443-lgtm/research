// Drives the real Evidence step (steps/evidence.js) against a fake DOM and a fake API, so a request that drops or
// replaces the researcher's selected schema fails here (X.233.2) and a schema picked in one project cannot leak
// into another (X.233.1).
import test from "node:test";
import assert from "node:assert/strict";

class FakeNode {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.dataset = {};
    this.className = "";
    this.textContent = "";
    this.value = "";
    this.listeners = {};
    this.classList = { add() {}, remove() {} };
  }
  get isConnected() { return true; }
  get childElementCount() { return this.children.length; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  setAttribute(name, value) { this[name] = value; }
  querySelector() { return null; }
  scrollIntoView() {}
}

globalThis.document = {
  createElement: (tag) => new FakeNode(tag),
  createTextNode: (text) => Object.assign(new FakeNode("#text"), { textContent: text }),
  querySelector: () => new FakeNode("toast"),
};
globalThis.window = { setTimeout: () => 0 };

const { default: evidence } = await import("../steps/evidence.js");

const walk = (node) => [node, ...node.children.filter((child) => child instanceof FakeNode).flatMap(walk)];
const textOf = (node) => walk(node).map((item) => item.textContent).join(" ");
const button = (root, text) => walk(root).find((node) => node.tagName === "button" && node.textContent === text);

const SCHEMAS = {
  built_in: [{ ref: "default", label: "Default", schema_version: "default@1" }],
  project: [{ ref: "project:brief", label: "Brief", schema_version: "project:brief@1" }],
};
const PAPER = {
  source_id: "source-1", title: "A paper", extraction_id: null, included: true, verified_by_human: false, task_status: null,
  coverage: { level: "full_text" }, cells: { research_question: { status: "not_extracted", value: null } },
};

// A fake API for one project. `schemas` is what that project offers; `papers` the matrix rows.
function installApi({ schemas = SCHEMAS, papers = [PAPER], fields = [{ key: "research_question", description: "d" }] } = {}) {
  const calls = [];
  globalThis.fetch = async (path, options = {}) => {
    calls.push({ path, method: options.method || "GET", body: options.body ? JSON.parse(options.body) : null });
    const reply = (body, status = 200) => ({ ok: status < 400, status, text: async () => JSON.stringify(body) });
    if (path.endsWith("/extraction-schemas")) return reply(schemas);
    if (path.includes("/evidence-matrix/contradictions")) return reply({ groups: [], conflicts: [], agreements: [] });
    if (path.includes("/evidence-matrix")) return reply({ fields, papers });
    if (path.endsWith("/extractions/verification-queue")) return reply([]);
    if (path.endsWith("/extractions/ai")) return reply({ task_id: "t1", source_id: "source-1", status: "queued" }, 202);
    if (path.endsWith("/extractions/ai/auto")) return reply({ outcomes: [] }, 202);
    if (path.includes("/source-text/")) return reply({ title: "A paper", page: [1], section: "Abstract", sha256: "a".repeat(64), text: "We ask why", highlight_start: 0, highlight_end: 2 });
    throw new Error(`unexpected request ${path}`);
  };
  return calls;
}

const ctxFor = (id) => ({ project: { id }, canWrite: true, summary: { stage: { suggestions: [] } }, navigate() {}, refresh() {} });
const matrixCalls = (calls) => calls.filter((call) => call.method === "GET" && /\/evidence-matrix\?/.test(call.path));

test("verification refuses a different extraction even when the paper matches", async () => {
  const { default: verification } = await import("../steps/verification.js");
  installApi({ papers: [{ ...PAPER, extraction_id: "selected" }] });
  const root = new FakeNode("div");
  const ctx = ctxFor("p1");
  root.dataset.schemaName = "project:brief";
  root.dataset.schemaProject = "p1";
  await evidence.render(root, ctx);
  button(root, "Verify extraction").listeners.click();
  globalThis.fetch = async (path) => {
    assert.match(path, /verification-queue\?schema_name=project%3Abrief$/);
    return { ok: true, status: 200, text: async () => JSON.stringify([{ source_id: PAPER.source_id, extraction_id: "replacement" }]) };
  };
  await verification.render(root, ctx);
  assert.match(textOf(root), /Extraction changed/);
  assert.equal(button(root, "Verify critical fields"), undefined);
});

test("a superseded extraction can be opened and is labelled as history", async () => {
  const earlier = { extraction_id: "old", schema_version: "default@2", was_verified: true, created_at: "2026-12-01T10:00:00Z" };
  installApi({ papers: [{ ...PAPER, extraction_id: "new", earlier_extractions: [earlier] }] });
  const root = new FakeNode("div");
  await evidence.render(root, ctxFor("p1"));
  const open = button(root, "default@2 · 2026-12-01 · was verified, now replaced");
  globalThis.fetch = async (path) => {
    assert.match(path, /\/extractions\/old$/);
    return { ok: true, status: 200, text: async () => JSON.stringify({
      fields_json: { research_question: "Old answer" }, evidence_spans: { research_question: { quote: "Old quote" } } }) };
  };
  await open.listeners.click();
  assert.match(textOf(root), /not current evidence.*Old answer.*Old quote/);
});

// X.293: what the reviewer is shown and what they confirm must be the same file.
async function renderVerification(item, extraction) {
  const { default: verification } = await import("../steps/verification.js");
  const calls = [];
  globalThis.fetch = async (path, options = {}) => {
    calls.push({ path, method: options.method || "GET", body: options.body ? JSON.parse(options.body) : null });
    const body = path.endsWith("/verification-queue") ? [{ source_id: "source-1", title: "A paper", extraction_id: "e1",
      coverage: { level: "full_text" }, ...item }]
      : path.includes("/extraction-schemas/") ? { fields: [] }
      : { id: "e1", schema_version: "default@2", fields_json: {}, evidence_spans: {}, extracted_by: "human",
        verified_by_human: false, verified_at: null, ...extraction };
    return { ok: true, status: 200, text: async () => JSON.stringify(body) };
  };
  const root = new FakeNode("div");
  await verification.render(root, ctxFor("p1"));
  return { root, calls };
}

test("verification shows and confirms the same exact PDF", async () => {
  const digest = "a".repeat(64);
  const { root, calls } = await renderVerification({ pdf_sha256: digest }, { verified_at: "2026-12-01T10:00:00Z" });
  assert.ok(walk(root).find((node) => node.tagName === "iframe").src.endsWith(`/extractions/e1/pdf?sha256=${digest}`));
  assert.match(textOf(root), /withdrawn or replaced/);
  await button(root, "Verify critical fields").listeners.click();
  assert.equal(calls.find((call) => call.method === "POST").body.pdf_sha256, digest);
});

test("a corrected page is shown next to the page the AI cited", async () => {
  const { default: verification } = await import("../steps/verification.js");
  globalThis.fetch = async (path) => {
    const body = path.endsWith("/verification-queue") ? [{ source_id: "source-1", title: "A paper", extraction_id: "e1", coverage: { level: "full_text" } }]
      : path.includes("/extraction-schemas/") ? { fields: [{ key: "sample", description: "d" }, { key: "method", description: "d" }] }
      : { id: "e1", schema_version: "default@2", fields_json: { sample: "32", method: "Survey" }, extracted_by: "human", verified_by_human: false,
        evidence_spans: {
          sample: { quote: "Thirty-two", page: 4, section: "Methods", cited_by_model: { page: 3, section: "Results" } },
          method: { quote: "A survey", page: 2, section: null },
        } };
    return { ok: true, status: 200, text: async () => JSON.stringify(body) };
  };
  const root = new FakeNode("div");
  await verification.render(root, ctxFor("p1"));
  assert.match(textOf(root), /Page 4 · Methods The AI cited page 3 · Results\. The app corrected this: the quote is only on page 4\./);
  assert.equal(textOf(root).match(/The AI cited/g).length, 1);
});

test("a saved highlight shows on the source card at once and leaves the PDF text open", async () => {
  const { sourceCard } = await import("../steps/sources.js");
  globalThis.fetch = async (path) => ({ ok: true, status: 200, text: async () => JSON.stringify(
    path.endsWith("/fulltext") ? { text: "Burnout predicted turnover." } : { quoted_text: "Burnout predicted turnover.", locator: null }) });
  globalThis.window.getSelection = () => ({ toString: () => " Burnout predicted turnover. ", removeAllRanges() {} });
  FakeNode.prototype.focus = () => {};
  const source = { id: "source-1", title: "A paper", source_type: "article", fulltext_path: "stored.pdf", evidence_excerpt: null };
  const card = sourceCard(ctxFor("p1"), source);
  assert.match(textOf(card), /No evidence excerpt saved yet/);
  await button(card, "Open PDF text to highlight").listeners.click();
  await button(card, "Save selected passage").listeners.click();
  assert.doesNotMatch(textOf(card), /No evidence excerpt saved yet/);
  assert.equal(walk(card).find((node) => node.className === "evidence-excerpt").textContent, "Burnout predicted turnover.");
  assert.ok(button(card, "Save selected passage"));
});

test("verification is not offered without a stored PDF", async () => {
  const { root } = await renderVerification({ pdf_sha256: null });
  assert.match(textOf(root), /No PDF is stored/);
  assert.equal(button(root, "Verify critical fields"), undefined);
});

test("Start AI extraction and the bulk request both send the selected non-default schema", async () => {
  const calls = installApi();
  const root = new FakeNode("div");
  root.dataset.schemaName = "project:brief";
  root.dataset.schemaProject = "p1";
  await evidence.render(root, ctxFor("p1"));
  assert.match(matrixCalls(calls)[0].path, /schema_name=project%3Abrief/);

  await button(root, "Start AI extraction").listeners.click();
  const single = calls.find((call) => call.method === "POST" && call.path.endsWith("/extractions/ai"));
  assert.equal(single.body.schema_name, "project:brief");
  assert.equal(single.body.source_id, "source-1");

  await button(root, "Fetch OA PDFs and extract included papers").listeners.click();
  const bulk = calls.find((call) => call.method === "POST" && call.path.endsWith("/extractions/ai/auto"));
  assert.equal(bulk.body.schema_name, "project:brief");
});

test("a schema picked in another project is not applied here, even when this project offers one with the same name", async () => {
  const calls = installApi();
  const root = new FakeNode("div");
  root.dataset.schemaName = "project:brief"; // picked earlier in project p1
  root.dataset.schemaProject = "p1";
  await evidence.render(root, ctxFor("p2"));
  assert.match(matrixCalls(calls)[0].path, /schema_name=default$/);
  assert.equal(calls.some((call) => call.path.includes("project%3Abrief")), false);
});

test("a remembered schema the project no longer offers falls back to the default", async () => {
  const calls = installApi({ schemas: { built_in: SCHEMAS.built_in, project: [] } });
  const root = new FakeNode("div");
  root.dataset.schemaName = "project:brief";
  root.dataset.schemaProject = "p1";
  await evidence.render(root, ctxFor("p1"));
  assert.match(matrixCalls(calls)[0].path, /schema_name=default$/);
});

test("with no final-included papers the step explains the path to extraction and offers no per-paper actions", async () => {
  installApi({ papers: [] });
  const root = new FakeNode("div");
  await evidence.render(root, ctxFor("p1"));
  const text = textOf(root);
  assert.match(text, /No papers are ready for this schema/);
  assert.match(text, /store its PDF, run extraction/);
  assert.equal(button(root, "Start AI extraction"), undefined);
});

const FIELDS = [{ key: "research_question", description: "d", critical: true }, { key: "sample_size", description: "n" }];
const cellFor = (key) => ({ status: "checked", value: key, source_text_url: `/api/source-text/${key}` });
const CELL_PAPER = { ...PAPER, extraction_id: "e1", verified_by_human: true, cells: { research_question: cellFor("rq"), sample_size: cellFor("n") } };

test("with papers as columns each row is headed by the readable field name, as the column headers are", async () => {
  installApi({ fields: FIELDS, papers: [CELL_PAPER] });
  const root = new FakeNode("div");
  root.dataset.orientation = "fields";
  await evidence.render(root, ctxFor("p1"));
  const text = textOf(root);
  assert.match(text, /Research Question \*/);
  assert.match(text, /Sample Size/);
  assert.doesNotMatch(text, /research_question|sample_size/);
});

test("clicking a cell marks it, moves focus to the source panel and names the field; another cell takes over the mark", async () => {
  installApi({ fields: FIELDS, papers: [CELL_PAPER] });
  const root = new FakeNode("div");
  await evidence.render(root, ctxFor("p1"));
  const panel = walk(root).find((node) => node.tagName === "aside" && /evidence-source/.test(node.className));
  const seen = [];
  panel.scrollIntoView = () => seen.push("scroll");
  panel.focus = () => seen.push("focus");
  const [first, second] = walk(root).filter((node) => node.tagName === "button" && /evidence-cell/.test(node.className));
  await first.listeners.click();
  assert.deepEqual(seen, ["scroll", "focus"]);
  assert.match(textOf(panel), /Field: Research Question/);
  assert.match(textOf(panel), /Page 1 · Abstract/);
  assert.match(first.className, /evidence-cell-selected/);
  assert.equal(first["aria-pressed"], "true");
  await second.listeners.click();
  assert.doesNotMatch(first.className, /evidence-cell-selected/);
  assert.equal(first["aria-pressed"], "false");
  assert.match(second.className, /evidence-cell-selected/);
});

test("polling shows a failed PDF fetch while another paper is still running", async (t) => {
  const timers = [];
  t.mock.method(globalThis, "setTimeout", (callback) => timers.push(callback));
  const papers = [{ ...PAPER, task_type: "fulltext_fetch", task_status: "queued", coverage: { level: "abstract" } },
    { ...PAPER, source_id: "second", task_status: "running" }];
  installApi({ papers });
  const root = new FakeNode("div");
  await evidence.render(root, ctxFor("p1"));
  assert.match(textOf(root), /PDF retrieval queued/);
  papers[0].task_status = "failed";
  papers[0].task_error = "Licence lookup unavailable";
  await timers.shift()();
  assert.match(textOf(root), /PDF retrieval failed/);
  assert.match(textOf(root), /Licence lookup unavailable/);
  assert.match(textOf(root), /Extraction running/);
  assert.ok(button(root, "Upload PDF"));
  assert.equal(button(root, "Retry AI extraction"), undefined);
  papers[0].task_status = "completed";
  await timers.shift()();
  assert.match(textOf(root), /No PDF stored/);
});

test("a queued or running extraction gets the informational chip, a failed one the error chip", async () => {
  for (const [task_status, chip] of [["running", "status-chip-info"], ["queued", "status-chip-info"], ["failed", "status-chip-error"]]) {
    installApi({ papers: [{ ...PAPER, task_status }] });
    const root = new FakeNode("div");
    await evidence.render(root, ctxFor("p1"));
    assert.ok(walk(root).some((node) => node.tagName === "p" && node.className === `status-chip ${chip}`), `${task_status} chip`);
  }
});

// Run with: node --test backend/app/web/js/test/figuresLogic.test.mjs
// M8.10: what the Figures screen sends, and how it words findings, failures and refusals.
import test from "node:test";
import assert from "node:assert/strict";
import {
  addEdge, addNode, changeLines, checkLines, checkRequest, classifyRequest, correctRequest, emptySpec, errorText, exportBlocker,
  figureAlt, findingText, generateRequest, parseQuotes, passageGroups, removeNode, saveVersionRequest, taskFailure, uploadProblem,
  uploadRequest,
} from "../figuresLogic.js";

const node = (id, name, evidence = []) => ({ id, label: name, role: "independent", evidence });
const SPEC = {
  nodes: [node("a", "Trust"), node("b", "Collaboration"), node("c", "Firm size")],
  edges: [{ from: "a", to: "b", kind: "direct", label: "predicts", evidence: [] }],
};

test("an upload sends the raw file with its type, name and the participant-data answer", () => {
  const file = { name: "my draft & notes.DOCX" };
  const { path, options } = uploadRequest(file, "yes");
  const url = new URL(path, "http://x");
  assert.equal(url.pathname, "/uploaded-documents/upload");
  assert.deepEqual(Object.fromEntries(url.searchParams), { filename: "my draft & notes.DOCX", contains_participant_data: "true" });
  assert.equal(options.body, file);
  assert.match(options.headers["Content-Type"], /wordprocessingml\.document$/);
  assert.equal(uploadRequest({ name: "a.pdf" }, "no").options.headers["Content-Type"], "application/pdf");
  assert.match(uploadRequest({ name: "a.pdf" }, "no").path, /contains_participant_data=false/);
});

test("an upload is held back until there is a readable file and an answer about participant data", () => {
  assert.match(uploadProblem(undefined, "no"), /Choose a PDF or DOCX/);
  assert.match(uploadProblem({ name: "notes.txt" }, "no"), /Choose a PDF or DOCX/);
  assert.match(uploadProblem({ name: "a.pdf" }, undefined), /participant data/);
  assert.equal(uploadProblem({ name: "a.pdf" }, "no"), null);
});

test("figure requests carry exactly what the server's schemas accept", () => {
  const sent = [generateRequest("d1", "methodology_flowchart"), saveVersionRequest("f1", SPEC), classifyRequest("d1", false), checkRequest("f1", 2), correctRequest("f1", 2)];
  assert.deepEqual(sent.map(({ path, options }) => [options.method, path, options.body ? JSON.parse(options.body) : null]), [
    ["POST", "/figures", { uploaded_document_id: "d1", kind: "methodology_flowchart" }],
    ["POST", "/figures/f1/versions", { spec: SPEC }],
    ["POST", "/uploaded-documents/d1/classification", { contains_participant_data: false }],
    ["POST", "/figures/f1/versions/2/check", null],
    ["POST", "/figures/f1/versions/2/correct", null],
  ]);
});

test("extracted passages are grouped by section, and a document without those headings is shown whole", () => {
  const text = "Intro text. Methods We surveyed. Hypotheses H1: trust helps.";
  const content = { text, sections: [
    { title: "3 Hypotheses", name: "hypotheses", page: 2, start: text.indexOf("Hypotheses") },
    { title: "2 Methods", name: "methods", page: 1, start: text.indexOf("Methods") },
  ] };
  assert.deepEqual(passageGroups(content).map((group) => [group.label, group.passages.map((passage) => passage.text)]), [
    ["Methods", ["Methods We surveyed."]],
    ["Theory and hypotheses", ["Hypotheses H1: trust helps."]],
  ]);
  const [whole] = passageGroups({ text: "Just text.", sections: [] });
  assert.equal(whole.passages[0].text, "Just text.");
  assert.deepEqual(passageGroups({ text: "  ", sections: [] }), []);
});

test("a failed request says why and that nothing was saved, also for a cause this page does not know", () => {
  const failed = (action, failure_code) => taskFailure({ action, status: "failed", failure_code });
  assert.match(failed("generate", "llm_response_invalid"), /could not be reached.*No figure was created/);
  assert.match(failed("correct", "correction_still_invalid"), /still had errors.*not changed/);
  assert.match(failed("check", null), /stopped unexpectedly.*No check was saved/);
  assert.match(failed("generate", "brand_new_code"), /brand_new_code/);
  assert.equal(failed("edit", "stale_base_version"), "Someone saved a newer version of this figure first. The figure was not changed.");
  assert.equal(taskFailure({ action: "generate", status: "completed", failure_code: null }), null);
  assert.equal(taskFailure(null), null);
});

test("a refused export lists its findings, a missing renderer is explained, and other refusals keep the server's words", () => {
  const refused = (detail, message = "server words") => Object.assign(new Error(message), { detail });
  assert.match(errorText(refused({ code: "figure_has_errors", findings: [{ message: "one" }, { message: "two" }] })), /one; two/);
  assert.match(errorText(refused({ code: "figure_renderer_unavailable" })), /Graphviz is not installed/);
  assert.equal(errorText(refused({ code: "local_model_required" })), "server words");
  assert.equal(errorText(new Error("Can't reach the server.")), "Can't reach the server.");
});

test("findings name elements and links by their labels, not their ids", () => {
  const finding = (element_id) => findingText({ element_id, message: "wrong" }, SPEC);
  assert.equal(finding("a"), "Trust: wrong");
  assert.equal(finding("a->b"), "Trust → Collaboration: wrong");
  assert.equal(finding("a->gone"), "Trust → gone: wrong");
  assert.equal(finding(null), "wrong");
  assert.equal(figureAlt(SPEC), "Figure: Trust → Collaboration (predicts); Firm size");
});

test("the AI check's verdicts are matched to nodes by id and to links by position", () => {
  assert.deepEqual(checkLines({ labels: { b: "supported", "edge:0": "contradicted" } }, SPEC).map((line) => line.text), [
    "Collaboration: supported", "Trust → Collaboration (predicts): contradicted",
  ]);
});

test("a correction lists what it changes; a first draft has nothing to compare with", () => {
  const diff = { added_nodes: ["b"], removed_nodes: [], changed_nodes: ["a"], added_edges: [], removed_edges: [] };
  assert.deepEqual(changeLines({ base_number: 1, diff }), ["Added: b", "Changed: a"]);
  assert.deepEqual(changeLines({ base_number: null, diff }), []);
});

test("export waits for the checks, then for errors to be fixed and the drawing to work; warnings do not block it", () => {
  const check = (severity) => ({ deterministic: severity ? [{ severity }] : [] });
  assert.ok(exportBlocker(null, false));
  assert.match(exportBlocker(check("error"), false), /errors/);
  assert.match(exportBlocker(check(), true), /can't be drawn/);
  assert.equal(exportBlocker(check("warning"), false), null);
});

test("editing by hand keeps ids unique, removes links with their element, and keeps the section of unchanged quotes", () => {
  const spec = emptySpec();
  addNode(spec, "conceptual_framework");
  addNode(spec, "conceptual_framework");
  addEdge(spec, "conceptual_framework");
  assert.deepEqual([spec.nodes.map((item) => item.id), spec.edges[0].from, spec.edges[0].to], [["n1", "n2"], "n1", "n2"]);
  removeNode(spec, "n1");
  assert.deepEqual(spec.edges, []);
  addNode(spec, "conceptual_framework");
  assert.deepEqual(spec.nodes.map((item) => item.id), ["n2", "n1"]);

  const before = [{ quote: "kept", section: "Methods" }, { quote: "dropped", section: null }];
  assert.deepEqual(parseQuotes("kept\n\n  new one ", before), [{ quote: "kept", section: "Methods" }, { quote: "new one", section: null }]);
});

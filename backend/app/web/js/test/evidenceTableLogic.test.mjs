// Run with: node --test backend/app/web/js/test   (no packages; pytest does not run these)
import test from "node:test";
import assert from "node:assert/strict";
import { WATCH_LIMIT_MS, aiExtractionAction, canVerify, cellStatusText, extractionExclusionPayload, extractionState, manualExtractionAction, matrixNeedsWatching, normalizeOrientation, pollDelayMs, startExtractionLabel, tableLayout } from "../evidenceTableLogic.js";

const matrix = {
  fields: [{ key: "sample" }, { key: "measures" }],
  papers: [
    { source_id: "p1", cells: { sample: { value: 10 }, measures: { value: "a" } } },
    { source_id: "p2", cells: { sample: { value: 20 }, measures: { value: null } } },
  ],
};

test("by default papers are the rows and fields the columns", () => {
  const layout = tableLayout(matrix);
  assert.deepEqual(layout.headers.map((h) => h.field.key), ["sample", "measures"]);
  assert.deepEqual(layout.rows.map((r) => r.head.paper.source_id), ["p1", "p2"]);
  assert.deepEqual(layout.rows[1].cells.map((c) => c.cell.value), [20, null]);
});

test("flipped, fields are the rows and papers the columns, with each cell still tied to its own paper and field", () => {
  const layout = tableLayout(matrix, "fields");
  assert.deepEqual(layout.headers.map((h) => h.paper.source_id), ["p1", "p2"]);
  assert.deepEqual(layout.rows.map((r) => r.head.field.key), ["sample", "measures"]);
  const measuresRow = layout.rows[1];
  assert.deepEqual(measuresRow.cells.map((c) => [c.paper.source_id, c.field.key, c.cell.value]), [["p1", "measures", "a"], ["p2", "measures", null]]);
});

test("an unknown orientation falls back to papers as rows", () => {
  assert.equal(normalizeOrientation("sideways"), "papers");
  assert.equal(normalizeOrientation(undefined), "papers");
  assert.equal(normalizeOrientation("fields"), "fields");
});

test("AI extraction reports actionable manual-upload guidance when no stored PDF exists", () => {
  const pending = { extraction_id: null, coverage: { level: "metadata", reason: "No DOI is available." } };
  assert.deepEqual(aiExtractionAction(pending, true), {
    enabled: false,
    message: "No DOI is available. Upload a PDF manually or retry the OA fetch.",
  });
  assert.deepEqual(aiExtractionAction({ ...pending, coverage: { level: "full_text" } }, true), {
    enabled: true,
    message: "Queue AI extraction from the stored full-text PDF.",
  });
  assert.equal(aiExtractionAction({ ...pending, extraction_id: "done" }, true), null);
  assert.equal(aiExtractionAction(pending, false), null);
});

test("an extraction exclusion remains an audited full-text decision with the researcher's typed reason", () => {
  assert.deepEqual(extractionExclusionPayload("source-1", "  PDF is image-only and cannot be extracted  "), {
    source_id: "source-1", stage: "full_text", decision: "exclude", reason_code: "E_OTHER", note: "PDF is image-only and cannot be extracted",
  });
});

test("manual extraction is offered only to writable users for final included stored-PDF papers", () => {
  const paper = { source_id: "source-1", extraction_id: null, coverage: { level: "full_text" } };
  assert.deepEqual(manualExtractionAction(paper, true, new Set(["source-1"])), {
    enabled: true, message: "Create a human-entered, unverified extraction from the stored full-text PDF.",
  });
  assert.equal(manualExtractionAction(paper, false, new Set(["source-1"])), null);
  assert.equal(manualExtractionAction(paper, true, new Set()), null);
  assert.equal(manualExtractionAction({ ...paper, coverage: { level: "abstract_only" } }, true, new Set(["source-1"])), null);
});

test("only queued and running tasks are polled, and only while the paper has no extraction", () => {
  assert.equal(matrixNeedsWatching([{ extraction_id: null, task_status: "running" }]), true);
  assert.equal(matrixNeedsWatching([{ extraction_id: null, task_status: "queued" }]), true);
  assert.equal(matrixNeedsWatching([{ extraction_id: null, task_status: "failed" }, { extraction_id: null, task_status: "blocked" }, { extraction_id: null, task_status: null }]), false);
  assert.equal(matrixNeedsWatching([{ extraction_id: "e1", task_status: "running" }]), false);
});

test("polling slows after the first minute and outlasts the local model timeout", () => {
  assert.equal(pollDelayMs(0), 1500);
  assert.equal(pollDelayMs(120_000), 5000);
  assert.ok(WATCH_LIMIT_MS > 600_000);
});

test("a failed extraction says it can be retried and the start button becomes Retry", () => {
  const failed = { extraction_id: null, task_status: "failed" };
  assert.match(extractionState(failed).text, /retry/i);
  assert.equal(extractionState(failed).tone, "error");
  assert.equal(startExtractionLabel(failed), "Retry AI extraction");
  assert.equal(startExtractionLabel({ extraction_id: null, task_status: "queued" }), "Start AI extraction");
});

test("each task state has its own message and an extraction overrides a stale task state", () => {
  const texts = ["queued", "running", "blocked", "paused", "completed", null].map((task_status) => extractionState({ extraction_id: null, task_status }).text);
  assert.equal(new Set(texts).size, texts.length);
  assert.equal(extractionState({ extraction_id: "e1", included: true, verified_by_human: false, task_status: "failed" }).text, "Needs human review");
  assert.equal(extractionState({ extraction_id: "e1", included: true, verified_by_human: true }).tone, "success");
});

test("an extraction of a paper no longer included is shown as history and offers no review", () => {
  const paper = { extraction_id: "e1", included: false, verified_by_human: false };
  assert.match(extractionState(paper).text, /history/);
  assert.equal(canVerify(paper), false);
  assert.equal(canVerify({ ...paper, included: true }), true);
  assert.match(cellStatusText("history"), /not current/);
});

test("task states have distinct tones: waiting is informational, blocked and paused need attention", () => {
  const tone = (task_status) => extractionState({ extraction_id: null, task_status }).tone;
  assert.deepEqual(["queued", "running", "blocked", "paused", "failed", null].map(tone), ["info", "info", "warning", "warning", "error", ""]);
});

// Row/column orientation of the evidence table (X.63(c)). Pure: no DOM, no network. The server sends papers x
// fields (app/evidence_matrix.py); this only decides which axis is the rows. Cells are passed through untouched.

export const PAPERS_AS_ROWS = "papers";
export const PAPERS_AS_COLUMNS = "fields";

export function normalizeOrientation(value) {
  return value === PAPERS_AS_COLUMNS ? PAPERS_AS_COLUMNS : PAPERS_AS_ROWS;
}

export function aiExtractionAction(paper, canWrite) {
  if (paper.extraction_id || !canWrite) return null;
  if (paper.coverage?.level === "full_text") {
    return { enabled: true, message: "Queue AI extraction from the stored full-text PDF." };
  }
  const reason = paper.coverage?.reason || "No permitted stored PDF is available.";
  return { enabled: false, message: `${reason} Upload a PDF manually or retry the OA fetch.` };
}

export function autoExtractionAction(canWrite) {
  return canWrite ? { enabled: true, message: "Fetch permitted OA PDFs and queue extraction for final included papers." } : null;
}

export function manualExtractionAction(paper, canWrite, includedSourceIds) {
  if (!canWrite || paper.extraction_id || paper.coverage?.level !== "full_text" || !includedSourceIds.has(paper.source_id)) return null;
  return { enabled: true, message: "Create a human-entered, unverified extraction from the stored full-text PDF." };

}

export function aiExtractionPayload(sourceId, schemaName) {
  return { source_id: sourceId, schema_name: schemaName };
}

// A paper that cannot be extracted is still a human screening decision: preserve it as a full-text exclusion
// with the typed reason rather than deleting the source or hiding it from the audit trail.
export function extractionExclusionPayload(sourceId, note) {
  return { source_id: sourceId, stage: "full_text", decision: "exclude", reason_code: "E_OTHER", note: note.trim() };
}

// -> { headers: [{ paper? | field? }], rows: [{ head: { paper? | field? }, cells: [{ paper, field, cell }] }] }
export function tableLayout(matrix, orientation) {
  const entry = (paper, field) => ({ paper, field, cell: paper.cells[field.key] });
  if (normalizeOrientation(orientation) === PAPERS_AS_COLUMNS) {
    return {
      headers: matrix.papers.map((paper) => ({ paper })),
      rows: matrix.fields.map((field) => ({ head: { field }, cells: matrix.papers.map((paper) => entry(paper, field)) })),
    };
  }
  return {
    headers: matrix.fields.map((field) => ({ field })),
    rows: matrix.papers.map((paper) => ({ head: { paper }, cells: matrix.fields.map((field) => entry(paper, field)) })),
  };
}

// Per-paper extraction task feedback (X.233.3). `task_status`/`task_error` come from the evidence matrix.
const POLLED_TASK_STATUSES = new Set(["queued", "running"]);
export const WATCH_LIMIT_MS = 20 * 60 * 1000; // the local model timeout is 10 minutes, plus queue time

// Tasks that will finish by themselves: blocked (waiting for a gate) and paused tasks are not polled.
export function isTaskPolled(status) {
  return POLLED_TASK_STATUSES.has(status);
}

// True while any paper without an extraction has a queued or running task.
export function matrixNeedsWatching(papers) {
  return papers.some((paper) => !paper.extraction_id && isTaskPolled(paper.task_status));
}

// 1.5 s for the first minute, then every 5 s so a long local-model run does not hammer the API.
export function pollDelayMs(elapsedMs) {
  return elapsedMs < 60_000 ? 1500 : 5000;
}

export function extractionState(paper) {
  if (paper.extraction_id) {
    if (!paper.included) return { text: "No longer included: kept as history", tone: "" };
    return paper.verified_by_human
      ? { text: "Human verified", tone: "success" }
      : { text: "Needs human review", tone: "warning" };
  }
  if (paper.task_type === "fulltext_fetch") {
    switch (paper.task_status) {
      case "failed": return { text: "PDF retrieval failed. Retry the OA lookup or upload a PDF.", tone: "error" };
      case "completed": return { text: "No PDF stored. Upload a permitted copy.", tone: "warning" };
      case "queued": case "running": return { text: `PDF retrieval ${paper.task_status}`, tone: "info" };
      case "blocked": case "paused": return { text: `PDF retrieval ${paper.task_status}`, tone: "warning" };
    }
  }
  switch (paper.task_status) {
    case "failed": return { text: "Extraction failed. You can retry it.", tone: "error" };
    case "queued": return { text: "Extraction queued: waiting for a worker", tone: "info" };
    case "running": return { text: "Extraction running: a local model can take several minutes", tone: "info" };
    case "blocked": return { text: "Extraction blocked: waiting for a gate approval", tone: "warning" };
    case "paused": return { text: "Extraction paused", tone: "warning" };
    case "completed": return { text: "Extraction finished: refresh to see it", tone: "" };
    default: return { text: "Not extracted", tone: "" };
  }
}

const CELL_STATUS_TEXT = { checked: "Checked", history: "History · not current evidence" };

export function cellStatusText(status) {
  return CELL_STATUS_TEXT[status] ?? "Matched · review needed";
}

// Only the current extraction of an included paper can be verified (server: routers/extractions.py).
export function canVerify(paper) {
  return Boolean(paper.extraction_id && paper.included && !paper.verified_by_human);
}

export function earlierExtractionText(earlier) {
  return `${earlier.schema_version} · ${earlier.created_at.slice(0, 10)} · ${earlier.was_verified ? "was verified, now replaced" : "never verified"}`;
}

export function startExtractionLabel(paper) {
  return paper.task_type !== "fulltext_fetch" && paper.task_status === "failed" ? "Retry AI extraction" : "Start AI extraction";
}

// The schema the researcher picked, remembered on the shared step container. It only applies to the project it was
// picked in and only while that project still offers it; otherwise the default schema is used. Without this, a pick
// such as "project:brief" made in one project is sent to the next project, where it does not exist, and the step fails.
export function rememberedSchemaRef(dataset, projectId, schemas) {
  const stored = dataset.schemaName;
  if (!stored || dataset.schemaProject !== projectId) return "default";
  return schemas.some((schema) => schema.ref === stored) ? stored : "default";
}

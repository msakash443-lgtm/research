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

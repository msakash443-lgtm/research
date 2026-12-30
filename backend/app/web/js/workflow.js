// Pure data and status logic, no DOM. The stage order comes from the server (GET /stage `chain`,
// app/stage_order.py), so it is filled in by setStageChain(); nothing here hard-codes the workflow.
import { label } from "./dom.js";

export const STAGES = [];
export function setStageChain(chain) {
  STAGES.splice(
    0,
    STAGES.length,
    ...chain.map((item) => (item.gate ? [item.stage, item.gate, item.label || null] : [item.stage, undefined, item.label || null]))
  );
}
// `[stage, gate, label]`; `label` is the research type's own override (e.g. qualitative's design_approved is
// "Design, interview guide & ethics"), falling back to the generic snake_case -> Title Case conversion.
export function stageLabel(entry) {
  if (!entry) return "";
  return entry[2] || label(entry[0]);
}
export const GATE_NAMES = {
  G1: "Scope", G2: "Search plan", G3: "Screening", G4: "Extraction", G5: "Gap selection",
  G6: "Framework", G7: "Design", G8: "Analysis plan", G9: "Results", G10: "Draft", G11: "Final sign-off",
};

// mirrors connectors/factory.py SEARCHABLE; the server re-checks
export const SEARCHABLE = ["openalex", "crossref", "semantic_scholar"];

// mirrors app/criteria.py FRAMEWORKS
export const FRAMEWORK_ELEMENTS = {
  pico: ["population", "intervention", "comparison", "outcome"],
  picoc: ["population", "intervention", "comparison", "outcome", "context"],
  spider: ["sample", "phenomenon_of_interest", "design", "evaluation", "research_type"],
  custom: [],
};

// ProjectStage ids (app/models.py) with no dedicated built screen today: there is no STEPS entry whose work is
// locked behind reaching exactly that stage. Mirrors the current screen coverage (frontend constant, not backend
// data, same pattern as GATE_NAMES/FRAMEWORK_ELEMENTS) — re-derive by reading STEPS below if screens change.
// NOT "screened"/"extracted"/"gaps_selected"/"framework"/"drafted": the Screening, Evidence table/Verify extraction,
// Gaps & questions, and Write screens below cover that work now, even though an older version had no screen past "retrieved".
export const NO_SCREEN_STAGES = new Set([
  "retrieved", "synthesized", "design_approved",
  "data_collected", "plan_locked", "analyzed", "revised", "submission_ready",
  "submitted", "revision_loop", "accepted",
]);
// `STAGES` entries (order preserved) that have no dedicated screen yet; used for the "Later stages" disclosure.
// Order-independent: membership-tested against NO_SCREEN_STAGES, never index-sliced from a named anchor stage
// (decision 4a forbids hard-coding the 19-stage order at call sites).
export function stagesWithoutScreen(stages = STAGES) {
  return stages.filter(([name]) => NO_SCREEN_STAGES.has(name));
}

// Every screen the workspace builds. Steps without a group ("overview", "guide") sit above the groups; everything
// else is grouped in the left rail. Mirrored by app/guidance.py UI_STEPS (a guide entry may only point at a screen
// listed here).
export const STEPS = [
  { id: "overview", title: "Overview" },
  { id: "guide", title: "Research path" },
  { id: "scope", title: "Scope", group: "Plan" },
  { id: "criteria", title: "Criteria & seeds", group: "Plan" },
  { id: "search", title: "Search", group: "Gather" },
  { id: "results", title: "Results check", group: "Gather" },
  { id: "sources", title: "Sources", group: "Gather" },
  { id: "screen", title: "Screening", group: "Gather" },
  { id: "evidence", title: "Evidence table", group: "Synthesize" },
  { id: "verification", title: "Verify extraction", group: "Synthesize" },
  { id: "gaps", title: "Gaps & questions", group: "Synthesize" },
  { id: "ask", title: "Ask", group: "Synthesize" },
  { id: "write", title: "Write", group: "Synthesize" },
  // Offered only while RESEARCH_FIGURES_ENABLED is on (app.js), so no guide entry may point at it (guidance.py UI_STEPS).
  { id: "figures", title: "Figures", group: "Synthesize" },
  { id: "approvals", title: "Approvals", group: "Project" },
  { id: "team", title: "Team", group: "Project" },
  { id: "activity", title: "Activity", group: "Project" },
];
export const STEP_IDS = new Set(STEPS.map((step) => step.id));
export const GROUPS = ["Plan", "Gather", "Synthesize", "Project"];

export const GUIDES = {
  overview: {
    what: "Where this project stands and what to do next.",
    why: "One place to see progress and anything waiting on you.",
    approval: null,
  },
  guide: {
    what: "What each stage means, which kind of review fits your question, and when meta-analysis is advisable.",
    why: "So you always know what comes next and why.",
    approval: null,
  },
  scope: {
    what: "Write the research question, objectives and key decisions; pick the discipline profile.",
    why: "The agent and every later step work from this.",
    approval: "G1 Scope: owner or supervisor approves.",
  },
  criteria: {
    what: "Set inclusion/exclusion criteria (PICO, PICOC, SPIDER or custom) and add known seed papers.",
    why: "Criteria decide what counts as evidence; seeds test whether the search finds what it should.",
    approval: "Locked once G2 is approved.",
  },
  search: {
    what: "Build Boolean searches from concept blocks and choose databases.",
    why: "A recorded, re-runnable search is what makes a review reproducible.",
    approval: "Searches wait until a person approves G2 Search plan.",
  },
  results: {
    what: "Check PRISMA counts and whether your seed papers were found.",
    why: "A missed seed means the search strategy needs revising before screening.",
    approval: null,
  },
  sources: {
    what: "Review evidence; check metadata automatically or confirm it yourself; merge duplicates.",
    why: "Only verified sources may be cited in answers.",
    approval: null,
  },
  screen: {
    what: "Screen titles and abstracts one record at a time: include, exclude with a reason, or maybe.",
    why: "Your decisions, not the AI's, decide what reaches the included set; every exclusion reason feeds the PRISMA counts.",
    approval: "G3 Screening: owner or supervisor approves the included set.",
  },
  evidence: {
    what: "Compare extracted fields across papers and inspect every populated cell against stored source text.",
    why: "The table keeps each value tied to its quote, page or section, and review status.",
    approval: "Critical fields need a person's verification before G4 can be approved.",
  },
  verification: {
    what: "Compare each extraction with its stored PDF and confirm every critical field.",
    why: "Human checks make sample sizes, measures and effects accountable before synthesis.",
    approval: "G4 opens only after every included paper's current extraction is verified.",
  },
  write: {
    what: "Write a manuscript section. Every sentence records who wrote it: typed by you, pasted, or from an AI suggestion.",
    why: "Authorship is kept for the writing record and the provenance report. Nothing is deleted: every save adds a version you can restore.",
    approval: null,
  },
  figures: {
    what: "Draw a conceptual framework or methodology flowchart from your own manuscript or proposal.",
    why: "Every element stays tied to a quote from your document, and the record shows which AI proposed it and who accepted it.",
    approval: "An AI proposal becomes a figure only when a person accepts it.",
  },
  gaps: {
    what: "Curate evidence-backed literature gaps, draft research questions, and review advisory FINER criteria.",
    why: "Make the human's reasoning about relevance, novelty, theory, and evidence explicit.",
    approval: "G5 and G6 remain human decisions; FINER is advisory only.",
  },
  ask: {
    what: "Ask a research question answered from saved context and sources.",
    why: "Every run records its plan, inputs, model and prompt version.",
    approval: "Answers citing unverified sources fail.",
  },
  approvals: {
    what: "Approve or reject gates, move the project forward, or go back a stage.",
    why: "Nothing passes a gate without a person's decision.",
    approval: "Per gate (shown on each).",
  },
  team: {
    what: "See who is on the project and their role.",
    why: "Roles decide who edits and who approves.",
    approval: "Owner manages members.",
  },
  activity: {
    what: "The append-only audit trail of every change.",
    why: "Accountability: who did what, when, with which model.",
    approval: null,
  },
};

function gate(summary, code) {
  return (summary.gates || []).find((g) => g.code === code);
}

export function stepStatus(stepId, summary) {
  switch (stepId) {
    case "scope": {
      const g1 = gate(summary, "G1");
      const hasQuestion = (summary.context || []).some((item) => item.kind === "question");
      if (g1?.status === "approved") return { status: "done" };
      if (hasQuestion) return { status: "attention" };
      return { status: "todo" };
    }
    case "criteria": {
      const criteria = summary.criteria;
      const seedCount = (summary.seeds || []).length;
      if (criteria?.locked) return { status: "done" };
      if (criteria && criteria.problems?.length === 0) return { status: "attention", count: seedCount || undefined };
      return { status: "todo", count: seedCount || undefined };
    }
    case "search": {
      const g2Approved = gate(summary, "G2")?.status === "approved";
      const anyRun = (summary.searches?.searches || []).some((s) => (s.versions || []).some((v) => v.run_at));
      if (g2Approved && anyRun) return { status: "done" };
      const blocked = (summary.searches?.pending || []).filter((p) => p.blocked_by_gate === "G2").length;
      if (blocked > 0) return { status: "attention", count: blocked };
      return { status: "todo" };
    }
    case "results": {
      const identified = summary.prisma?.identification?.identified || 0;
      const flagged = Boolean(summary.knownItems?.flagged);
      if (identified > 0 && !flagged) return { status: "done" };
      if (flagged) return { status: "attention" };
      return { status: "todo" };
    }
    case "sources": {
      const sources = summary.sources || [];
      if (sources.length === 0) return { status: "todo" };
      const unverified = sources.filter((s) => !s.metadata_verified).length;
      if (unverified === 0) return { status: "done" };
      return { status: "attention", count: unverified };
    }
    case "evidence":
    case "verification":
      return { status: "info" };
    case "ask": {
      const runs = summary.runs || [];
      if (runs.length === 0) return { status: "todo" };
      const latest = runs[0];
      if (latest.status === "completed") return { status: "done" };
      if (["failed", "needs_sources", "needs_configuration"].includes(latest.status)) return { status: "attention" };
      return { status: "todo" };
    }
    case "approvals": {
      const next = summary.stage?.next || [];
      const pendingDecidable = next.filter((option) => {
        const g = option.gate && gate(summary, option.gate);
        return g && g.status === "pending" && g.can_decide;
      }).length;
      const stale = (summary.staleArtifacts || []).length;
      const count = pendingDecidable + (stale > 0 ? stale : 0);
      return count > 0 ? { status: "attention", count } : { status: "info" };
    }
    case "team":
    case "activity":
    case "overview":
      return { status: "info" };
    default:
      return { status: "info" };
  }
}

// The research-path guide (GET /api/guide, app/guides/journey.toml) is the same for every project, so it is
// fetched once and kept in ctx.cache. `request` is passed in to keep this module free of fetch/DOM code.
export async function loadGuide(ctx, request) {
  if (!ctx.cache.guide) ctx.cache.guide = await request("/api/guide");
  return ctx.cache.guide;
}

// The stage(s) whose work each screen does (frontend constant, same pattern as NO_SCREEN_STAGES). A screen is
// available when any mapped stage appears in the project's chain (GET /stage); screens with no mapping belong
// to every type.
export const SCREEN_STAGE = {
  scope: "scoped", criteria: "search_planned", search: "search_planned", results: "retrieved", sources: "retrieved",
  screen: "screened", evidence: "extracted", verification: "extracted", gaps: ["gaps_selected", "framework"],
  ask: "synthesized", write: "drafted",
};
// `chain` is the GET /stage shape: [{stage, gate, label}]. An empty or missing chain hides nothing.
export function screenInChain(stepId, chain) {
  const stage = SCREEN_STAGE[stepId];
  if (!stage || !chain?.length) return true;
  const alternatives = Array.isArray(stage) ? stage : [stage];
  return chain.some((item) => alternatives.includes(item.stage));
}

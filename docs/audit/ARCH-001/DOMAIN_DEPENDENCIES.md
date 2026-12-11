# Domain boundaries and dependencies (ARCH-001)

Date: 2026-12-07 · Basis: AST import-graph scan (read-only, results held outside the repo), plus reads of `main.py`, `models.py`, `task_*`, `stage_*`, `gates.py`, guards, `routers/screening.py`.

## 1. Measured import graph

| Metric | Value |
|---|---|
| Modules | 299 (`backend/app`) |
| Top-level import edges | 1,281 (+10 lazy, in-function) |
| Fan-in | `app.models` 158, `audit` 89, `database` 83, `dependencies` 70, `config` 62, `connectors.base` 30, `agent.llm` 25 |
| Fan-out | `main` 79, `task_handlers` 41, `routers.screening` 24, `routers.sources` 24, `routers.documents` 20, `agent.executor` 19, `exit_conditions` 18, `figure_correct_task` 18; router average 8.2 |
| Router direction | No non-router module imports `routers`; one router-to-router import (`uploaded_documents` -> `sources`) |
| Cycles | One strongly connected component: `models.py` imports 10 `*_guard` modules at the bottom, each imports models back; with lazy imports 17 modules (`audit`, `gates`, `stage_order`, `task_queue`, `task_registry`, `research_types`, `models`, guards), patched by in-function imports |

## 2. De-facto domains (inferred from table clusters; unenforced)

| Domain | Representative tables | Depends on |
|---|---|---|
| Identity and tenancy | `users`, `external_identities`, `projects`, `project_members`, `project_responsibilities` | - (root of every FK) |
| Workflow control | `gates`, `tasks`, `research_runs`, `artifacts`, `artifact_edges` | Tenancy |
| Literature / SLR | `sources`, `source_excerpts`, `screening_*`, `search_*`, `seed_*`, `snowball_runs`, `source_embeddings`, `clusters*`, `extractions`, `project_extraction_schemas`, `meta_analysis_plans`, `landscape_scan_runs` | Tenancy, Workflow, AI |
| Theory / ideation | `constructs`, `theories`, `conceptual_paths`, `claims`, `claim_evidence`, `gaps`, `research_questions`, `hypotheses`, `research_briefs`, `idea_briefs` | Tenancy, Literature (excerpts as evidence) |
| Quantitative analysis | `dataset_versions`, `analysis_plans`, `analysis_runs`, `robustness_checks`, `deviation_logs`, `exclusion_rules` | Tenancy, Workflow |
| Qualitative | `qual_excerpts`, `qual_suggestions`, `qual_codes` | Tenancy, AI |
| Writing / output | `documents`, `document_versions`, `figures*`, `manuscript_outputs`, `section_approvals`, `review_*`, `journal_candidates`, `submissions*`, `similarity_checks`, `provenance_reports` | Tenancy, Literature, Theory |
| Notes + AI governance | `notes*`, `ai_suggestions`, `ai_suggestion_events`, `ai_item_locks`, `audit_events`, `llm_usage`, `authorship_events`, `interpretation_*` | Everything (audit) |

Observation: every domain depends on `projects` (64 of 157 FKs) and on `audit`; there is no domain that can be lifted out without `Project`, `User` and `ProjectMember`. This is acceptable if "module" means "project-scoped capability", but not if modules must be reusable outside a project (e.g. a standalone literature module, a standalone qualitative coding tool).

## 3. Findings

**ARC-01 (Critical) One 84-table namespace, no table ownership.** Evidence: `models.py` single `Base`; 158 importers. Gap: no module can be extracted or versioned independently. Action: split `models.py` into per-domain model packages sharing a thin core (`Project`, `User`, `ProjectMember`); declare an owning module per table; keep one Alembic history. REFACTOR. (Stalled as plan task X.146 `[!]`.)

**ARC-02 (High) Domain boundaries are naming conventions only.** See table above; no import rules, no packages. Action: INVESTIGATE then REFACTOR (encode the cluster map as packages + import-linter contracts).

**ARC-03 (High) Business logic in routers.** Evidence: 221 Pydantic classes in routers vs 61 in `schemas.py`; 334 direct DB calls in routers; `routers/screening.py` 1,267 LOC (36 functions) contains queue building, adjudication, task orchestration, agreement report; domain `screening.py` only 362 LOC; router imports `task_handlers`. Gap: capabilities cannot be called from a CLI, an agent or another front end without HTTP-shaped code. Action: extract services (`screening_service`, queue, adjudication) leaving routers thin. REFACTOR.

**ARC-04 (High) `task_handlers.py` hub.** 739 LOC, fan-out 41, 21 handlers plus 1 in `arxiv_fulltext_task.py`; `task_runner` hard-imports handler modules for registration. Positive: `task_registry` is already a plugin point. Action: each domain owns and registers its handlers via one `register_all()` list. REFACTOR.

**ARC-05 (High) Hard-wired composition.** `main.py` 74 router includes; `project_lifecycle.py` hand-lists every model for deletion; `erasure.py` referenced likewise (inferred from a docstring). Adding a module edits at least `main.py` and `project_lifecycle.py`. Action: module manifest (routers, tables, handlers, retention/erasure hooks). ADD.

**ARC-06 (Medium) Guard pattern duplicated and bound to `models`.** 10 guards each re-implement listener + trigger DDL. The invariants are the system's accountability backbone. Action: RETAIN invariants; REFACTOR into a declarative guard registry (`append_only(table)`, `immutable(table, cols)`).

**ARC-07 (Medium) Stage/gate control well factored but stages are a hard-coded enum.** `stage_order.py` (68 LOC) single order source, per-project frozen chain, validated against 6 research-type TOMLs; `ProjectStage` is a 19-value SLR-flavoured enum, gate names fixed in code; a new methodology step needs an enum edit plus migration. Action: RETAIN design; make stage definitions data-driven. REFACTOR.

**ARC-08 (Medium) `exit_conditions.py` second hub.** 844 LOC, fan-out 18, imported by `stage_machine`. Probably where stage knows each domain's readiness (inference from fan-out). INVESTIGATE.

**ARC-09 (Medium) No contract or versioning layer.** No `/api/v1`, no payload schema versions, no domain events; `tasks.payload` is untyped JSON; `audit_events` is a write-only log, not a subscribable stream. Prompt versioning (`prompt_registry.py`, `evidence_synthesis.v1..v5`) is the model to copy. Action: internal outbox/event emitted by `audit.record`, versioned task payload types, `/api/v1` before external consumers. ADD.

**ARC-10 (Medium) Duplicated task -> run -> store patterns.** `*_task.py` (8), `*_run.py`/`*_runner.py` (6), `*_store.py` (5). `suggestion_store` + `ai_suggestions` already look like the unifying mechanism. Action: extract an "AI action" template (provenance, gate, lease, scrub, suggestion row). REFACTOR.

**ARC-11 (Low) `project_access` authorization.** 108-LOC dependency factory, 404/403/409 matrix; tested by role matrix. RETAIN. Gap: global to `Project`, not capability-scoped; role logic split across `dependencies.py`, `gates.GATE_APPROVER_ROLES`, ~15 inline `project_role` calls (SEC-08).

**ARC-12 (Low) ARC boundary.** `agent/arc_client.py` is the only place that knows ARC's wire format; vendored `backend/arc_retrieval/` (1,781 LOC) imports nothing from `app`. RETAIN. Risk: hand re-vendoring drifts; `CLAUDE.md` says never import ARC pipeline code, the vendored copy exists in-repo (asserted by tests, not imported). INVESTIGATE: move to its own repo/submodule.

**ARC-13 (Low) One executor, no tool framework.** `agent/executor.py` (816 LOC, `execute_research_run`) is the only agent-like component; bounded autonomy is expressed via gates, `exit_conditions`, `ai_controls`. INVESTIGATE when agent scope grows (see AI-14).

## 4. Existing extension points to reuse

1. `task_registry.register(...)` - handler plugin point with gate and lease semantics.
2. `prompt_registry` - versioned, checksum-pinned prompts.
3. `connectors/base.py` + `factory.py` - provider abstraction for sources.
4. `suggestion_store` - propose -> decide -> event lifecycle.
5. `research_types/*.toml`, `profiles/*.toml`, `privacy_profiles/*.toml` - data-driven configuration.
6. `audit.record()` - single write path for accountability events.

## 5. Duplicated logic found

- CSV formula-injection prefix list in four places (`replication_export`, `bibliometric_networks`, `routers/audit`, `evidence_matrix._safe`) (SEC-R10).
- `cohen_kappa` in `agreement.py` and `qual_coding.py`.
- Role checks inline in about 15 places (SEC-08).
- Guard DDL/listener boilerplate x10 (ARC-06).
- Task/run/store trios (ARC-10).

# Migration roadmap (ARCH-001)

Date: 2026-12-07 · Principle: evolve the existing monolith; no rewrite. Order is driven by (1) dependencies - what other work needs first, and (2) risk - ethical and data-protection exposure before feature breadth. This is a proposal for owner decision; **no task in `plan.md` was created or changed** (contributor rules require owner claims and `docs/decisions.md` entries for scope/priority changes). Effort sizes are relative (S/M/L), not estimates of time.

## Dependency view

```mermaid
flowchart TD
  P0[Phase 0 Verified baseline] --> P1[Phase 1 Governance foundations]
  P0 --> P2[Phase 2 Structural seams]
  P1 --> P3[Phase 3 Lifecycle capability]
  P2 --> P3
  P1 --> P4[Phase 4 Publication and preservation]
  P3 --> P4
  P2 --> P5[Phase 5 Platform hardening and extraction]
  P3 --> P5
```

Phases 1 and 2 can run in parallel by different contributors only if they do not both edit `models.py` (see risk R-3).

## Phase 0 - Verified baseline (prerequisite for everything)

| # | Work | Closes | Size | Why first |
|---|---|---|---|---|
| 0.1 | Run the full backend suite against a disposable PostgreSQL and record the result; reproduce localhost start (QA-08 blockers) | QA-08, unknowns U-1, U-2 | S | This audit could not run pytest; every later refactor needs a known-green baseline |
| 0.2 | Add ruff (+ gradual mypy on `gates`, `audit`, `agent`, `task_queue`), coverage reporting, gitleaks, Dependabot to CI | QA-03, SEC-04, SEC-19 | S-M | Cheap safety net before moving code |
| 0.3 | Rotate local `SESSION_SECRET`; decide on history purge for `extraction.cookies`; move cookie jars to temp dir | SEC-04 | S | Process hygiene, independent of code |
| 0.4 | Add an import-layering test (import-linter style) encoding today's graph as the baseline contract (no new cross-domain edges) | ARC-02 | S | Stops coupling growing while refactoring |
| 0.5 | Refresh `docs/traceability.md` snapshot and security-review stale claims | QA-07 | S | Docs match code before further audits |

Exit: green suite recorded, CI lint/secret gates on, layering baseline test in place.

## Phase 1 - Governance foundations (highest risk, blocks ethical use of data)

| # | Work | Closes | Depends on | Size |
|---|---|---|---|---|
| 1.1 | **AI egress choke point**: route every model/embedding call through one gateway enforcing `ai_involvement`, route and (later) data class; test that enumerates LLM constructors and fails on direct use | AI-2 (part), AI-7, SEC-03, AI-11, AI-6 (part) | 0.1 | M |
| 1.2 | **Data-sensitivity classification** on datasets, qual excerpts, transcripts, uploads, notes; standard-route AI refuses sensitive classes | AI-2, SEC-03 | 1.1 | M |
| 1.3 | **Participant and consent model** (participant pseudonym, consent scope, withdrawal event, cascade to derived data incl. AI exclusion) as a new owned module, new Alembic migration | AI-1, SEC-01 | 1.2 | L |
| 1.4 | **Purge/anonymise paths** per data class with tombstones; project deletion no longer blocked by mandatory audit rows | SEC-01 | 1.3 | M |
| 1.5 | **`ai_call` provenance record** (provider, model fingerprint, parameters, prompt hash, response hash, optional encrypted payload) linked from outputs | AI-8 | 1.1 | M |
| 1.6 | **Audit hash chain** + correlation/request id + typed `requested_by` + pre-execution authorization in worker | AI-3, SEC-11 | 0.1 | M |
| 1.7 | **AI action -> gate registry** and failing test for unregistered AI tasks/routes | AI-6 | 1.1 | S-M |
| 1.8 | Encryption at rest for sensitive classes (field/envelope) or enforced deployment attestation | SEC-02 | 1.2 | M-L |
| 1.9 | Compute AI disclosure from review state | AI-9 | 1.5 | S |

Exit: no sensitive-class text can reach a standard-route model; consent withdrawal demonstrably removes a participant's data from search, prompts and exports (test-proven).

## Phase 2 - Structural seams (composability without rewrite)

| # | Work | Closes | Depends on | Size |
|---|---|---|---|---|
| 2.1 | Extract services from routers, starting with `screening` then `sources`, `documents`, `notes`; routers become thin | ARC-03 | 0.1, 0.4 | M each |
| 2.2 | Module manifest (routers, tables, task handlers, retention/erasure hooks); `main.py` and `project_lifecycle.py` read it | ARC-04, ARC-05 | 2.1 (first slice) | M |
| 2.3 | Split `models.py` and `schemas.py` into domain packages with declared table owners; one `Base`, one Alembic history (revive X.146) | ARC-01 | 2.2 | L |
| 2.4 | Declarative guard registry | ARC-06 | 2.3 | S-M |
| 2.5 | Data-driven stage definitions from research-type TOML (no enum migration per new step) | ARC-07 | 2.3 | M |
| 2.6 | Internal outbox/events from `audit.record`; versioned task payload types; `/api/v1` prefix | ARC-09 | 2.2 | M |
| 2.7 | Provider interface + model registry (per-purpose routing, pinned snapshots) | AI-4 | 1.1 | M |
| 2.8 | "AI action" template (gate, lease, scrub, suggestion, provenance) | ARC-10 | 1.5, 1.7 | M |

Exit: a new module can be added by a manifest plus its own package without editing `main.py` or `project_lifecycle.py`.

## Phase 3 - Lifecycle capability (build on 1 and 2)

| # | Work | Closes | Depends on |
|---|---|---|---|
| 3.1 | UI steps for design/ethics, data, analysis, qualitative, submission over existing APIs | FEA-01 | 2.1 (APIs stable) |
| 3.2 | Ethics workflow: protocol, approval number, amendments, DMP lifecycle, bound to participant/consent module | FEA-09 | 1.3 |
| 3.3 | Quant analysis: widen plan menu; approved numeric-library image behind sandbox; resolve runtime topology (SEC-14); reliability/inferential tests | FEA-28, FEA-06, SEC-14 | 0.1, 1.2 |
| 3.4 | Qualitative: multi-coder, agreement (reuse `agreement.py`), memos, code hierarchy, case/attribute matrix | FEA-29 | 1.2, 1.3 |
| 3.5 | Mixed-methods integration artefacts (joint displays, strand linking) | FEA-30 | 3.3, 3.4 |
| 3.6 | Social-science profile depth (reporting guidelines, ethics variants, survey methodology) | FEA-31 | 3.2 |
| 3.7 | Gold sets (Cohen set for screening first) and scheduled eval job; block unevaluated text-sending prompts | AI-5, QA-02 | 0.1 |
| 3.8 | Browser E2E smoke suite (gates, citation block, stale-on-reopen, undo) | QA-01 | 3.1 |

## Phase 4 - Publication and preservation

Zenodo/OSF/ORCID/preprint adapters replacing 501 routes (FEA-23, FEA-27), gated by G-level approval and consent state; journal data source for matching; impact tracking beyond alerts. Depends on 1.3 (what may be deposited) and 3.x outputs.

## Phase 5 - Platform hardening and extraction

Authorization policy table and invite acceptance (SEC-08), notes membership recheck (SEC-06), `ALLOW_DEV_LOGIN` split (SEC-05), registration policy (SEC-09), shared rate limiter and per-user LLM limits (SEC-07), migration vs runtime DB roles and composite FKs (SEC-10), observability (SEC-12), per-user integration credentials (SEC-13), ARC repo/submodule decision (ARC-12), supply-chain scanning (SEC-19). Items SEC-05/06/09 are small and may be pulled forward opportunistically.

## Risks to the roadmap

| ID | Risk | Mitigation |
|---|---|---|
| R-1 | Refactoring (Phase 2) breaks accountability invariants (guards, gates) | Phase 0 baseline + mutation/regression tests on guards before moving code; keep invariants as RETAIN |
| R-2 | Consent migration (1.3) touches data already in `qual_excerpts`/datasets | New nullable owner link first, backfill under owner review, never edit applied migrations (new Alembic revision per `AGENTS.md`) |
| R-3 | Parallel edits to `models.py` conflict | Sequence 1.3 migration before 2.3 split or assign a single integration owner |
| R-4 | Scope inflation into new analysis engines | Reuse the sandbox; add approved images, not bespoke engines |
| R-5 | P0/P1 `[x]` rules require independent review | Route Phase 1 items through a different reviewer; do not self-accept |
| R-6 | Human gates must stay human | No automation of G1-G11 approvals; new gates default to owner approval |

## Unknowns that gate planning

U-1 backend suite pass state; U-2 reproducible localhost; U-3 production hosting (encryption at rest, TLS, DB roles); U-4 remote repo visibility (history exposure); U-5 owner decision on AGPL/`scholarly` dependencies; U-6 whether non-gated AI tasks (`section_draft`, `front_matter`, `figure_*`) are gated beyond route checks; U-7 target user count and org/team model (single researcher vs supervisor/institution); U-8 which social-science sub-disciplines and ethics regimes are in scope.

# Architecture gap analysis (ARCH-001)

Date: 2026-12-07 · Target: end-to-end Research Operating System for individual social-science researchers (qualitative, quantitative, mixed), composable reusable modules, hybrid AI with bounded agent autonomy, researcher accountability and ethical governance. Detailed findings live in the companion documents; this file consolidates them against the target. Maturity ratings are judgement based on cited evidence.

## 1. Target-attribute scorecard

| Target attribute | Maturity (0-5) | Evidence summary |
|---|---|---|
| Individual researcher as primary user | 3 | Project-centred, single-researcher workbench with optional team roles; integration credentials server-wide (SEC-13); no org/admin layer |
| Social-science first | 2 | Six discipline profiles are config only; no survey methodology, no social-science ethics content, narrow stats (FEA-28, FEA-31) |
| Qualitative | 2 | Single-coder AI-assisted coding + codebook; no multi-coder/agreement/memos (FEA-29) |
| Quantitative | 2 | Real sandbox, but descriptives + correlations only; no UI (FEA-28, FEA-06) |
| Mixed methods | 1 | Stage relabel only (FEA-30) |
| Literature-to-writing pipeline | 4 | Strongest area, real, tested, gate-controlled (FEA-03, FEA-21) |
| Composable modules | 2-3 | Layered monolith; one schema; hubs; no contracts (ARC-01..10) |
| Hybrid AI, bounded autonomy | 3 | Strong suggestion/approval design; provider lock-in; autonomy limits implicit (AI-4, AI-6, AI-14) |
| Researcher accountability | 4 | Gates, append-only audit, per-item locks, citation blocking; no tamper evidence (AI-3) |
| Ethical governance | 1-2 | Account-level privacy only; no participant/consent/withdrawal/classification (AI-1, AI-2, SEC-01) |
| Engineering quality | 3 | Strong DB-backed test discipline; no lint/types/coverage/E2E; AI quality unmeasured (QA-01..03) |

## 2. Consolidated gaps (priority order)

| Gap | Sev | Source findings | Disposition |
|---|---|---|---|
| G-01 Participant, consent, withdrawal and sensitive-data classification model absent | Critical | AI-1, SEC-01, AI-2, SEC-03 | ADD |
| G-02 No encryption at rest / data-class retention and purge | High | SEC-02, SEC-01 | ADD |
| G-03 AI egress not governed by data class; no single AI policy gateway | High | AI-2, AI-7, SEC-03, AI-11 | REFACTOR + ADD |
| G-04 AI outputs not replayable; provider coupling | High | AI-8, AI-4 | ADD + REFACTOR |
| G-05 No AI quality evidence (empty gold sets); P0/P1 acceptance contradicted | High | AI-5, QA-02, QA-08 | ADD / INVESTIGATE |
| G-06 Gate coverage of AI actions not systematically enforced | High | AI-6 | ADD |
| G-07 Audit log not tamper-evident, lacks correlation id, some free-text payloads | High | AI-3, SEC-11 | ADD |
| G-08 One namespace, no table ownership, router-resident logic, hub modules | Critical (composability) | ARC-01, 02, 03, 04, 05 | REFACTOR |
| G-09 No API/event/payload contracts or versioning | Medium | ARC-09 | ADD |
| G-10 Lifecycle UI missing for design, ethics, data, analysis, qualitative, submission | High | FEA-01 | ADD |
| G-11 Analysis capability too narrow; qual workflow incomplete; no mixed integration | High | FEA-28, 29, 30 | REFACTOR / ADD |
| G-12 Submission/deposit/DOI placeholders (501) | Medium | FEA-23, 27 | ADD |
| G-13 Authorization single-level; stale note access; dev login and open registration | Medium | SEC-05, 06, 08, 09 | REFACTOR |
| G-14 No lint, types, coverage, browser E2E, secret/SAST scanning | High | QA-01, 03, SEC-04, SEC-19 | ADD |
| G-15 Doc drift (traceability, security review, DEPLOYMENT) | Medium | QA-07, SECURITY section 5 | REFACTOR |

## 3. Component disposition

### RETAIN
- `dependencies.project_access` and `tests/test_role_matrix.py`.
- `gates.py`, `routers/gates.py::decide_gate`, `stage_order.py`, `stage_machine.py` (stages become data-driven, see REFACTOR).
- `audit.py` single write path and `audit_guard.py` triggers (extend with hash chain).
- The ten guard invariants (`claim_guard`, `audit_guard`, `excerpt_guard`, ...).
- `executor` citation blocking, `citation_verifier`, `ledger` provenance, `untrusted_text`, `answer_guard`.
- `suggestion_store` / `ai_suggestions` lifecycle, `ai_item_locks`, `ai_controls` (route and involvement toggles).
- `prompt_registry` and checksum tests; `evals/` harness.
- `task_registry` / `task_runner` leases and gate re-check.
- `connectors/*` abstraction, `safe_fetch.py`, `object_storage.py`, `analysis_runner` sandbox flags.
- `arc_client.py` boundary.
- `replication_export`, `provenance_report`, `obsidian_export`, `personal_data_export`, `privacy_profiles`.
- Screening, PRISMA, dedupe, snowball, evidence matrix, writing/editor stack, `design_tools`, `interpretation`.
- DB-backed pytest harness (`conftest.py`), CI single-head and migration round-trip, frontend logic/DOM separation and Node tests.

### REFACTOR
- `models.py` / `schemas.py` into per-domain packages with a thin shared core (ARC-01, X.146).
- `routers/screening.py`, `sources.py`, `documents.py`, `notes.py`: extract services (ARC-03).
- `task_handlers.py` hub into domain-owned registrations (ARC-04); `main.py` and `project_lifecycle.py` driven by a module manifest (ARC-05).
- `agent/llm.py` / `embeddings.py` into a provider interface and model registry (AI-4, AI-11).
- `ai_controls` into one policy gateway enforcing involvement per action class (AI-7).
- Guard modules into a declarative registry (ARC-06); `ProjectStage` enum into data-driven stages (ARC-07).
- `ai_disclosure.py` to compute review status (AI-9).
- `analysis_plan.py`, `analysis_runner.py`, `meta_analysis.py`, `bibliometrics.py`, `transcripts.py`, `ethics_pack.py`, `qual_coding.py` (FEA items).
- Authorization policy table, notes membership recheck, dev-login separation, rate limiter (SEC-05..09).
- `codebook.py` rename; CSV-safety helper consolidation; docs drift.

### ADD
- Participant/consent/withdrawal module and data-sensitivity classification with outbound AI gate.
- Field/envelope encryption for sensitive classes; purge and tombstone paths.
- `ai_call` provenance record and audit hash chain.
- AI action -> gate registry with enforcement test.
- Gold sets and an eval job; browser E2E; ruff/mypy/coverage; gitleaks/CodeQL/Dependabot/image scan.
- Event/outbox and versioned payloads, `/api/v1`.
- UI steps for design/ethics, data, analysis, qualitative, submission.
- Broader statistics (inferential, reliability), multi-coder qualitative workflow, mixed-methods integration artefacts.
- Deposit/DOI adapters (Zenodo/OSF/ORCID), per-user integration credentials, request/trace observability.

### RETIRE
- No whole component warrants retirement. Candidates for retirement once replaced: hand-maintained delete lists in `project_lifecycle.py`; duplicated CSV prefix lists; standalone `qual_coding.cohen_kappa`; stale `docs/traceability.md` snapshot rows; `local_e2e.cookies`/`extraction.cookies` workflow of storing cookie jars in the repo root.

### INVESTIGATE
- Vendored `backend/arc_retrieval/` (drift, AGPL PyMuPDF, `scholarly`, location) (ARC-12, QA-06).
- `exit_conditions.py` coupling (ARC-08); the 14 unannotated broad catches (QA-05); whether non-gated AI tasks (`section_draft`, `front_matter`, `figure_*`) enforce gates beyond route checks (AI-6).
- Default-on screening auto-exclude (AI-10); lexical citation linking (AI-13); instrument module and reporting-checklist coverage (FEA-08, FEA-22); analysis sandbox runtime topology (SEC-14); DB role privileges and encryption at rest in the target deployment.

## 4. Do-not-reinvent notes

The accountability machinery (gates, append-only audit, suggestion lifecycle, citation blocking, item locks) is what a Research OS needs and is already in place. The Research OS evolution is predominantly: (a) a governance layer around data classes and consent that does not yet exist, (b) carving the existing code into owned modules with contracts, and (c) filling the non-literature lifecycle domains behind the existing gate/provenance primitives.

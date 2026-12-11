# Feature inventory against the research lifecycle (ARCH-001)

Date: 2026-12-07 · Basis: implementation read by scouts plus test-file presence by filename. **"Verified" here means a dedicated test file exists and the logic is real, not that I ran the tests** (pytest was not run; see `TESTING_QUALITY_AUDIT.md`). Classes: Implemented & verified (IV), Implemented but unverified (IU), Partial (P), Placeholder (PH), Missing (M), Deprecated (D). No deprecated capability was identified.

## 1. Cross-cutting facts

- UI covers the literature + writing + approvals workbench only. Domains 3-8 are largely **API-only** (FEA-01).
- Statistics: pure standard-library Python. No numpy/scipy/pandas/statsmodels anywhere in `backend/app`.
  - `design_tools.py`: power/sample size (two means, one mean, two proportions, correlation, survey proportion; ANOVA/regression via exact noncentral-F search; others normal approximations per its own note).
  - `meta_analysis.py`: correlations only (Fisher z, fixed + DerSimonian-Laird random effects, Q, I2).
  - `analysis_plan.py`: `TESTS = ("descriptives","correlations")`, script import allowlist `csv/hashlib/io/json/random/statistics/sys`.
  - `analysis_runner.py`: real Docker sandbox with hash checks; the analysis menu it runs is tiny.
- Qualitative: single-coder workflow with AI suggestions and a logged codebook (accept/rename/merge). No multi-coder flow, no wired inter-coder agreement, no memos, hierarchy, co-occurrence or case matrix.
- Mixed methods: `research_types/mixed_methods.toml` relabels the stage chain; no integration logic (joint display, convergence/triangulation, strand linking).
- Social-science depth: six discipline profiles (commerce, economics, English literature, management, psychology, social sciences) supply citation style, databases, methods list, reporting guideline - configuration only.

## 2. Capability table

| ID | Domain | Capability | Class | Evidence | Disposition |
|---|---|---|---|---|---|
| FEA-02 | 1 Discovery | Idea clustering, gap miner, landscape scan, idea brief | IV (UI partial) | `idea_clustering.py` (lexical Jaccard), `gap_miner.py` (rule-based), `landscape_scan.py`; tests `test_idea_clustering`, `test_gap_miner`, `test_gaps`, `test_landscape_scan`; UI `gaps.js`, `ask.js` | RETAIN |
| FEA-03 | 2 Literature | 10+ connectors, dedupe, screening (dual reviewer, adjudication), PRISMA, snowball, evidence matrix, thematic clusters | IV | `connectors/*`, `screening.py`, `dedupe.py`, `prisma.py`, `snowball.py`, `thematic_clusters.py` (seeded k-means, human labels only); UI search/screen/sources/criteria/evidence/results. Connectors, snowball, dedupe, prisma classified by size/tests/headers only | RETAIN |
| FEA-04 | 2 | Bibliometrics | P | `bibliometrics.py` 30 LOC (counts per year), `bibliometric_networks.py` 100 LOC; no UI | REFACTOR |
| FEA-05 | 3 Design | Design tools, methodology advisor, validity plan, measure library | IV, API-only | `design_tools.py` 348 LOC, `methodology_advisor.py`, `validity_plan.py` | RETAIN, ADD UI |
| FEA-06 | 3 | Analysis plan | P | descriptives + correlations only; no UI | REFACTOR |
| FEA-07 | 3 | Preregistration | P (draft only, by design) | `preregistration.py` builds AsPredicted/OSF drafts from stored RQs/hypotheses | RETAIN |
| FEA-08 | 3 | Instruments | P | `routers/instrument.py`, `measure_library.py` | INVESTIGATE |
| FEA-09 | 4 Ethics | Ethics pack | P | `ethics_pack.py` 100 LOC: stateless templates (consent, information sheet, DMP, IRB skeleton); nothing stored | REFACTOR |
| FEA-10 | 4 | Gates G1-G11 | IV | `gates.py`, `routers/gates.py`; tests `test_gates`, `test_gate_required_conditions`; UI `approvals.js` | RETAIN |
| FEA-11 | 4 | Privacy profiles, erasure, retention, personal-data export | IV (account-level only) | `privacy_profiles/{default,gdpr,dpdp}.toml`, `erasure.py`, `retention.py`, `personal_data_export.py` | RETAIN |
| FEA-12 | 5 Data | Datasets (CSV ingest, versioned cleaning, keyed pseudonymisation) | IV, API-only | `datasets.py`: 50k-row cap, SHA-256, immutable raw; no SPSS/Excel import | RETAIN, ADD |
| FEA-13 | 5 | Transcripts | P | `transcripts.py` 57 LOC, researcher-listed term redaction only; no PII detection, no transcription | REFACTOR |
| FEA-14 | 5 | Google Forms survey import | IU | `survey_google_forms.py`, mock-only test; no Qualtrics/REDCap/LimeSurvey | INVESTIGATE |
| FEA-15 | 5 | Uploaded documents, object storage | IV | PDF/DOCX text extraction, magic-byte checks, `object_storage.py` (local/S3); no OCR, no AV scan | RETAIN |
| FEA-16 | 6 Analysis | Analysis runner | IV, narrow | Digest-pinned image, no network, read-only FS, cap-drop ALL; **returns 503 in shipped compose topology** (no Docker CLI/socket) (SEC-14) | REFACTOR |
| FEA-17 | 6 | Meta-analysis | P | correlations only; no SMD/OR/RR, moderators, bias tests; API-only | REFACTOR |
| FEA-18 | 6 | Qualitative coding and codebook | P | `qual_coding.py`, `routers/qual_coding.py`; `QualExcerpt/QualSuggestion/QualCode`; AI via local participant-data route only | REFACTOR/ADD |
| FEA-19 | 6 | Interpretation (deterministic sign check vs literature) | IV | `interpretation.py` - no model judgement | RETAIN |
| FEA-20 | 6 | Robustness, notebook export | P / IU | `robustness.py` (Holm, re-run identity); `notebook_export.py` no test file by name | INVESTIGATE |
| FEA-21 | 7 Writing | Documents/editor, versions, citation verification, number/claim guards, figures, AI disclosure, CRediT | IV | `write.js`, `citation_verifier.py`, `claim_guard.py`, `ledger.py`, 12 `figure_*` test files; figures limited to conceptual framework/flowchart (Graphviz) | RETAIN |
| FEA-22 | 7 | Manuscript export, reporting checklists | IU (no UI) | `manuscript_export.py` 498 LOC, `reporting_checklists.py` 163 LOC hand-sourced lists; CONSORT/COREQ/SRQR coverage not confirmed | INVESTIGATE |
| FEA-23 | 7 | Journals, venue check, submissions | P | `journal_matcher.py` ranks researcher-supplied candidates only; `venue_check.py` owner-supplied predatory list; submissions status machine; ORCID/preprint/Zenodo/OSF routes return **501** | ADD |
| FEA-24 | 8 Preservation | Replication export | IV | `replication_export.py`: zip of per-table JSON/CSV, PRISMA, kappa, BibTeX, sha256 manifest | RETAIN |
| FEA-25 | 8 | Obsidian export, provenance report | IV | `obsidian_export.py`, `provenance_report.py`; UI `activity.js` | RETAIN |
| FEA-26 | 8 | Alerts | P | `query_alerts.py` re-runs searches; `cfp_alerts.py` classifies researcher-supplied deadlines; no UI | RETAIN |
| FEA-27 | 8 | Data/code deposit, DOI minting | PH / M | `zenodo_enabled`, `osf_enabled` flags; 501 routes; `doi.py` is a 21-line normaliser | ADD |

## 3. Lifecycle coverage summary

| Domain | Backend | UI | Verdict |
|---|---|---|---|
| 1 Research discovery | Real | Partial | Strong for literature-driven gaps; no non-literature discovery (stakeholder, policy, data-driven) |
| 2 Literature discovery and synthesis | Real, extensive | Yes | Strongest domain; synthesis quality unmeasured (gold set empty, AI-5) |
| 3 Design and proposal | Real tools | None | API-only; analysis plan narrow |
| 4 Ethics and approvals | Gates real; ethics content templates | Gates only | No participant/consent model (AI-1, SEC-01) |
| 5 Data collection and management | CSV, transcripts, uploads | None | Narrow ingest; no consent-aware data classes |
| 6 Quant/qual analysis | Narrow quant; single-coder qual | None | Gaps FEA-28, FEA-29, FEA-30 |
| 7 Writing and publication | Strong writing; weak submission | Writing yes | Submission adapters missing |
| 8 Preservation and impact | Replication/provenance exports | Partial | No deposit/DOI; no impact tracking beyond alerts |

## 4. Notable gaps

- **FEA-01 (High) UI trails backend for domains 3-8.** Evidence above. Action: build design/ethics, data, analysis, qualitative, submission steps over existing APIs. ADD.
- **FEA-28 (High) Statistics far too narrow for quantitative social science.** No t-test/ANOVA/regression/chi-square/reliability/factor analysis/SEM/multilevel; no R/SPSS/Stata path. Action: widen menu and allow approved images with numeric libraries behind the existing sandbox. REFACTOR.
- **FEA-29 (High) Qualitative workflow incomplete.** `qual_coding.cohen_kappa` is standalone and unwired; `agreement.cohen_kappa` serves screening/evaluation only. Action: multi-coder assignment, agreement, memos, hierarchy. ADD.
- **FEA-30 (Medium) No mixed-methods integration.** Action: joint displays and strand linkage after FEA-28/29. ADD.
- **FEA-31 (Medium) Discipline depth thin.** Profiles hold defaults only. REFACTOR.
- **FEA-32 (Low) Naming collision**: `codebook.py` (dataset variable dictionary) vs `qual_coding.py` codebook. REFACTOR (rename).

## 5. Limits of this inventory

- Classification used code and test-file presence. I did not open `docs/traceability.md` to classify; it is stale (QA-07).
- Connectors beyond file listing, `snowball`, `dedupe`, `prisma`, `routers/instrument.py` were not read in depth.
- Owner walkthrough of 2026-12-05 reports AI extraction and AI gap suggestions "not operational" on the owner's local stack (66 `task.failed`); failures were recorded as failed and nothing was fabricated (doc). Runtime acceptance of AI features is therefore **unverified** (QA-08).

# Research AI: target architecture and migration plan (ARCH-001, second-level review)

Date: 2026-12-07 · Status: **proposal for owner decision** · Scope: document only. **No code, `plan.md` or `docs/decisions.md` change was made.** Per `AGENTS.md`, scope/priority changes need a durable `decisions.md` entry and task claims; the proposed entries are in §9.

Inputs reviewed, in this order: `MIGRATION_ROADMAP.md`, `ARCHITECTURE_GAP_ANALYSIS.md`, then `CURRENT_ARCHITECTURE.md`, `DATA_AND_AI_ARCHITECTURE.md`, `SECURITY_ETHICS_AUDIT.md`, `TESTING_QUALITY_AUDIT.md`, cross-checked against the code, `plan.md` and `docs/decisions.md`.

## 0. Method and limits

| Evidence class | Meaning in this document |
|---|---|
| **[V]** verified | I read the cited code/decision text in this review |
| **[I]** inherited | Taken from the ARCH-001 reports; not re-verified here |
| **[INF]** inference | Reasoned from code; not executed |

Not done: no `pytest`, Alembic, Docker or eval runs (the backend suite's pass state is still unknown, U-1). Nothing was sent to a model. This is a desk review, not a penetration test and not a compliance opinion (GDPR/DPDP/IRB not assessed).

## 1. Verdict

1. **The audit's direction is sound**: evolve the monolith, keep the accountability machinery, add a governance layer (participant/consent/data class/AI egress), then composability, then lifecycle breadth. Spot-checks of structural facts matched the code (84 tables, 119 migrations, 326 test files, ~339 route decorators vs reported 341, 72 `include_router` lines vs 74) [V].
2. **The roadmap's ordering has six defects** that would either damage working behaviour or contradict recorded owner decisions (§4, §5):
   - 1.8 (field encryption) and 1.4 (project purge) **reverse owner decisions** Q24 and Q23 without saying so.
   - 1.6 (inline hash chain) puts a per-project serialisation point on every write; it also delivers little while the app DB role can drop triggers (SEC-10 is Phase 5).
   - 3.1 (lifecycle UI) depends only on 2.1; it must also depend on 1.1-1.3, otherwise the UI invites participant data into a system without the controls.
   - 3.8 (browser smoke) is placed last but is the safety net for Phase 2; it belongs before it.
   - 3.7 "block unevaluated prompts" would disable 21 working features at once; it must be a ratchet.
   - The X.146 `models.py` split is sequenced after the first new tables (1.3), which maximises collision and re-work.
3. **Several recommendations are overstated or partly already satisfied** (AI-2 embeddings, AI-6 gates, AI-7, ARC-05, ARC-07, ARC-09). Details in §3.
4. **Priority framing needs one correction.** Phase 1 is a precondition for **participant data**, not for literature-review use. `decisions.md` already holds "no real participant data" until Q23/Q4 are settled. The most urgent item for *existing working functionality* is QA-08: the P0/P1 acceptance evidence is contradicted and the baseline is unrun.

## 2. Capabilities that must be preserved (non-regression contract)

Every phase below is accepted only if these still hold, proven by the named tests (existing unless marked NEW).

| # | Invariant | Where it lives [V unless marked] | Existing proof |
|---|---|---|---|
| P-1 | Gates G1-G11 approved only by humans via one path; stage machine cannot satisfy a gate | `gates.py`, `routers/gates.py::decide_gate`, `stage_machine.py` | `test_g3_status_guard`, `test_role_matrix` |
| P-2 | `audit_events` append-only at ORM and DB level | `audit_guard.py`, migration `0006` | `test_audit_append_only` [I] |
| P-3 | Ten guards (claim needs evidence, excerpts/notes/ledger/suggestion immutable) | `*_guard.py`, imported at bottom of `models.py` (deliberate cycle) | guard tests [I] |
| P-4 | Citation blocking and fail-closed bracket parsing | `agent/executor.py`, `citation_verifier.py`, `claim_guard.py` | executor tests [I] |
| P-5 | AI output is a pending suggestion; human decision; item locks | `suggestion_store`, `ai_item_locks` | suggestion tests [I] |
| P-6 | AI off / local route honoured; no silent fallback to third party | `ai_controls.llm_for_project`, `ensure_embeddings_allowed` | `test_ai_controls` |
| P-7 | Participant text reaches a model only through the local adapter | `agent/llm.py::for_participant_data`, `routers/qual_coding.py:103` | `test_ai_extraction`, qual tests [I] |
| P-8 | Every route role-checked; 404 non-member / 403 wrong role; archived = read-only | `dependencies.project_access` | `test_role_matrix` (iterates `app.routes`) |
| P-9 | Worker leases, gate re-check at claim, payload scrubbing | `task_registry`, `task_runner`, `task_queue` | `test_task_runner`, `test_task_queue_postgres` |
| P-10 | Prompt pinning `name@N` with checksum tests | `prompt_registry`, `test_prompts` | `test_prompts` |
| P-11 | One Alembic head; applied migrations never edited; round trip in CI | `scripts/check_alembic_heads.py`, CI | `test_migration_heads`, CI |
| P-12 | Safe fetch / object store / sandbox flags | `safe_fetch.py`, `object_storage.py`, `analysis_runner` | `test_arc_ssrf`, others [I] |
| P-13 | Loud failure: LLM/retrieval failure is recorded, never a placeholder result | task failure paths | milestone report: 66 `task.failed`, nothing fabricated [I] |
| P-14 | Frontend: strict CSP, no `innerHTML`, logic/DOM split | `web/` | 307 Node tests pass (audit ran them) [I] |
| P-15 | Existing projects, stage chains (`stage_plan_json`) and persisted data open unchanged | migrations, `stage_order.py` | NEW: populated-DB upgrade test (QA-04) |

**Rule for all phases:** additive migrations only (new nullable columns, new tables, backfill under owner review); no change to an existing guard's semantics without an owner decision (§8) and a test written first.

## 3. Validation of audit recommendations

Legend: **Sound** (adopt as written) · **Adjust** (right direction, change the mechanism) · **Overstated** (finding weaker than stated) · **Conflict** (contradicts a recorded owner decision) · **Defer** (low value now).

### 3.1 Governance and AI (DATA_AND_AI, SECURITY)

| Finding | Verdict | Review |
|---|---|---|
| AI-1 / SEC-01 participant, consent, withdrawal | **Sound** (Critical stands) | No participant/consent entity exists in `models.py` [V via grep: matches are config/templates]. Needed before real participant data. See §6.3 for design constraints. |
| AI-2 / SEC-03 egress by data class | **Sound, one nuance** | Confirmed: `for_participant_data` has one caller [V]; `llm_for_project` routes only on `project.ai_model_route`, never on data [V]. Nuance: embeddings are already refused on a local route (`ensure_embeddings_allowed`) [V], so "embeddings untagged" is partly mitigated for local-route projects; the residual gap is standard-route projects holding participant data. **Gateway must classify per call (purpose + inputs), not per project**: a blanket "project has participants, so no standard model" would block literature features of the same survey project (breaks working behaviour). |
| AI-3 / SEC-11 hash chain | **Adjust** | Mechanism as proposed is risky; see §5 item R-A. Prefer periodic sealing plus external anchor. Prerequisite: sanitise free-text payloads (gate `note`, project title) or they become permanent PII in a tamper-evident log. |
| AI-4 provider abstraction | **Sound, low urgency** | One adapter works. Do it when a second provider or per-purpose pinning is actually needed; keep the OpenAI-compatible adapter as the first implementation. |
| AI-5 / QA-02 gold sets | **Sound; raise priority** | A Cohen ADHD gold file already exists (`tests/gold/gold_set.cohen_adhd.json`) [V]; only `gold_set.json` is empty. Wiring it is cheap and unblocks evidence for plan items now `[!]`, and is the precondition for any model/provider change (AI-4). Move earlier. |
| AI-6 gate registry | **Adjust / Overstated** | Only six task types set `requires_gate`, all G2 [V]. But most AI actions are *suggestions* whose control is human accept (P-5), not a stage gate. A registry that **declares** each AI action's control (gate, suggestion-accept, or advisory) with a failing test for undeclared actions is sound. Do **not** convert declarations into new `requires_gate` enforcement wholesale: `task_queue.enqueue` refuses when the gate is unmet, which would stop `section_draft`, `front_matter`, `figure_*` that work today. Enforcement changes are per-action owner decisions (open item U-6). |
| AI-7 involvement enforced in few places | **Overstated** | `ensure_ai_on` is already inside `llm_for_project` [V], so `off` is central. Remaining gap is `suggestions_only` vs `full` (`workspace_ai.level_allows`). Fold into the gateway; size S. |
| AI-8 `ai_call` provenance | **Adjust** | Sound for hashes, parameters, model fingerprint. **Do not store raw prompts/responses by default**: `audit.py` states payloads never hold prompts/answers/source text [V], and raw payloads containing participant text become derived data that consent withdrawal must reach. Payload storage opt-in, non-sensitive classes only. |
| AI-9 disclosure computed from state | **Sound** | Low risk; user-visible text change needs a CHANGELOG bullet and updates to tests pinning the old wording. |
| AI-10 screening auto-exclude default | **Sound (INVESTIGATE)** | Owner decision, not engineering. |
| AI-11 embeddings key reuse | **Sound** | Small, independent; can ship early. |
| AI-13 lexical claim-excerpt link | **Sound (INVESTIGATE)** | A human-confirm step is the safe fix; an entailment model needs AI-5 evidence first. |
| AI-14 tool-use layer | **Sound (deferred)** | Correctly deferred. |
| SEC-02 / roadmap 1.8 field encryption | **Conflict** | `decisions.md` 2026-10-11 and 2026-10-19: encryption at rest **comes from the host** (GCP Cloud SQL + Cloud Storage, asia-south1), "not implemented in the app itself" [V]. Application-level encryption also breaks SQL search, pgvector use, guard triggers' diagnostics and replication export unless carefully designed, and adds key management without KMS. Recommendation: **replace 1.8 with a deployment attestation + startup/readiness check and CMEK evidence**; reopen field encryption only if the owner reverses Q24. |
| SEC-01 / roadmap 1.4 purge and "project deletion no longer blocked" | **Conflict, but the underlying risk is real** | `project_lifecycle.py` records the Q23 decision: refuse deletion rather than build a tombstone path [V]; Q23 also records "no stated retention limit is a weak position under GDPR/DPDP; revisit before any real participant data" [V]. So the owner must **amend Q23 explicitly**. Technical note: `audit_events.project_id` is not an FK and is already excluded from the cascade [V], so the `audit_events` entry in `_DIRECT_APPEND_ONLY_TABLES` blocks deletion more conservatively than the schema requires; the genuine blockers are `note_revisions`, `document_versions`, `ai_suggestion_events` and the ledger/schema tables. |
| SEC-04 history purge | **Adjust** | `AGENTS.md` forbids rewriting shared history. Recommend rotation (the cookie expires 2026-12-13; local `SESSION_SECRET` is 8 chars) and gitleaks; a purge needs explicit user authorisation and remote-visibility facts (U-4). |
| SEC-05/06/09 | **Sound, small** | Pull forward. |
| SEC-07, 08 | **Sound** | X.263 (invite consent) already exists on the board; reference, do not duplicate. |
| SEC-10 DB roles | **Sound; raise priority** | The audit's tamper-evidence (hash chain) is only as strong as the DB role: migration `0006` downgrade drops the append-only triggers [V], and the runtime role shares `DATABASE_URL` with migrations [I]. Pair with 1.6. |
| SEC-14 sandbox topology | **Sound (INVESTIGATE)** | Do not enable Docker-socket mounting; decide gVisor/Firecracker or a separate runner first. |
| SEC-16..20 | **Sound, Low** | Opportunistic. |

### 3.2 Architecture (CURRENT_ARCHITECTURE, GAP_ANALYSIS)

| Finding | Verdict | Review |
|---|---|---|
| ARC-01 split `models.py`/`schemas.py` | **Sound; resequence** | Already specified as X.146 with a re-export contract (unchanged imports, `alembic check` no diff, exported-name guard test), currently `[!]` blocked by collisions [V]. Mechanical and low-risk **if done first and alone**; high-collision if done after new tables land. |
| ARC-03 extract services from routers | **Adjust** | Fine as a strangler: extract only when a feature change touches that router. A standalone programme over a 1,267-LOC router with strong tests is risk without user value. |
| ARC-04/05 manifest | **Overstated (in part)** | `delete_project` is *not* fully hand-listed: direct children are removed by iterating `Base.metadata.sorted_tables` for any table with `project_id`; only indirect children are listed [V]. New participant tables with `project_id` are auto-covered; indirect children (e.g. anything keyed through a participant) need explicit handling. A manifest is useful later; an interim **test that every table is either project-keyed, indirect-and-listed, or declared exempt** is the cheap safeguard. |
| ARC-06 declarative guard registry | **Defer** | Guards work and are order-sensitive (cycle at the bottom of `models.py`). Refactoring them risks P-3 for no capability. |
| ARC-07 data-driven stages | **Defer** | `ProjectStage` is a native PostgreSQL enum `project_stage` [V]; changing it is a type migration on live data. Existing mechanism (per-project `stage_plan_json` from TOML) already added three research types (X.172) without enum changes. Revisit only when a stage outside the 19 is required. |
| ARC-09 outbox/events, `/api/v1` | **Defer** | No consumer exists. `/api/v1` would touch the frontend, service worker, Origin check and `test_role_matrix`. If needed, mount an alias alongside `/api`, never rename. Reconsider with Phase 4 adapters. |
| ARC-10 "AI action template" | **Adjust** | Worthwhile only as a thin helper once gateway (1.1), provenance (1.5) and declaration registry (1.7) exist; do not design first. |
| ARC-12 vendored `arc_retrieval` | **Sound (INVESTIGATE)** | Owner decision on AGPL/`scholarly` (U-5); also reconcile with the `AGENTS.md` ARC wording. |

### 3.3 Testing (TESTING_QUALITY)

| Finding | Verdict | Review |
|---|---|---|
| QA-08 acceptance contradicted | **Sound; first priority** | Confirmed: the report's own verdict reads "NOT VERIFIED - do not use the earlier acceptance assertion" [V]. Keep tasks `[?]`/`[!]`. |
| QA-03 ruff/mypy/coverage | **Adjust** | Adopt as **non-blocking baseline with ratchet** on changed files. A whole-tree autoformat would create a huge diff that collides with every branch. |
| QA-01 browser E2E | **Sound; resequence** | Needed before refactors, not after lifecycle UI. Start with smoke over the 19 existing steps. |
| QA-04 populated-DB migration tests | **Sound; raise** | Required for P-15 and for any 1.3 backfill. Add a policy: guard downgrades are dev-only. |
| QA-05, 07, 09, 10, 11, 12 | **Sound** | Opportunistic or doc work. QA-07 (stale traceability) is cheap and should land with Phase 0. |

## 4. Roadmap review: priorities and dependencies

### 4.1 Dependency defects

| ID | Roadmap statement | Problem | Correction |
|---|---|---|---|
| D-1 | 1.3 "new owned module" before 2.2/2.3 | No module/ownership mechanism exists yet; 2.3 split later collides (risk R-3 acknowledged but resolved the wrong way) | Run mechanical X.146 split **first** (Phase 0.6), then 1.3 lands in its own package |
| D-2 | 3.1 depends on 2.1 only | Data/qual/analysis UI exposes participant-data entry points before 1.1-1.3 | 3.1 split: literature-adjacent and design UI may proceed; data/qual/analysis UI depends on 1.1, 1.2, 1.3 |
| D-3 | 3.8 browser smoke after 3.1 | It protects Phase 2 refactors and the existing 19 steps | Move to Phase 0 (smoke over existing UI); extend after 3.1 |
| D-4 | 3.7 gold sets "block unevaluated prompts" | 21 prompts are `eval: none`, 2 `unevaluated` [I]; a hard block disables working features | Ratchet: new prompts must declare an eval; existing grandfathered with a dated expiry; CI warns |
| D-5 | 1.6 hash chain depends only on 0.1; SEC-10 in Phase 5 | Tamper evidence without role separation is weak | Couple 1.6 with SEC-10 role split or an external anchor |
| D-6 | 1.4 purge before 2.2 manifest | New tables need purge/erasure coverage | Interim cascade-completeness test (§3.2 ARC-04/05); no manifest required |
| D-7 | 1.5 depends on 1.1; 1.9 depends on 1.5 | Correct | Keep |
| D-8 | 3.7 gold sets independent of 2.7 | A provider/model change without evidence is the main AI regression risk | 3.7 (screening gold set at least) precedes 2.7 |
| D-9 | Phase 4 depends on 1.3 | Correct; also needs owner decision on deposit scope | Keep |

### 4.2 Priority defects

- Pull forward (cheap, independent): AI-11, SEC-05, SEC-06, SEC-09, QA-07, QA-04, screening gold-set wiring.
- Demote or defer: 1.8 (conflict), 2.4, 2.5, 2.6 (no consumer), 3.5 (needs 3.3/3.4 to exist and be validated).
- Participant-data readiness is a **gate on use**, not a build-order constraint for literature features. Keep literature-review users unblocked.

## 5. Damage-risk register (changes that could break working functionality)

| ID | Proposed change | How it could damage existing behaviour | Safeguard |
|---|---|---|---|
| R-A | Inline audit hash chain (1.6) | `audit.record` only `add`s to the caller's session [V]; a chain needs previous-hash read at flush. Concurrent transactions in one project either fork the chain or need `pg_advisory_xact_lock`, held until commit. Sync routes already hold a DB session across blocking LLM calls (SEC-12 [I]); a project lock would serialise or deadlock them. Sequences are not commit-ordered, so "previous row" is ambiguous. | **Sealing design**: append-only `audit_seal` rows produced by the worker, hashing events older than a safety horizon in a stable order, with the seal hash exported in the replication manifest. No hot-path lock. Pair with D-5. |
| R-B | Purge/anonymise path (1.4) | Derived participant text may live in immutable tables (`ai_suggestion_events.final_text`, document versions, notes). A redaction path inside guarded tables weakens P-2/P-3. | Primary participant tables (`dataset_versions`, `qual_excerpts`) have **no DB guard**, only API discipline [V]; purge them first. For guarded tables, prevent entry (classification at ingestion, exclude participant text from suggestions that persist `final_text`) before building a guard bypass; any bypass is a narrowly-scoped, audited, owner-approved SQL function with its own test. |
| R-C | `llm_for_project` gains data-class checks (1.1/1.2) | Existing projects with `human_participants=true` on standard route use literature AI today; a project-level refusal stops them. | Class is declared **per purpose**; existing purposes classed "bibliographic" so behaviour is unchanged; only calls that carry participant classes are refused on standard route. Characterisation test enumerating all current `llm_for_project` purposes (20 call sites [V]) before changing anything. |
| R-D | Enforce `requires_gate` on more AI tasks (1.7) | `task_queue.enqueue` rejects when gate unmet [V]; drafting/figure tasks stop working in projects before G2. | Declare first; enforce per action only with owner decision. |
| R-E | Worker pre-execution authorisation (1.6) | Queued tasks whose requester was removed fail; untyped `requested_by` rows in existing queue. | Apply only to tasks enqueued after cutover; missing field = legacy-allowed for a bounded window; recorded failure, not silent drop. |
| R-F | `models.py`/`schemas.py` split (2.3/X.146) | Import-cycle with guards; Alembic autogenerate drift; ~158 importers. | Re-export every public name; exported-name guard test; `alembic check` no diff; preserve guard import order; do first and alone in a quiet tree (X.146 own conditions). |
| R-G | Consent migration (1.3) | Backfill onto existing `qual_excerpts`/datasets. | New nullable owner link; no backfill without owner review; new Alembic revision; populated-DB test (QA-04). |
| R-H | ruff/mypy/gitleaks/Dependabot (0.2) | Blocking lint/format causes mass diffs and failed branches; Dependabot adds PRs against the one-task-one-PR rule. | Non-blocking first; ratchet on touched files; grouped weekly Dependabot; documented in `TESTING.md`. |
| R-I | Make existing disclosure text computed (1.9) | Tests/exports pin current wording. | Update affected assertions; CHANGELOG bullet. |
| R-J | Data-driven stages (2.5) | Native enum type change on existing rows. | Defer. |
| R-K | `/api/v1` (2.6) | Breaks frontend, SW, Origin check, role-matrix. | Defer; alias only. |
| R-L | Guard downgrades (QA-04) | `0006` downgrade drops audit triggers [V]. | Policy: dev-only; CI round trip keeps working on empty DB. |
| R-M | Human gates (roadmap R-6) | Any "gateway" that auto-approves. | Gateway only refuses/records; never decides. Retain P-1. |

## 6. Target architecture

### 6.1 Principles

1. Evolve the monolith; one PostgreSQL, one `Base`, one Alembic history. No services split.
2. Governance wraps AI and data; it never approves for the researcher.
3. Additive change; invariants P-1..P-15 are the contract.
4. Boundaries by convention first (packages, tests), tooling second (manifest), enforcement last.

### 6.2 Layers

```mermaid
flowchart TD
  UI[Vanilla-JS UI + E2E smoke] --> API[routers: thin, project_access]
  API --> SVC[domain services by area]
  SVC --> GOV[Governance: participants, consent, data class, purge]
  SVC --> AIG[AI gateway: involvement, route, data class, provenance]
  AIG --> PROV[Provider adapter: OpenAI-compatible / local]
  SVC --> DB[(PostgreSQL: one Base, guards, audit + seals)]
  GOV --> DB
  AIG --> CALL[(ai_call hashes)]
  SVC --> Q[(tasks)] --> W[worker: lease, gate recheck, authorization]
  CALL --> DB
  AUD[audit.record] --> DB
```

Areas (clusters already present, made explicit by packaging, not by new runtime): identity/tenancy; workflow control; literature/SLR; theory/ideation; quantitative; qualitative; writing/output; governance (new); AI governance.

### 6.3 New components and constraints

| Component | Design | Constraint |
|---|---|---|
| **AI gateway** | Extend `ai_controls.llm_for_project` (the existing choke point) to take a declared data-class set per call; one policy function covering off / suggestions_only / full / route / class. Test enumerates `OpenAICompatibleLLM(` constructors and embedding clients and fails on direct use outside the gateway/adapter. | Refuses and records; never approves. Existing purposes keep current behaviour (R-C). |
| **Data class** | Small enum (e.g. `bibliographic`, `project_internal`, `participant`, `sensitive`) on datasets, qual excerpts, transcripts, uploads, notes; default `bibliographic`/unset for existing rows so nothing changes until classified. | Additive column + default; no backfill without review. |
| **Participant / consent** | `participants` (pseudonymous id, project), `consent_records` (scope, version, status), `withdrawal` event; link from classed rows; derived-data cascade list including embeddings, suggestions, exports. | Own package after X.146; no change to guards; withdrawal exclusion enforced at read/export/prompt-build, purge for unguarded tables, enter-prevention for guarded ones (R-B). |
| **`ai_call` record** | Provider, model id/fingerprint, parameters, prompt name@version + file hash, input hash, response hash; optional payload only for non-sensitive classes. | Separate table from `audit_events`; retention independent. |
| **Audit seals** | Worker-produced append-only seal rows over horizon-aged events; export hash; payload hygiene first. | R-A; role separation (SEC-10) or external anchor. |
| **AI action declaration** | Registry: action -> control type (gate / suggestion-accept / advisory) + class; failing test for unregistered tasks/routes. | Declarative first (R-D). |
| **Encryption at rest** | Host-provided (CMEK/Cloud SQL/GCS) with attestation and readiness check; documented in `DEPLOYMENT.md`. | Per Q24. Field-level only if owner reverses. |

### 6.4 Explicit non-goals (this plan)

Rewrite, microservices, tool-using autonomous agent, enum-to-data stages, `/api/v1`, event bus, field-level encryption, new analysis engines (reuse sandbox), automation of any gate.

## 7. Revised migration plan

Sizes relative (S/M/L). Each item is its own task/branch/PR; P0/P1 need independent review.

### Phase 0: verified baseline and safety nets (everything depends on it)

| # | Work | Exit proof |
|---|---|---|
| 0.1 | Run full backend suite on a disposable PostgreSQL; reproduce localhost start; record result (closes U-1, U-2, QA-08 baseline) | Recorded pass/fail; failures triaged |
| 0.2 | CI: ruff (non-blocking ratchet), gitleaks, Dependabot (grouped), coverage report; mypy only on `gates`, `audit`, `agent`, `task_queue` | CI green; no whole-tree reformat |
| 0.3 | Rotate local `SESSION_SECRET`; cookie jars to temp dir. No history rewrite without explicit authorisation | Secret rotated; U-4 recorded |
| 0.4 | Import-layering test encoding today's graph | Test fails on new cross-area edge |
| 0.5 | Docs drift (traceability, security-review stale rows) | QA-07 closed |
| 0.6 | **X.146 split**, mechanical, first and alone | exported-name test; `alembic check` no diff; full suite unchanged |
| 0.7 | Characterisation tests for P-6/P-7 and for **every current `llm_for_project` purpose**; table-coverage test for `project_lifecycle` | Tests green before any gateway change |
| 0.8 | Populated-DB upgrade test (QA-04); browser smoke over the 19 existing steps (QA-01, minimal) | P-15 test; smoke in CI |
| 0.9 | Wire the Cohen ADHD set as screening gold set (evaluate-only, nightly/manual report) | Report published |

Exit: known-green baseline, characterisation tests, X.146 done.

### Phase 1: governance (precondition for **participant data**, not for literature use)

Order: 1.1 -> 1.2 -> (1.3 || 1.5) -> 1.4 -> 1.6+SEC-10 -> 1.7 -> 1.9.

| # | Work | Depends | Note |
|---|---|---|---|
| 1.1 | AI gateway with per-call data class; constructor-enumeration test; fold in AI-7, AI-11 | 0.7 | Size S-M (choke point already exists) |
| 1.2 | Data-class column + defaults; standard route refuses participant/sensitive classes | 1.1 | R-C |
| 1.3 | Participant/consent/withdrawal package; new Alembic revision; nullable links | 0.6, 1.2, **owner decisions D-3, D-4** | R-G |
| 1.4 | Purge/anonymise per class; project deletion policy | 1.3, **owner amends Q23** | R-B; `audit_events` blocker reviewed |
| 1.5 | `ai_call` hash record | 1.1 | Payload off by default |
| 1.6 | Audit payload hygiene, correlation id, typed `requested_by`, seals; DB role split (SEC-10) or external anchor | 0.1 | R-A, R-E |
| 1.7 | AI action declaration registry + test | 1.1 | Declarative; R-D |
| 1.9 | Disclosure computed from review state | 1.5 | R-I |
| 1.8 | Replaced by deployment attestation/readiness check for host encryption | none | Per Q24 |

Exit: no sensitive-class text reaches a standard-route model (test-proven); withdrawal removes a participant from prompts, search, exports and unguarded storage (test-proven); guarded-table handling documented and owner-approved.

### Phase 2: structural seams (opportunistic strangler)

2.1 service extraction only when a Phase 1/3 change touches the router (screening, sources, documents, notes); 2.2 module manifest once two areas exist as packages; 2.7 provider interface + registry only after 0.9 gives an eval to detect regressions; 2.8 AI-action helper after 1.5, 1.7. **Deferred:** 2.4 guard registry, 2.5 data-driven stages, 2.6 outbox and `/api/v1`.

### Phase 3: lifecycle capability

| # | Work | Depends |
|---|---|---|
| 3.1a | UI for design/ethics and submission over existing APIs | 0.8 |
| 3.1b | UI for data, analysis, qualitative | 1.1, 1.2, 1.3 |
| 3.2 | Ethics workflow bound to participant/consent | 1.3, D-6 |
| 3.3 | Quant analysis widening; resolve SEC-14 topology first | 1.2, owner topology decision |
| 3.4 | Qualitative multi-coder/agreement/memos | 1.2, 1.3 |
| 3.5-3.6 | Mixed methods, social-science depth | 3.3, 3.4, 3.2 |
| 3.7 | Further gold sets; prompt eval ratchet (D-4) | 0.9 |
| 3.8 | Extend browser smoke to new steps | 3.1 |

### Phase 4: publication and preservation (Zenodo/OSF/ORCID/preprint adapters; depends on 1.3, 3.x outputs, deposit-scope decision)

### Phase 5: platform hardening (SEC-05/06/09 may move earlier; SEC-07, 08, 12, 13, ARC-12, supply chain)

```mermaid
flowchart TD
  P0[Phase 0 baseline + X.146 + safety nets] --> P1[Phase 1 governance]
  P0 --> P2[Phase 2 opportunistic seams]
  P0 --> E[Early small items: SEC-05/06/09, AI-11, QA-07]
  P1 --> P3b[3.1b/3.2/3.4 participant-data lifecycle]
  P0 --> P3a[3.1a/3.7 literature-adjacent lifecycle]
  P2 --> P3a
  P3a --> P4[Phase 4 publication]
  P3b --> P4
  P1 --> P5[Phase 5 hardening]
```

## 8. Owner decisions required

| ID | Decision | Why now | Recorded position |
|---|---|---|---|
| D-1 | Amend Q23 to allow a participant/project purge path (or confirm refusal) | Blocks 1.4 | Q23 (2026-10-19): pseudonymise + keep audit; deletion refused by design; retention-limit risk open |
| D-2 | Confirm Q24 stands: host-level encryption only | Replaces roadmap 1.8 | Q24, Q13 (GCP asia-south1) |
| D-3 | Participant model scope: who is the data subject, withdrawal semantics, derived-data cascade | Blocks 1.3 | none |
| D-4 | Consent withdrawal vs append-only/immutable derived rows: prevent-entry only, or approved redaction function | Blocks 1.3/1.4 | none |
| D-5 | AI-10: screening auto-exclude default for high-stakes reviews | Behaviour | AI-10 |
| D-6 | Ethics regime scope (U-8) and DPDP/GDPR stance (not legal advice here) | Blocks 3.2 | Q13 note |
| D-7 | U-5 AGPL/`scholarly`; U-4 remote visibility for history exposure | Blocks 0.3 scope, ARC-12 | none |
| D-8 | U-6 gate enforcement per non-gated AI task | Blocks 1.7 enforcement | none |
| D-9 | SEC-14 sandbox topology (gVisor/Firecracker vs none) | Blocks 3.3 | none |

## 9. Board and decision-log handling (proposed, not applied)

Per `AGENTS.md`: claim tasks in `plan.md` before editing; one task per branch/PR; Alembic revisions new only; independent review for P0/P1.

Proposed `decisions.md` rows (append only, owner approval first): (1) adopt this plan with Phase 0 as prerequisite; (2) 1.8 replaced by host-encryption attestation (reaffirms Q24); (3) deferral of ARC-06/07/09 and `/api/v1`; (4) Phase 1 gates participant-data use, not literature use. Proposed new task lines: Phase 0.1-0.9, reusing existing IDs where they exist: X.146 (split), X.263 (invite consent), X.15/M2.9/M3.15 (AI quality). Duplicate/overlapping board items must be checked before claiming (QA-07 notes duplicate IDs).

## 10. Corrections to the ARCH-001 reports

| Report | Statement | Correction |
|---|---|---|
| ROADMAP | U-3 "production hosting unknown" | Decided: GCP Cloud SQL + Cloud Storage, asia-south1, host-level encryption (`decisions.md` 2026-10-19) [V]; remaining is confirmation of the actual mechanism |
| ROADMAP | 1.8 field/envelope encryption | Conflicts with Q24 |
| ROADMAP | 1.4 purge | Conflicts with Q23/`project_lifecycle` design; needs an explicit amendment |
| ROADMAP | 0.3 "history purge" | `AGENTS.md` forbids rewriting shared history without authorisation |
| ROADMAP | 3.1 depends on 2.1 | Must also depend on 1.1-1.3 for data/qual/analysis UI |
| ROADMAP | 3.8 after 3.1 | Move to Phase 0 |
| GAP / CURRENT | "project deletion is a hand-listed cascade" | Direct children are generic via `Base.metadata`; only indirect children are listed [V] |
| DATA_AND_AI | AI-2 "embeddings untagged" | `ensure_embeddings_allowed` already refuses local-route projects [V] |
| DATA_AND_AI | AI-7 | `off` already central in `llm_for_project` [V] |
| GAP | ARC-07 "no enum migration per new step" | `project_stage` is a native Postgres enum; the existing TOML-chain mechanism already avoids this for new types |
| CURRENT | 74 `include_router`, 341 routes | 72 lines / ~339 decorators by my count; immaterial, not re-derived exactly |

## 11. Not verified

Backend suite state; migration round trip on a populated DB; whether non-gated AI tasks enforce more than route checks (U-6); whether `task_runner` already rechecks membership; contents of prompt bodies; all [I] findings not named above (SEC-06 note recheck, SEC-07 proxy bucket, SEC-10 index counts, QA-05 catch sites). Treat those as audit claims until Phase 0 evidence exists.

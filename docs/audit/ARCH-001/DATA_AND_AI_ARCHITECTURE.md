# Data and AI architecture (ARCH-001)

Date: 2026-12-07 · Basis: code in `agent/`, `ai_controls.py`, `ai_item_locks.py`, `ai_disclosure*.py`, `ai_quality.py`, `prompt_registry.py`, `llm_usage.py`, `untrusted_text.py`, `answer_guard.py`, `suggestion_*`, `workspace_ai*`, `audit*.py`, `ledger.py`, `provenance_*`, `gates.py`, `evaluation.py`, `evals/`. Not run; nothing sent to any model. Unread: prompt TOML bodies, `number_citation.py` in depth, retention-job scope.

## 1. Data architecture

| Class | Storage | Protection in code | Gap |
|---|---|---|---|
| Account/identity | `users`, `external_identities` | Pseudonymisation on erasure (`erasure.py`), session epoch | Filed notes, owned projects remain after erasure |
| Bibliographic/source | `sources`, `source_excerpts`, embeddings (pgvector) | Verification, retraction flags, immutable excerpts (guard) | - |
| Research claims/evidence | `claims`, `claim_evidence` | Trigger refuses verified claim without evidence (`claim_guard.py`) | Lexical excerpt linking (AI-13) |
| Documents/manuscript | `documents`, `document_versions`, `ledger` spans | Span provenance (typed/pasted/`ai_edited`/`ai_suggested`) | - |
| Datasets | `dataset_versions.content` (Text), object store | SHA-256, immutable raw, keyed pseudonymisation op | Plaintext at rest; not tagged sensitive |
| Qualitative text | `qual_excerpts.text` (Text) | Local-model route for AI suggestions | Plaintext; sensitivity by caller convention |
| Notes (voice/photo/clip) | `notes*` | Immutable once filed (guard) | Sensitivity untagged |
| Participants / consent | **none** | - | AI-1 / SEC-01 |
| Audit | `audit_events`, `ai_suggestion_events` | ORM listener + Postgres triggers block UPDATE/DELETE/TRUNCATE | No hash chain (AI-3) |

71 JSON (not JSONB) columns hold structured payloads whose shape is validated by owning code. PostgreSQL only.

## 2. AI architecture

```mermaid
flowchart TD
  UI[Researcher action] --> Ctl{ai_controls: ai_involvement and route}
  Ctl -->|off| Stop[refuse]
  Ctl -->|standard| Std[OpenAICompatibleLLM -> external provider]
  Ctl -->|local| Loc[for_participant_data -> private-host local model]
  Std --> Clean[untrusted_text fencing + answer_guard]
  Loc --> Clean
  Clean --> Chk[citation / claim checks]
  Chk --> Sug[(ai_suggestions pending + events)]
  Sug --> Human{human accept / reject}
  Human --> Rec[(domain record + audit_events)]
```

Components:

- **Provider layer**: a single `OpenAICompatibleLLM` class posting to `{base}/chat/completions`; env config `LLM_API_BASE_URL/KEY/MODEL` and parallel `LOCAL_LLM_*`; temperature fixed at 0.1; 3 transient retries with Retry-After; schema-repair loop in `complete_json`; opt-in quota fallback to local (`LLM_QUOTA_FALLBACK_TO_LOCAL`, default false). Extraction has its own primary/fallback model settings. Embeddings client is separate and reuses `llm_api_key`.
- **"Agent"**: `agent/executor.py` builds a snapshot of verified sources/excerpts, asks for JSON, validates the answer against the snapshot, stores claims `verified=False`. ARC retrieval fetches sources over HTTP (cap 15/run). No tool schema, planner loop, function calling or step budget exists. Autonomy is bounded by design: one prompt per run, per-project token budget (`llm_usage.ProjectMeter`, default 0 = unlimited).
- **Controls**: per-project `ai_involvement` (off / suggestions_only / full) and `ai_model_route` (standard / local); per-item locks (`ai_item_locks`, callers filter before prompting, `create_suggestion` refuses locked targets); `PARTICIPANT_DATA_REQUIRES_LOCAL_MODEL=true` default; local URLs must be private hosts; `processors.py` builds a live register of outside services.
- **Prompt management**: 29-30 TOML prompts `name@N`, no "latest", checksum pins in `test_prompts.py`.
- **Gating**: G1-G11, one approval path `routers/gates.py::decide_gate` (role check, preconditions, conditional UPDATE); `task_runner` re-checks gate at claim; but `requires_gate` appears on 6 task types only, all G2.

## 3. Governance assessment

| Area | State | Evidence | Findings |
|---|---|---|---|
| Provider independence | Weak: one adapter, global config pair | `agent/llm.py`, `ai_controls.py` | AI-4 |
| Agent permissions/autonomy | Bounded by design; no declared per-agent allowlist/budget | `executor.py` | AI-14, ARC-13 |
| Human approval | Strong for gates; AI actions mostly suggestion-pending; screening auto-exclude can finalise without per-record review (10% sample, 0.9 confidence, kappa guard) | `gates.py`, `ai_quality.py`, `config.py` | AI-6, AI-10 |
| Source/citation traceability | Strongest area: unknown index, retracted, preprint-when-disallowed, unverified source all **block**; each cited sentence tied to one excerpt with stored quote; fail-closed on unparsable bracket forms | `executor._citation_problem`, `_store_cited_claims`, `claim_guard.py`, `citation_verifier.py` | AI-13 (lexical link) |
| Provenance of AI content | Partial: actor, model name, prompt name+version, input hash/snapshot; not temperature, rendered prompt, raw response, model fingerprint, prompt file hash | `suggestion_store`, `audit.record`, `executor` | AI-8 |
| External transmission | No PII detection/redaction on outbound path; sensitivity depends on call site using `for_participant_data` (only `qual_coding` does) | `agent/llm.py`, `untrusted_text.py` | AI-2, SEC-03 |
| Consent/withdrawal | No participant/consent entity; templates only | `ethics_pack.py`, `models.py` | AI-1, SEC-01 |
| Sensitive data protection | No encryption at rest; no data-class tags | - | SEC-02 |
| Research integrity | Fabrication blocking good; overclaim/bias/similarity warnings advisory; similarity checks project sources only; AI disclosure text asserts review unconditionally | `overclaim_check.py`, `similarity.py`, `ai_disclosure.py` | AI-9, AI-12 |
| Audit logging | Append-only at ORM + DB level; `audit.record()` commits with the change; no hash chain, no request id/IP; some payloads hold free text; `actor` free string | `audit_guard.py`, `audit.py` | AI-3, SEC-11 |
| Reproducibility | Prompt pinning, run `input_snapshot`, analysis seed + deviation log, replication zip with manifest sha256, schema revision, model/prompt versions seen. Missing: model seed/temperature per output, raw responses, fingerprints | `replication_export.py`, `analysis_plan.py` | AI-8 |
| AI quality evidence | Eval harness exists; gold set has 0 papers (Cohen ADHD set 69 papers exists); 2 baselines `unevaluated`, 21 `eval: none`; CI cannot detect a model change | `evals/`, `tests/gold/` | AI-5, QA-02 |

## 4. Findings (AI-)

| ID | Sev | Finding | Evidence | Action | Tag |
|---|---|---|---|---|---|
| AI-1 | Critical | No participant concept, consent state, withdrawal, pseudonym key or participant-level erasure | `models.py`; `erasure.py` users only; `UploadedDocument.withdrawn_at` withdraws a file not a person | Participant/consent/withdrawal module incl. AI exclusion on withdrawal | ADD |
| AI-2 | High | No outbound PII gate; `for_participant_data` called from one place; embeddings, assistant notes/context, datasets, uploads untagged | `agent/llm.py`, `untrusted_text.py` | Data-sensitivity tags + outbound gate refusing sensitive items on standard route; audit every `llm_for_project` caller | ADD/INVESTIGATE |
| AI-3 | High | Audit log not tamper-evident | `audit_guard.py`, `AuditEvent` | Per-project hash chain; anchor hash in export manifest | ADD |
| AI-4 | High | No provider abstraction or per-purpose model registry; model version unverified | `agent/llm.py`, `ai_controls.py` | Provider interface (`complete`, `embed`, capabilities, pinned snapshot) + registry | REFACTOR |
| AI-5 | High | No shipped prompt validated against a gold set | `evals/baselines.json`, `evals/README.md` | Gold sets for qual, synthesis, drafting; block release of unevaluated text-sending prompts | ADD |
| AI-6 | High | Gate enforcement for AI actions partial; no test that every AI task/route declares a gate | `task_registry.REQUIRED_GATES`, `task_handlers.py` | Registry of AI actions -> gate + failing test for unregistered | ADD |
| AI-7 | Medium | `suggestions_only` vs `full` enforced in few modules; others check only `off` | `ai_controls.ensure_ai_on`, `workspace_ai.level_allows` | One policy check inside `llm_for_project` | REFACTOR |
| AI-8 | Medium | Per-output provenance incomplete; replay impossible | `suggestion_store`, `executor` | `ai_call` record (provider, fingerprint, params, prompt hash, response hash, optional encrypted payload) | ADD |
| AI-9 | Medium | Disclosure statement asserts human review regardless of state | `ai_disclosure.py` | Compute from suggestion/review state; show unreviewed counts | REFACTOR |
| AI-10 | Medium | Auto-exclude can finalise AI exclusions without per-record review by default | `ai_quality.py`, `config.py:99-103` | Keep guard; decide whether default-on is acceptable for high-stakes reviews | RETAIN/INVESTIGATE |
| AI-11 | Medium | Embeddings client sends `llm_api_key` to a possibly different host; no local variant | `agent/embeddings.py:21-22` | Separate key + local embedding option | REFACTOR |
| AI-12 | Medium | Similarity check project-sources only; bias warnings advisory | `similarity.py`, `bias_warnings.py` | Optional external check with processor entry and consent | RETAIN/ADD |
| AI-13 | Medium | Claim-to-excerpt link is shared-word overlap; support not proven | `executor._linked_excerpt_id` | Entailment or human-confirm step before `verified=true` | INVESTIGATE/ADD |
| AI-14 | Low | No tool-use/step-budget layer (none needed today) | `executor.py` | Add tool allowlist, step/token caps, approval hooks only when agentic scope is added | ADD (deferred) |
| AI-15 | Low | Strong controls to keep: untrusted-text fencing, citation blocking, append-only events, item locks, claim triggers, loud-failure routing | files above | Preserve in any refactor | RETAIN |

# ARCH-001 owner-review pass: the nine decisions, classification, first tasks

Date: 2026-12-07 · Status: **review input for the owner; nothing here is approved.** Document only: `plan.md`, `docs/decisions.md` and code are unchanged. Source: §8 (D-1..D-9) of `RESEARCH_AI_TARGET_ARCHITECTURE_AND_MIGRATION_PLAN.md`, checked against `docs/decisions.md` and `plan.md` as read today. Evidence: **[V]** read in this pass; **[INF]** inferred.

## 1. Phase 0 blocker (preserved, not resolved)

**Backend test status is UNRESOLVED and is a Phase 0 blocker.** Nothing in this pass ran pytest, Alembic or Docker [V].

- The ARCH-001 audit did not run the suite (needs disposable PostgreSQL) [V: `TESTING_QUALITY_AUDIT.md` line 13].
- The board records green full runs (latest: 2026-12-03 X.277, 4,237 passed / 7 skipped, four workers) but also failing and contradicted ones (2026-12-01: one failure, then 4,222 passed; a 2-failure run from a shell error). QA-08: `milestone-reports/2026-12-05-independent-review-report-2026-12-05.md` states **"NOT VERIFIED — do not use the earlier acceptance assertion to close X.51, M2.11.9, or X.16"** [V]. `plan.md` still shows X.16 as `[x]` with a review note dated 2026-12-05 [V], so the board and the milestone report disagree.
- Exit for the blocker: one recorded run on **current HEAD** (disposable PostgreSQL, serial or per `docs/TESTING.md`), pass/fail counts and failure triage in a Work Log row, plus reconciliation of the X.16/X.51/M2.11.9 status with the milestone report. No new schema, task or refactor may be accepted as "unchanged behaviour" before this.

## 2. The nine decisions against the recorded log

| ID | Proposed | Existing record [V] | Relation | Needs approval? |
|---|---|---|---|---|
| D-1 | Amend Q23: allow a participant/project purge path, or confirm refusal | Q23: 2026-10-11 DPO consult, hard blocker for real users; 10-14 provisional pseudonymise; 10-18 no real users/participant data until DPO answers; 10-19 retain until owner deletes, erasure = pseudonymise + keep audit, owner signs off alone, **retention risk revisit before real participant data**; 10-21 X.4.7.7 audit notes kept forever, `audit_events` strictly append-only | **Amends** Q23 and X.4.7.7 if purge touches audit rows; "confirm refusal" is a no-op. The DPO reply is not recorded in `decisions.md`. | **Yes**, explicit, before 1.4. Not needed for Phase 0 or 1.1/1.2. |
| D-2 | Confirm Q24: host-level encryption only | Q24 10-11 host, not app; 10-19 Google Cloud SQL + Cloud Storage, asia-south1, mechanism "to be confirmed in console"; 10-21 organisation not yet created, deployment parked | **Reaffirms**; already decided. | **Reaffirmation row only** (one line). The attestation/readiness check stays unverifiable until the Google organisation exists. Roadmap 1.8 is dropped by this. |
| D-3 | Participant model: data subject, withdrawal semantics, derived-data cascade | Q4 (local model for participant data), M0.8.4 switch, X.4.7 (pseudonymise *users*, not study participants). No participant/consent entity decided [V grep]. | **New**; not covered. | **Yes**, blocks 1.3 only. |
| D-4 | Withdrawal vs append-only derived rows: prevent-entry only, or approved redaction function | X.4.7.7 and the ten guards; no decision. | **New**, interacts with D-1. | **Yes**, blocks 1.3/1.4. Decide together with D-1. |
| D-5 | AI-10 screening auto-exclude default for high-stakes reviews | M2.5 AI-exclude audit built; no decision on default found in `decisions.md` [V grep, no hits]. | **New** behaviour change. | **Yes**, independent of Phase 0/1; do not bundle. |
| D-6 | Ethics regime scope; DPDP/GDPR stance | Q13 10-19 note (India DPDP; EU participants GDPR); X.40 decision 5 (G7 content differs by type). Not legal advice. | Extends; no conflict. | **Yes**, blocks 3.2 only. |
| D-7 | U-5 AGPL/`scholarly`; U-4 history exposure | 2026-10-13 vendoring approved, overriding §1.6 rule 26; 2026-10-22 X.141 moved libraries to `requirements-arc.txt` and **left the AGPL/Scholar ToS question to the owner** (`security-privacy-review.md` §8). `AGENTS.md`: history rewrite needs explicit authorisation. | Two unrelated items bundled. U-5 is a genuine decision; U-4 is fact-finding (is the remote visible?) plus a per-action authorisation. | **Split.** U-5: yes. U-4: facts first; any rewrite needs its own explicit authorisation. Neither blocks 0.1 or X.146. |
| D-8 | U-6 gate enforcement per non-gated AI task | P-1, P-5; only six task types set `requires_gate`, all G2. | **New**, per action. | **Yes, per action**, blocks only enforcement in 1.7. The declarative registry needs no approval. |
| D-9 | SEC-14 sandbox topology | 2026-10-17 M5.3.3: Docker container chosen (pinned image, no network, no host env keys). | **Amends** that decision if gVisor/Firecracker/separate runner is chosen. | **Yes** (amendment), blocks 3.3 only. |

Result: 8 of 9 need an owner row (D-2 is a one-line reaffirmation); 2 are amendments of recorded decisions (D-1, D-9); D-3/D-4/D-5/D-6/D-8 are new; **none of the nine blocks Phase 0 or X.146**. The §9 rows (adopt plan, drop 1.8, defer ARC-06/07/09 and `/api/v1`, Phase 1 gates participant data) are a separate list of four; row (2) duplicates D-2, rows (1), (3), (4) also need owner approval before being appended.

## 3. Technical choices that do not need owner approval

Within existing invariants (P-1..P-15) and the 2026-10-17 "reversible defaults" practice; record in task Work Log rows, not `decisions.md`.

- Audit **sealing** by worker instead of an inline hash chain (R-A); no change to append-only semantics.
- Per-call data-class **gateway** inside `llm_for_project`, purposes classed `bibliographic` so current behaviour holds (R-C); constructor-enumeration test.
- `ai_call` stores hashes only, payload off by default (consistent with `audit.py`).
- Declarative AI-action registry with a failing test for undeclared actions (no new enforcement, R-D).
- Ruff/mypy/coverage/gitleaks as non-blocking ratchet; grouped Dependabot; import-layering test.
- Populated-DB upgrade test, cascade-completeness test for `project_lifecycle`, browser smoke over the 19 steps, Cohen ADHD set wired as screening gold set (evaluate-only; X.15 already treats it as optional quality measurement).
- Rotating the local `SESSION_SECRET` and cookie jars; docs drift (QA-07).
- Additive-only migration rule; nullable links; no backfill without owner review.

**Needs a log row even though it looks technical:** raising X.146 from `P3`. `plan.md` §1 requires a durable `decisions.md` entry for priority/scope changes [V]. Also 1.8 → attestation (D-2 row).

## 4. First implementation tasks: dependencies and acceptance

Recommended next milestone: **Phase 0 verification + X.146 preparation. No participant tables.** Reason: 1.3 depends on 0.6 (X.146), 1.2, D-3, D-4; creating tables first maximises collision with the split (D-1 in the plan, R-F), and none of those decisions exists.

| Task | Depends on | Acceptance |
|---|---|---|
| **0.1 Baseline** (blocker, first) | disposable PostgreSQL; no live DB (`AGENTS.md`) | Full run on current HEAD recorded in Work Log: counts, failures triaged, one Alembic head; X.16/X.51/M2.11.9 status reconciled with the milestone report. Closes U-1/U-2/QA-08 baseline. |
| **0.5 Docs drift (QA-07)** | none | Traceability and stale security-review rows corrected; duplicate IDs (X.227–X.234, per X.273) listed, not renumbered. Docs only. |
| **0.3 Secret rotation** | none; rewrite needs explicit authorisation | Local secret rotated; U-4 facts recorded; no history rewrite. |
| **X.146-prep** (no code move) | 0.1; owner log row for priority | Written inventory: exported-name set of `app.models`/`app.schemas`; importer count (~158); guard import order at bottom of `models.py`; `alembic check` baseline output; the **exported-name guard test written and passing against the unsplit modules**. Confirm preconditions: clean tree and no `[~]` task touching `models.py`/`schemas.py`. |
| **X.146 split** (0.6) | 0.1, X.146-prep; X.146 `[!]` blocker cleared | Exported-name test unchanged and green; `alembic check` no diff; one Alembic head; full suite counts equal to the 0.1 baseline; guard cycle and order preserved. One PR, done alone. |
| **0.7 Characterisation** | 0.1 (parallel with X.146 only after it merges) | Tests for P-6/P-7 and every current `llm_for_project` purpose (20 sites); table-coverage test for `project_lifecycle`; green before any gateway change. |
| **0.4, 0.8, 0.9** | 0.1 | Per plan §7; smoke and populated-DB test before Phase 2. |

### X.146 blocker facts [V]

- The `plan.md` line blames `[~]` X.147 (@codex, P0) and "7 uncommitted files" dated 2026-10-24; that is stale. Today `git status` shows only untracked `docs/audit/`. X.147's current status was not re-read in this pass; confirm before claiming.
- The task says "start only when the working tree is committed". The audit directory must be committed or excluded by the owner first (commits are manual).
- Claiming X.146 requires `[~]`, owner and UTC `since:` in `plan.md`; not done here.

## 5. Asks of the owner

1. Approve or amend, one row each, the §9 rows (1)–(4) and D-2 reaffirmation.
2. Approve the priority raise of X.146 (log row) so it can start after 0.1.
3. Decide D-1 and D-4 together only when Phase 1.3/1.4 is next; D-3 before 1.3; D-5, D-6, D-8, D-9 on their own schedules.
4. Split D-7 into U-5 and U-4.

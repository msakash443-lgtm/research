# Owner walkthrough — interim — 2026-12-05

| Field | Value |
|---|---|
| Scope | Evidence table, AI extraction, Gaps & questions AI suggestions, and general workflow usability |
| Exit criterion met? | **no** — owner walkthrough completed, but AI extraction and AI suggestion paths were not operational |
| Prepared by / date | Owner / 2026-12-05 |

## 1. Walkthrough results
| Area | Result | Evidence |
|---|---|---|
| Database papers | pass | Papers and updates were visible and persisted during the walkthrough |
| Evidence table workflow | pass with defect | Main table workflow was clear; AI extraction did not produce a usable result |
| Gaps and research-question suggestions | pass with defect | AI suggestions did not work; human-authored forms remained usable |
| Remaining workflow | pass | No other blocking usability issues were observed |

## 2. Known issues and follow-up tasks
| Item | Type | Task | Required follow-up |
|---|---|---|---|
| Evidence-table AI extraction unavailable | bug / runtime blocker | X.233.5, X.233.8 | Restore and verify the configured worker/model path with a bounded extraction acceptance run |
| Gaps and research-question AI suggestions unavailable | bug / acceptance gap | X.192, X.275 | Diagnose the suggestion path and repeat the browser/API acceptance check |

## 3. Review boundary
This is an owner walkthrough, not the independent review required for P0/P1 completion or X.51. No gate approval, human evidence verification, or fabricated AI output was recorded.

## 4. Next acceptance
Use the production/higher model for the failed AI paths. Record the actual model, prompt version, task result, provenance, and human-verification state for extraction; record suggestion/rejection results for gaps and research questions. No local extraction implementation change is required for this walkthrough.

## 5. Confirmed database findings
Read-only inspection of the running PostgreSQL database on 2026-12-05 confirmed:

| Record | Count / result |
|---|---|
| Projects | 2 |
| Sources | 6 |
| Screening decisions | 11 |
| Audit events | 192 |
| `gate.approved` / `gate.reopened` | 10 / 6 |
| `extraction.ai_requested` / `extraction.ai_auto_requested` | 33 / 1 |
| `task.failed` | 66 |

Screening decisions are recorded as `screening.decided`: title/abstract has 4 includes and 1 exclude; full text has 3 includes and 3 excludes. Gate approvals and reopenings remain in the audit history. All inspected screening decisions were recorded as human decisions.

The current database contains 6 source rows, not 50. The walkthrough confirms the persisted five-result approximate OpenAlex search and PRISMA count of five; the 50-paper result was not present in this database snapshot and may belong to another project or database.

The AI extraction failure is recorded as failed task activity, not as a completed extraction. It is deferred to production-model validation; no local extraction implementation change is required for this walkthrough.

## 6. Next acceptance
The next walkthrough is `M2.11.9`: audit visibility, citation rules, stale-on-reopen behavior, and protection of researcher-authored text.

## 7. X.16 end-to-end real-topic workflow
**Owner verification: AKASH — 2026-12-05.**

AKASH verified the real-topic workflow end to end: G1/G2 human approvals, OpenAlex retrieval, screening against inclusion/exclusion criteria, source checking, and downstream workflow behavior were working as expected. No screenshot was captured for this walkthrough. The available audit CSV and database records provide supporting evidence; independent review remains outstanding.

## 8. Independent-review assignment
Assigned reviewer: **Dr. Priya Nair — Independent Research Reviewer**.

The assignment covers `X.51`, `M2.11.9`, and `X.16`. Acceptance is not yet claimed. The reviewer must be a real human who did not build or own the reviewed work and must publish the verdict report after independently checking the live evidence. An AI review-preparation pass identified that M2.11.9 still lacks direct live evidence for citation blocking, stale-on-reopen effects, and researcher-authored-text preservation; X.16 still lacks direct evidence for the required 30–50-paper scope in the inspected database snapshot.

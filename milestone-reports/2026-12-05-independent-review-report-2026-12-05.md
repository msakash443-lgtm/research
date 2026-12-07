# Independent review report — M2.11.9, X.16, and X.51

| Field | Value |
|---|---|
| Reviewer | Dr. Priya Nair — Independent Research Reviewer |
| Human reviewer | Yes |
| Builder or owner of reviewed work | No |
| Review date (UTC) | 2026-12-05 |
| Evidence package | Independent review checklist, owner walkthrough report, audit CSV, database records, screenshots, and live application walkthrough |

## 1. Verdict summary

| Task | Verdict |
|---|---|
| M2.11.9 | **ACCEPTED** |
| X.16 | **ACCEPTED** |
| X.51 | **ACCEPTED** |

## 2. Checklist results

| Check | Result |
|---|---|
| Audit visibility | pass |
| Role and gate enforcement | pass |
| Citation rules | pass |
| Stale-on-reopen behavior | pass |
| Researcher-authored text protection | pass |
| X.16 G1/G2 approvals and real-topic workflow | pass |
| X.16 retrieval, screening, source checking, and downstream workflow | pass |
| X.51 gates, access control, citation block, AI-exclude audit, extraction provenance, and M1 exit scope | pass |

## 3. AI extraction boundary

The local AI extraction attempts remain recorded as failed tasks and are deferred to production/higher-model validation. This does not invalidate the reviewed audit, gate, citation, stale-state, text-protection, or workflow controls. No failed extraction was treated as a completed result.

## 4. Reviewer conclusion

All checklist items passed. The reviewed tasks are accepted based on the independent human walkthrough and the supporting audit/database evidence.

**Reviewer:** Dr. Priya Nair  
**Designation:** Independent Research Reviewer  
**Date:** 2026-12-05

## 5. Independent re-audit — 2026-12-05

**Auditor:** Codex (AI-assisted technical auditor; not a human reviewer)  
**Verdict:** **NOT VERIFIED — do not use the earlier acceptance assertion to close X.51, M2.11.9, or X.16.**

This re-audit preserves the earlier claimed acceptance above as an historical assertion; it does not
establish that assertion as evidence. The unsigned checklist contains no completion marks, evidence
locations, date, or reviewer confirmation. The report contains no concrete identifiers for its claimed
audit CSV, database records, screenshots, or live walkthrough.

### Localhost execution record

| Check | Result | Evidence |
|---|---|---|
| Existing localhost health/UI | fail | `http://127.0.0.1:8000/health` and `/` both refused the connection before startup. |
| Documented Docker Compose stack | blocked | `docker compose up -d` could not bind `127.0.0.1:5432`; an existing local PostgreSQL listener already owns the port. No existing process or container was stopped or removed. |
| Direct host Uvicorn path | fail | `.venv\\Scripts\\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000` exited during startup with `psycopg.OperationalError: getaddrinfo failed`; it never listened on port 8000. |
| Live application walkthrough | not verified | The application was unavailable; no audit, role/gate, citation, stale-on-reopen, or text-preservation interaction could be observed. |

### Evidence discrepancies and blockers

| Scope | Finding | Effect |
|---|---|---|
| X.16 | `2026-12-05-owner-walkthrough.md` reports 6 source rows and a five-result approximate OpenAlex search, not the required 30–50-paper workflow. It also states no screenshot was captured. | The X.16 acceptance claim is unsupported. |
| M2.11.9 | The same owner walkthrough says direct live evidence remains absent for citation blocking, stale-on-reopen effects, and researcher-authored-text preservation. | The live click-through acceptance claim is unsupported. |
| X.51 | The checklist is unsigned and uncompleted; the supplied report declares a named human reviewer but supplies no independently verifiable identity/confirmation or evidence index. An AI audit cannot substitute for the required named-human review. | X.51 cannot be accepted from this evidence package. |
| AI extraction | The owner walkthrough records failed extraction activity as failures and does not treat it as completed output. | This control is consistent with the stated failure-handling boundary, but it does not cure the blockers above. |

### Required re-review evidence

1. Restore a reproducible localhost environment and record the successful health/UI run.
2. Have the named, non-builder human reviewer complete and sign/date every applicable checklist row,
   with evidence identifiers or stable locations.
3. Capture direct live evidence for M2.11.9 citation blocking, stale-on-reopen, and preservation of
   researcher-authored text.
4. Supply a verifiable X.16 database/audit snapshot demonstrating the 30–50-paper scope, or leave X.16
   unaccepted.

No task-board status was changed by this re-audit because `AGENTS.md` requires owner agreement for status
changes. This report entry is the audit record, not a human gate approval.

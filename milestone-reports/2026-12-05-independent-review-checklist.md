# Independent review checklist

**Reviewer:** Dr. Priya Nair — Independent Research Reviewer  
**Review date (UTC):** __________________  
**Human reviewer:** Yes / No  
**Builder or owner of reviewed work:** No / Yes — if Yes, stop and reassign  
**Environment/project:** __________________  

## Review rules

- Review the running application and supporting records, not only a chat description.
- Do not use or record API keys, passwords, or other secrets.
- Record pass, fail, or not verified for every item.
- A failed AI task must remain failed; do not treat it as completed output.
- Do not approve gates or verify evidence as part of an AI action.

## A. M2.11.9 live walkthrough

### A1. Audit visibility
- [ ] Search request and completed search run are visible.
- [ ] Source checks and verification events are visible.
- [ ] Human screening decisions show actor, stage, decision, and reason.
- [ ] Gate approvals and reopenings show actor, timestamp, gate, and reason.
- [ ] AI requests show model and prompt version when applicable.
- [ ] Failed AI tasks remain recorded as failures with task/error information.
- [ ] Audit export contains timestamps, actors, actions, payload identifiers, and event IDs.
- [ ] Secrets, API keys, and full untrusted paper text are not exposed.

### A2. Role and gate enforcement
- [ ] Owner/researcher can perform the permitted walkthrough actions.
- [ ] An unauthorized role cannot approve or reopen a gate.
- [ ] A worker or AI action cannot approve a gate or create a human decision.
- [ ] Gate history is append-only and prior events remain visible.

### A3. Citation rules
- [ ] A citation opens the stored source text/PDF.
- [ ] A supported citation has a stored quote and source/page/section anchor where available.
- [ ] An invented or unmatched quote is rejected or marked “support not checked.”
- [ ] AI output cannot make an unsupported citation verified.
- [ ] Human confirmation is explicitly recorded before a flagged citation counts as supported.

### A4. Stale-on-reopen
- [ ] Approve a gate in a test project or approved walkthrough project.
- [ ] Create or identify downstream work after that approval.
- [ ] Reopen the earlier gate with a reason.
- [ ] Confirm downstream work is marked stale or blocked from being treated as current.
- [ ] Confirm the original approval and reopening remain in stage history/audit.
- [ ] Confirm re-approval is required before downstream work becomes current again.

### A5. Researcher-authored text protection
- [ ] Enter distinctive human text: `HUMAN-CHECK-2026-12-05`.
- [ ] Save it in a context item, criterion, note, or draft.
- [ ] Request an AI suggestion, critique, or refinement.
- [ ] Confirm the original human text is unchanged.
- [ ] Confirm accepting AI output creates a separate proposal/version/record.
- [ ] Confirm the audit trail records the human acceptance separately.

## B. X.16 end-to-end real-topic workflow

- [ ] Confirm the project/topic identity and environment.
- [ ] Confirm G1 approval before retrieval.
- [ ] Confirm G2 approval before the search run.
- [ ] Confirm the intended real-topic search criteria are stored.
- [ ] Confirm the required 30–50-paper scope from search records, source rows, or the exported audit/database evidence.
- [ ] Confirm duplicate handling and PRISMA/search counts.
- [ ] Confirm inclusion/exclusion decisions and reason codes.
- [ ] Confirm source metadata verification and stored full text for eligible papers.
- [ ] Confirm extraction/evidence workflow and human verification state.
- [ ] Confirm the M3 exit artifacts or report are present.
- [ ] Record any discrepancy between the stated paper count and database snapshot.

## C. X.51 review scope

- [ ] Gates and access control.
- [ ] Citation block and source verification.
- [ ] AI-exclude audit and human review boundary.
- [ ] Extraction schema/model provenance and failure handling.
- [ ] M1 exit evidence.
- [ ] Reviewer name, human/AI classification, date, and verdict recorded in the report.

## Evidence index

| ID | Evidence | Location / identifier | Result |
|---|---|---|---|
| E1 | Audit export | | |
| E2 | Gate/stage history | | |
| E3 | Citation test | | |
| E4 | Stale-on-reopen test | | |
| E5 | Human-text preservation test | | |
| E6 | X.16 search/PRISMA evidence | | |
| E7 | M3 exit evidence | | |

## Reviewer conclusion

- [ ] Accept
- [ ] Accept with listed non-blocking findings
- [ ] Not accepted — blocking findings listed below

**Blocking findings:**

1. 
2. 

**Reviewer signature/confirmation:** __________________  **Date:** __________________

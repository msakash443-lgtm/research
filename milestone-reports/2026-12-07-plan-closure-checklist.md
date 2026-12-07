# Plan closure evidence checklist — 2026-12-07

## Objective

Close the research-automation plan with verified implementation, required PostgreSQL/browser evidence, human approvals, independent review, and a duplicate-free task board. No task is marked `[x]` without acceptance evidence.

## Workstreams

| Workstream | Tasks | Owner | Evidence required | Status |
|---|---|---|---|---|
| Runtime and AI acceptance | X.233, X.233.5, X.233.8, X.233.11, M2.11.8 | Owner + Revathi | Authenticated extraction-sized run, eligible stored PDF, actual model/schema/task result, provenance, failure preservation, human-verification state | Blocked: corrected-model retry timed out after 900 seconds; bounded worker restart also timed out |
| Human-gated workflow | M2.11, M3.15, X.160, X.216, X.220, X.221 | Owner leads; Revathi captures | Live browser/API walkthrough, gate/audit/citation/stale-state evidence, owner decisions | Pending owner walkthrough |
| Wireframes and UI | M8.9, X.14, M8.10, X.227 | Revathi prepares/builds; owner and named acceptor approve | Scholar walkthrough, wireframe approval, Node tests, browser evidence, independent review | Pending human acceptance |
| Blocker resolution | All `[!]` tasks | Dependency owner | Resolved evidence, explicit blocker, or owner-approved drop recorded in plan/decisions | Pending owner/dependency decisions |
| Review backlog | All `[?]` tasks | Independent reviewers | Reviewer identity, non-builder verdict, focused evidence, Work Log row | Pending independent reviews |
| Board hygiene | X.234/X.274 duplicates, archive, header, Work Log | Revathi prepares; owner approves | Duplicate-free `plan_status.py`, archive output, current header/counts, preserved audit history | Complete |
| Lower-priority backlog | Remaining `[ ]` tasks | Assigned owner | Completion evidence, or explicit owner-approved `[!]`/`[-]` decision | Pending |

## Execution gates

- [ ] 1. Revathi prepares checklist, test data, reviewer packet, and runtime readiness report.
- [ ] 2. Owner supplies the eligible topic/PDF and performs the live model run; secrets remain in configuration only.
- [ ] 3. X.233.5 has a persisted successful extraction or a recorded, unresolved failure; no placeholder output is accepted. Current evidence: first task failed on model mismatch; corrected-model retry remained non-terminal for 900 seconds and health checks timed out.
- [ ] 4. Owner-present human walkthroughs are completed for the critical-path tasks.
- [ ] 5. M8.9 is approved before M8.10 implementation/acceptance.
- [ ] 6. Independent reviewers issue task-specific verdicts; builders do not self-accept.
- [ ] 7. Every `[?]`, `[!]`, and `[ ]` task receives `[x]`, `[-]`, or a documented owner-approved blocker state.
- [x] 8. Duplicate task IDs are reconciled without deleting historical audit records.
- [x] 9. Completed detail and old Work Log rows are archived; current counts and header date are updated.
- [ ] 10. Final verification passes:
  - `python scripts/plan_status.py --work-log 0`
  - `git diff --check`
  - required focused PostgreSQL, Node, browser, and human-review evidence is linked from the task lines or Work Log.

## Closure decision

**Plan closed?** No — pending the evidence and decisions above.

**Closure approver:** ____________________  **Date:** ____________________

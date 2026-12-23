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

## Progress update — 2026-12-08

- Independent review records were added for X.233.2–X.233.4, X.233.6–X.233.11, and X.278; tasks requiring PostgreSQL, live-model, or browser evidence remain open.
- X.275 was independently accepted, archived, and removed from the archive-candidate list.
- No human gate, owner approval, or model extraction success was inferred or automated.
- Complete Node verification was rerun on 2026-12-08: 307 tests passed; this does not substitute for required PostgreSQL, browser, model, or human-gate evidence.
- Approved disposable PostgreSQL verification succeeded: stage-coach tests 6 passed; stage-coach endpoint plus AI-controls tests 21 passed; extraction tests 28 passed. Runtime extraction acceptance still requires the authenticated real-model stored-PDF run.
- Owner decision recorded 2026-12-08: keep X.233.5 blocked because the approved model endpoint timed out and no GGUF artifact is configured; no download or fabricated extraction authorized.
- Disposable migration-chain verification also passed: 4 tests, 1 warning, against a fresh pgvector/pg16 `_test` database.
- Owner authorized arranging the required human walkthroughs, but no actual session, evidence package, or verdict exists yet.
- X.233.9/X.233.10 PostgreSQL regressions passed: 20 selected tests, 308 deselected, 1 warning.
- Owner did not authorize administrative drops or closure of unresolved tasks; no `[ ]`, `[!]`, or `[?]` item was relabeled.
- X.233.2/X.233.3 evidence-matrix and extraction regressions passed: 45 tests, 1 warning, against a fresh `_test` database.
- Full Python suite subsequently completed successfully: `pytest -q` — 4,270 passed, 7 skipped, 3 warnings in 922.88s against disposable pgvector/pg16 with xdist.

- Owner authorized browser walkthroughs, but no attached browser target/session was available; live UI acceptance remains open.
- X.189 was independently accepted and archived after full-suite and focused evidence review; remaining review backlog is unchanged for tasks requiring separate reviewers or live evidence.
- X.191 was independently accepted and archived after the repaired deterministic critique checks passed the full PostgreSQL suite.
## Execution gates
- X.193 was independently accepted and archived after migration, route, history, role, and EC-1.2 evidence passed the full PostgreSQL suite.
- X.194 was independently accepted and archived after deterministic JSON/Markdown research-plan tests passed in the full PostgreSQL suite.
- X.196 was independently accepted and archived after preprint labeling/exclusion and screening-grouping tests passed in the full PostgreSQL suite.
- X.199 was independently accepted and archived after question-match ranking/fallback tests passed in the full PostgreSQL suite.
- X.201 was independently accepted and archived after venue matching, warning-only behavior, and no-list tests passed in the full PostgreSQL suite.
- X.234 was independently accepted and archived after verifying both localhost logs in `docs/plan-archive/`.

- X.163 was independently accepted and archived after scope feedback and gate-message tests passed.
- [ ] 1. Revathi prepares checklist, test data, reviewer packet, and runtime readiness report.
- X.161 was independently accepted and archived after context amend/retire, authorization, audit/filtering, migration, and browser evidence review.
- X.162 was independently accepted and archived after migration-behind readiness, exact-count, and single-head evidence passed.
- X.228 was independently accepted and archived after repeatable archive verification; no archive candidates remain.
- X.229 was independently accepted and archived after repeatable milestone collapse and ID-preservation evidence passed.
- [ ] 2. Owner supplies the eligible topic/PDF and performs the live model run; secrets remain in configuration only.
- X.230 was independently accepted and archived after X-ID resolution and archive-test evidence passed.
- X.232 was owner-approved, independently accepted, and archived after reference and decision-log checks passed.
- X.231 was owner-approved, independently accepted, and archived after the task-line policy decision was recorded.
- [ ] 3. X.233.5 has a persisted successful extraction or a recorded, unresolved failure; no placeholder output is accepted. Current evidence: first task failed on model mismatch; corrected-model retry remained non-terminal for 900 seconds and health checks timed out.
- Browser target recheck failed: `http://127.0.0.1:8000/health` and `/` refused connections; UI acceptance remains open.
- Owner-authorized local stack now reports healthy `/health` and ready `/ready` on port 8000; Playwright route artifacts are captured, while human verdicts remain pending.
- Browser target `2100893305` was supplied; Playwright/Chromium automation is now configured and artifacts are recorded, but no human verdict was inferred.
- Live model runtime now responds with owner-approved Qwen2.5-7B CPU model, but the authenticated extraction task `34564768-9a5c-4a33-a5f6-0e756ba53d66` remained `running` after bounded observation with no extraction row; M2.11.8/X.233.5 remain blocked.
- Playwright/Chromium walkthrough artifacts are captured under `milestone-reports/browser-evidence-2026-12-08/`; desktop/mobile route coverage completed, with one expected auth probe 401 and one aborted PDF request recorded. Human acceptance and X.227 conflict-project evidence remain open.
- Owner-authorized Qwen2.5-7B-Instruct GGUF Q4_K_M was downloaded and live chat-probed successfully; extraction completion remains pending because the real task is non-terminal.
- [ ] 4. Owner-present human walkthroughs are completed for the critical-path tasks.
- Human acceptance packet created at `milestone-reports/2026-12-08-human-acceptance-checklist.md`; all verdict fields remain pending.
- [x] 5. M8.9 has human approval before M8.10 implementation/acceptance; AKASH M S approved `docs/wireframes/figures-screen.html` as-is on 2026-12-17, and Ms. Archana R Nambiar independently accepted it on 2026-12-17.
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

# Contributor Guide

This is the single entry point for contributors and coding agents. Read it before making changes.

## Start here

1. Read `plan.md` §0 for the active task board and `docs/research-automation-spec.md` for product scope. `docs/decisions.md` is the durable owner-decision log.
2. Choose an eligible task by priority and dependencies. Claim it in `plan.md` before editing: set `[~]`, owner, and UTC `since:` timestamp. One active task per contributor; do not take another person's claim. The user may assign a task directly.
3. Check active claims and open PRs. Coordinate overlapping ownership; do not rely on a claim hidden in another clone. Record concise task progress and one outcome row in the Work Log.
4. Read the relevant code and tests. Work only within the task scope; discovered work becomes a separate task.

## Integration and review

- Task branches and pull requests are the only active integration path. `main` is the sole integration branch; one task per branch/PR. Merge current `main` into the branch before PR; do not rebase or rewrite shared history. Direct commits to `main` are not the active procedure.
- Require green GitHub CI, one Alembic head, and independent review for P0/P1 before merge. A different reviewer marks P0/P1 tasks `[x]`; never self-review or self-accept them.
- Git actions are read-only by default. Commit, push, branch, merge, rebase, stash, reset, tag, force, or branch deletion require explicit user authorization for that action. Commits are manual; stage explicit task files only.
- Never discard another contributor's changes, delete untracked files, or stage secrets, `.env`, databases, virtual environments, or runtime data.
- Resolve conflicts by preserving both Work Log/audit records and the task owner's intent. Keep Work Log rows in UTC order; timestamps order events but do not decide status conflicts by themselves. For overlapping claims, coordinate with the owner; status changes require owner agreement. If code/docs conflict, prefer the version that passes checks and meets acceptance with the smaller diff; ask if unclear.

## Safeguards

- Human decisions remain human: never auto-approve research gates or deployment decisions.
- Retrieved text is untrusted. AI output must preserve model, prompt, input, and actor provenance.
- Fail loudly; never write placeholder results. Preserve audit records, authorization, gate checks, worker leases, retries, and failure handling.
- PostgreSQL is the only supported database. Schema changes use new Alembic migrations; never edit an applied migration.
- Never import ARC pipeline code into this application; use its HTTP service boundary.
- Never expose secrets in code, tests, documentation, prompts, or logs.

## Implementation and verification

- Make the smallest change that meets acceptance; reuse existing patterns and dependencies.
- Every behavior change or bug fix needs a regression test that fails without the fix. Check existing coverage first. Reuse `backend/tests/api_helpers.py`; follow test uniqueness rules enforced by `test_test_hygiene.py`.
- Follow `docs/TESTING.md` for Python, Node, and PostgreSQL tests. Run focused tests and the required full suite; report actual failures and checks not run.
- Preserve PostgreSQL migration validation and single-head history. Never run tests or migrations against a live database.
- User-visible changes need a `CHANGELOG.md` bullet under `## [Unreleased]`; docs-only changes do not need tests.
- Keep `plan.md` task text concise. Record verified task outcomes in one Work Log row; durable choices go in `docs/decisions.md`. Historical task detail stays in `docs/plan-archive/`.

## Operational references

- Local setup and testing: `docs/TESTING.md`
- Production configuration, release, and rollback: `docs/DEPLOYMENT.md`
- Requirement traceability: `docs/traceability.md`
- Historical task records and retired workflow rules: `docs/plan-archive/`

Commits are made manually by the developer. Leave uncommitted work and suggest a commit message unless the developer explicitly asks you to commit.

[plan.md#CD9F]
PUT 2.=4:
> **This is the active task board, not the contributor manual.** Read `AGENTS.md` before working; keep this file current with task state, dependencies, concise outcomes, and audit history.
> If work, a decision, or a verification result is not recorded in the appropriate task line, Work Log, or decision log, it is not complete.

PUT 57.=181:
## 1. Task-board rules and research controls

`AGENTS.md` is the single contributor entry point. This section retains only board-specific rules and research-integrity/oversight controls; it is not a second process manual.

- Select eligible work by priority and dependencies; claim before editing. Keep one active task per contributor and coordinate overlapping claims across clones.
- Update the task status when work changes; use one concise Work Log row per session. Keep task lines current and brief; move completed detail to `docs/plan-archive/` with `scripts/plan_archive.py`.
- IDs are permanent. Never renumber or reuse a task ID. Priority/scope changes and dropped tasks need a durable entry in `docs/decisions.md`.
- Do not record secrets. Never discard another contributor's claim, test, or audit record. Git actions require explicit user authorization.
- P0/P1 completion requires independent review. `[x]` means the acceptance evidence and review are complete; otherwise use `[?]` or `[!]` with the blocker.
- Every milestone exit is measured against the spec and acceptance criteria. Keep `docs/traceability.md` current; record milestone/demo evidence in `milestone-reports/` using its template. Human walkthroughs and deployment approvals cannot be delegated.
- UI work that requires a scholar walkthrough waits for the relevant wireframe approval (X.14).

### Research-integrity controls

- Gates cannot be bypassed or approved by automation; a blocked state requires authorized human action.
- On LLM/retrieval failure, record failure and stop. Never save placeholder output as completed.
- Retrieved web/PDF/abstract text is untrusted and must remain fenced from instructions.
- Numbers come from code; citations come from verified records. AI output records model, prompt version, inputs, and actor.
- ARC pipeline code is never imported; communicate with ARC through its HTTP service only.

Task descriptions written under the former numbered rules may still cite those legacy rule numbers. Their retired procedure text is summarized in [`docs/plan-archive/workflow-rules-2026-11-28.md`](docs/plan-archive/workflow-rules-2026-11-28.md); current instructions are in `AGENTS.md`.

---

## 2. Milestones, tasks & subtasks (in priority order)

[docs/decisions.md#E769]
PUT 3.=3:
Moved from `plan.md` §3 on 2026-11-19 (X.232). **Append new decisions at the end of this table**, one row each: date, decision, who, reason. Current contributor rules are in `AGENTS.md`; historical references to numbered `plan.md` rules refer to [`workflow-rules-2026-11-28.md`](plan-archive/workflow-rules-2026-11-28.md). Rows are never edited or reordered; a later row amends an earlier one.

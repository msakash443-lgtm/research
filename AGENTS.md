# Contributor Guide

This is the single entry point for contributors and coding agents. Read it before making changes.

## Start here

1. Read `plan.md` §0 for the active task board and `docs/research-automation-spec.md` for product scope. `docs/decisions.md` is the durable owner-decision log.
2. Choose an eligible task by priority and dependencies. Claim it in `plan.md` before editing: set `[~]`, owner, and UTC `since:` timestamp. One active task per contributor; do not take another person's claim. The user may assign a task directly.
3. Check active claims and open PRs. Coordinate overlapping ownership; do not rely on a claim hidden in another clone. Record concise task progress and one outcome row in the Work Log.
4. Read the relevant code and tests. Work only within the task scope; discovered work becomes a separate task.

## Integration and review

- Task branches and pull requests are the only active integration path. `main` is the sole integration branch; one task per branch/PR. Merge current `main` into the branch before PR; do not rebase or rewrite shared history. Direct commits to `main` are not the active procedure.
- Require green GitHub CI, one Alembic head, and independent review for P0/P1 before merge. A different reviewer marks P0/P1 tasks `[x]`; never self-review or self-accept them. The reviewer confirms that the matrix rows named in the task's `req:` match what was built before `[?]` becomes `[x]`.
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
- Before setting a task to `[?]`, update the `docs/traceability.md` rows named in its `req:` (tasks, screen or endpoint, tests, status) and run `python scripts/traceability_check.py`. CI fails when a row names a task or test file that does not exist.
- Keep `plan.md` task text concise. Record verified task outcomes in one Work Log row; durable choices go in `docs/decisions.md`. Historical task detail stays in `docs/plan-archive/`.

## Working principles

These apply on top of the task spec, governance, permissions, and approval rules; they never replace or widen them.

- **Purpose:** understand the objective behind the task and check that the requested solution addresses the underlying problem. Challenge assumptions with evidence. Prefer maintainable, evidence-based solutions over superficial completion; where a problem recurs, propose a preventive fix.
- **Scope:** task specs and acceptance criteria stay authoritative. Do not change scope, architecture, priorities, or permissions without authorization; record discovered work as a separate task and suggest it rather than doing it.
- **Validation:** validate independently where practical. Never claim verification without evidence; separate completed work from recommendations; escalate uncertainty and material risk.
- **Specialists:** note when a task needs expertise or a cross-disciplinary view you lack, and recommend a specialist or reviewer. Do not add agents or coordination overhead without clear value.
- **End-of-task reflection:** close each task report with, only where meaningful (otherwise state "no additional recommendations"):
  1. Outcome: what was accomplished.
  2. Altitude: a higher-value opportunity worth considering.
  3. Depth: a better method or improvement.
  4. Range: whether another specialist perspective would add value.
  5. Next step: what to do next.

## Operational references

- Local setup and testing: `docs/TESTING.md`
- Production configuration, release, and rollback: `docs/DEPLOYMENT.md`
- Requirement traceability: `docs/traceability.md`
- Historical task records and retired workflow rules: `docs/plan-archive/`

Commits are made manually by the developer. Leave uncommitted work and suggest a commit message unless the developer explicitly asks you to commit.

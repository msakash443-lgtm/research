# Archived plan governance rules — 2026-11-28

These rules were moved from `plan.md` §1 when that file was refocused as the task board. The archived rule numbers remain for interpreting older task notes and decision-log entries; they are not the active contributor policy. See [`AGENTS.md`](../../AGENTS.md) for the current entry point and [`docs/decisions.md`](../decisions.md) for durable decisions. The task-branch/PR policy is active; the direct-to-`main` alternative below is retained as historical text only.

## Status, priority, IDs, and task-line format

The status and priority legends, permanent task IDs, and task-line example remain in `plan.md` §0. IDs are never reused or renumbered; legacy IDs remain in archives.

## Retired direct-to-main procedure (historical rules 66–81)

### Two developers on `main` (different machines)

This procedure was replaced on 2026-11-28 by task branches and PRs.

**Avoiding overlapping work**
66. The claim lands on `origin/main` before code: make a claim-only commit, pull with rebase, push; a rejected push means someone claimed first.
67. Split work by area and coordinate work outside the assigned area.
68. Add a Work Log mini-claim before editing hotspot files.
69. Reserve migration numbers in the claim and check Alembic heads after pulls.
70. Send a chat handshake when starting and pushing.

**Keeping git runs from failing**
71. Pull with rebase/autostash before work, commits, and pushes; rebase only unpushed commits.
72. Commit one task at a time, push each session, and push only with a green local suite.
73. Never rewrite shared history; resolve rejected pushes by pulling/rebasing/pushing.
74. Resolve conflicts by preserving both Work Log records and both sides' intent; run tests.
75. Use the specified line endings, paths, and Python environment.
76. Keep runtime data out of git.
77. Clean the tree before pulling; never touch another contributor's changes.
78. A red `main` is P0; notify collaborators and stop new work.

**Review and handoff**
79. Cross-review each other's `[?]` tasks.
80. End each session by pulling, testing, pushing, and updating the plan.
81. Record any future workflow switch in `docs/decisions.md`.

## Legacy rule references

Older task notes may cite the former rules 1–65 or 82–88. Use `AGENTS.md` for current task selection, repo safety, testing, integration and review; use the compact controls in `plan.md` §1 for research integrity and milestone oversight. The direct-to-`main` procedure (former rules 66–81) is retired. The 2026-10-22 decision remains in `docs/decisions.md`; the superseded detailed procedures remain recoverable from repository history.

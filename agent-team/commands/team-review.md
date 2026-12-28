---
description: Independent read-only review of uncommitted changes for a task
argument-hint: <TASK-ID>
---

Use the `reviewer` subagent to review the current uncommitted changes against task `$ARGUMENTS` in `plan.md`. Tell it to use read-only git (`git status`, `git diff`, `git diff --cached`) and that it cannot edit files.

Show its findings and its final `VERDICT:` line unchanged. The verdict is advice; the human decides. Do not edit files, stage, commit, or change `plan.md`.

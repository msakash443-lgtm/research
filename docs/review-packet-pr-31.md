# Reviewer packet: PR #31

Prepared 2026-12-28 by `@claude (opus-5-6)`, **the builder of every card in this PR**. It is a guide, not a review: the
questions below are where the builder would look first, not findings. The reviewer must be someone else, and only the
reviewer marks a P0/P1 card `[x]` (`AGENTS.md`).

| | |
|---|---|
| Pull request | <https://github.com/msakash443-lgtm/research/pull/31> |
| Commit under review | `e98c1fc` on `revatimane/X.298.3-export-blinding` |
| Base | `main` at `9e7438b` (merge of PR #30) |
| Size | 44 files, +1027 / −167; about half is tests |
| Migration | one, `20261228_0124`, following `20261227_0123` |
| CI on `e98c1fc` | `test`, `node`, `lint`, `secrets`, `build`, `work-log` all passed |
| Reviews so far | none |

If the PR has newer commits, review the difference from `e98c1fc` as well. X.335 is on a separate branch and is not part
of this PR.

## What to read, in order

Acceptance criteria are on the cards in `plan.md`; the builder's claims are in the Work Log rows from 2026-12-28 17:36Z
to 18:50Z.

| Order | Card | Priority | Main files |
|---|---|---|---|
| 1 | X.298.1 task event feed | P1 | `task_events.py`, `task_queue.py`, `routers/n8n_automation.py`, migration `0124`, `integrations/n8n/` |
| 2 | X.298.3 blinding in the export | P1 | `replication_export.py`, `screening.py` (`decided_keys`) |
| 3 | X.322 merged excerpts | P1 | `workspace_ai_task.py`, `source_merge.py` (comment only) |
| 4 | X.298.2 token revocation | P1 | `routers/n8n_automation.py` |
| 5 | X.331 source check locking | P2 | `source_verification.py`, `task_handlers.py` |
| 6 | X.332 superseded numbers | P2 | `analysis_approval.py`, `number_citation.py`, `manuscript_guard.py`, `exit_conditions.py`, `routers/documents.py` |
| 7 | X.299.2 search replay and paging | P2 | `search_runner.py`, `connectors/arxiv.py`, `connectors/openalex.py`, `routers/searches.py` |
| 8 | X.313, X.314, X.323 | P2 | tests in `test_arc_retrieval.py`; `docs/DEPLOYMENT.md` |

Paths are under `backend/app/` unless they say otherwise.

## Setup

Use a throwaway PostgreSQL only, never a live database (`docs/TESTING.md`).

```powershell
gh pr checkout 31
.\scripts\start_test_postgres.ps1        # prints the TEST_DATABASE_URL to set in this shell
$env:TEST_DATABASE_URL = "postgresql+psycopg://rev@127.0.0.1:55477/rev_test"
```

Focused tests:

```powershell
pytest -q backend/tests/test_n8n_automation.py backend/tests/test_migration_task_event_seq.py
pytest -q backend/tests/test_replication_export.py
pytest -q backend/tests/test_source_merge.py backend/tests/test_workspace_ai_api.py
pytest -q backend/tests/test_source_verification.py backend/tests/test_analysis_approval.py
pytest -q backend/tests/test_search_runner.py backend/tests/test_query_alerts.py backend/tests/test_search_gate.py
pytest -q backend/tests/test_arxiv_connector.py backend/tests/test_openalex_connector.py backend/tests/test_arc_retrieval.py
node --test backend/app/web/js/test/n8nWorkflow.test.mjs
```

## X.298.1 — no gaps in the task event feed (P1)

How it works: ending a task takes a per-project advisory lock in shared mode, then draws `tasks.event_seq`. A poll needs
the same lock in exclusive mode, so it reads only when every number drawn has been committed.

- [ ] `mark_completed` and `_fail_or_retry` in `task_queue.py` are the only places that end a task, and both set
      `event_seq`. A path that sets `completed` or `failed` without it would never be reported.
- [ ] The number is drawn after the lock is taken, never before (`next_event_seq`). Drawing it first reopens the gap.
- [ ] The time between ending a task and committing is short in every handler. A slow one makes polls answer 503.
- [ ] No deadlock: the reader only tries the lock and backs off, so writers never queue behind it. Check `create_token`,
      which holds the lock until its commit.
- [ ] **Deployment order.** An old worker that is still running after migration `0124` ends tasks with
      `event_seq = NULL`, and nothing numbers them later. Decide whether workers must be stopped for the migration and
      whether `docs/DEPLOYMENT.md` should say so.
- [ ] Migration: ended tasks are numbered by finish time, existing tokens keep their starting point, and the sequence
      continues above the highest number. It updates every ended task and builds a unique index in one transaction:
      judge the lock time for the size of the real `tasks` table.
- [ ] Downgrade drops the numbers. Upgrading again renumbers by finish time, so a cursor saved before that is invalid.
- [ ] The API contract changed: `after`/`cursor` replace the finish time and task ID. Users must import the example
      workflow again; the changelog and `docs/N8N_AUTOMATION.md` say so.
- [ ] Break it: remove the advisory lock from `next_event_seq`. `test_a_task_saved_late_is_not_skipped_by_the_cursor`
      must fail.

## X.298.3 — AI screening judgments in the replication package (P1)

Rule: the exporter sees the AI's judgment on a record only after making their own current decision on it (X.224).

- [ ] `_blinding` covers every exported table that can hold the judgment: `screening_decisions`, `ai_suggestions` and
      their events, `auto_exclude_audits`, `seed_check_runs` and `audit_events`. Look for one it misses.
- [ ] `_AI_JUDGMENT_ACTIONS` lists every audit action that states or implies the judgment. Compare it with the
      `screening.*` and `suggestion.*` actions the code writes.
- [ ] One undecided record withholds its whole seed-check run, because the summary counts it.
- [ ] Undoing a decision hides the record again.
- [ ] What the manifest still reveals is acceptable: the number of withheld suggestions, and the AI auto-exclude total in
      `derived/prisma.json`.
- [ ] Notification tokens are absent from the ZIP.
- [ ] Known limit: the live endpoints did not follow the same rule at this commit. That is X.335, not a defect here.
- [ ] Break it: make `_blinding` return `{}`. The two blinding tests must fail.

## X.322 — unverified excerpts after a merge (P1)

- [ ] `project_excerpts` calls an excerpt verified only if both the source and the excerpt itself are.
- [ ] No other prompt builder treats a source's verification as the excerpt's. Search for `metadata_verified`.
- [ ] The research-run path already did this; only a test was added. Confirm the test fails without the protection.

## X.298.2 — revoking tokens of an archived project (P1)

- [ ] Listing and revoking work on an archived project, creating does not, and only owners can do any of them.
- [ ] Revocation is one conditional `UPDATE`: of two at once, one changes the row and one audit event is written.
- [ ] Revoking an unknown token, or one from another project, answers 404.

## X.331 — source check without a held lock (P2)

- [ ] No row lock is held while the scholarly services are called, and the answer is used only if the locked row still
      has the metadata that was looked up.
- [ ] A claim verified during the lookup is unverified when the check revokes the source; a person's verification of the
      source made during the lookup stands.
- [ ] `_look_up_and_lock` may roll back. Confirm that no caller has unsaved work in the session.
- [ ] After three changed lookups it raises `SourceChanging`, which the queue should retry, not fail for good.

## X.332 — numbers from superseded runs (P2)

- [ ] `reportable_run_ids` is the current runs plus the robustness variants compared with them, and nothing else.
- [ ] While G8 waits for a new approval, no run is current and export is blocked. Confirm that this is wanted.
- [ ] Research types without G8 are unchanged.
- [ ] A section holding a superseded number can still be saved; only export and EC-13.2 stop.

## X.299.2 — result cap and paging (P2)

- [ ] A re-run takes its cap from `counts.max_results`; older runs take it from the search's first task, then the default.
- [ ] Only a missing next cursor ends a search. A repeated cursor or ten empty pages in a row stop it as incomplete.
- [ ] arXiv paging counts skipped entries. The OpenAlex connector treats an empty page as the end.
- [ ] Known limit: Web of Science pages with an uneven cap are X.336.

## X.313, X.314, X.323 (P2)

- [ ] The behaviour of X.313 and X.314 was already on `main` (`e3395f2`). This PR adds tests: a 2,000-character ARC
      question is accepted and 2,001 refused, 4,000 otherwise, and Scholar abstracts are stored.
- [ ] `docs/DEPLOYMENT.md` now leaves Scholar off, matching `.env.example`.

## What the builder ran, and did not

- Full suite before the commit, on Windows with PostgreSQL 18: 4,633 passed, 7 skipped, **1 failed**; Node 338 passed;
  Ruff passed. The failure was a child Python process crashing with `0xC000070A` in
  `test_source_guard_is_registered_when_only_models_are_imported_in_a_worker_process`. It passed on every repeat, so its
  cause is unknown. CI's `test` job passed.
- The example workflow ran end to end with n8n 1.123.108, a throwaway database and a local SMTP sink.
- **Not run:** a browser check of the changed message in the Write step, a local Docker build, and migration `0124` on a
  copy of real data.

## Recording the verdict

For each card, record accepted, not accepted or not verified, with the evidence, in `plan.md`. Add one Work Log row with
your name, the commit reviewed and anything you did not check. Merging still needs the owner's authorization.

Once `0124` has been applied anywhere that matters, it cannot be edited: a schema finding after that needs a new
migration.

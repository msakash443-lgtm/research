# Independent review checklist: X.280, X.281 (and X.282)

Prepared 2026-12-08 for a reviewer who is not `@claude (sonnet-5-5)` (the builder of all three; rule 59, `AGENTS.md`).
This is a checklist, not a review: nothing here has been run by the preparer. X.281 is P1, so the reviewer, not the
builder, marks it `[x]`. Builder claims are in `plan.md` lines for X.280/X.281/X.282 and Work Log rows 2026-12-08.

## 0. Setup (never against a live database)

- [ ] Disposable PostgreSQL per `docs/TESTING.md`; set `TEST_DATABASE_URL` to it.
- [ ] `git status`: the work is uncommitted. Review the working tree, not a commit. Files: `.github/workflows/ci.yml`,
      `ruff.toml`, `.gitleaksignore`, `backend/requirements-dev.txt`, `backend/tests/test_import_layering.py`,
      `backend/tests/test_ai_egress_guard.py`, `backend/tests/test_ai_call_provenance.py`, `backend/app/ai_context.py`,
      `ai_controls.py`, `llm_usage.py`, `agent/llm.py`, `agent/embeddings.py`, `models.py` (`AiCall`), `ledger_guard.py`,
      `project_lifecycle.py`, `middleware.py`, `dependencies.py`, `task_runner.py`, `task_handlers.py`,
      `routers/idea_brief.py`, `routers/qual_coding.py`, migrations `20261208_0114`, `20261208_0115`, `revision_ids.txt`.
- [ ] Shared files also edited by `@codex` (X.233.11, X.256): `ai_controls.py`, `task_handlers.py`. Confirm the diff
      touches only what X.281 says, and that `@codex` was told (X.281 task text requires it).

## 1. X.280 (P2): CI safety net and import-layering baseline

Acceptance (plan.md): layering test passes now and fails on an added `app.agent` -> `app.routers` import; no behavior
change; `test_test_hygiene.py` green; lint report-only or violations fixed, no mass reformat.

- [ ] Run `pytest backend/tests/test_import_layering.py backend/tests/test_test_hygiene.py -n 0`: green.
- [ ] Mutation: temporarily add `from app.routers import sources` inside `app/agent/llm.py`; the layering test must
      fail (builder says 3 tests). Revert and confirm `git diff` is clean of it.
- [ ] Layering test catches lazy (in-function) imports and `import a.b` forms, not only top-level `from` imports.
- [ ] The frozen 17-module cycle set and the allow-list: each exception is justified in a comment, none is a blanket.
- [ ] `ruff check .` clean with the pinned `ruff==0.17.6` (`ruff.toml` rules `E9,F63,F7,F82`). Wider run is `--exit-zero`.
- [ ] CI YAML: `lint` and `secrets` jobs valid; `build` needs `[test, node, lint, secrets]`; actions pinned by SHA.
- [ ] gitleaks: version and sha256 `551f6fc8...470eb` match the official 8.30.1 `linux_x64` release checksum (verify from
      the release page yourself); `fetch-depth: 0`; `--redact`; `.gitleaksignore` holds one entry and it is a real false
      positive (plan-archive text naming `PSEUDONYM_KEY`, no value). Run `gitleaks git .` locally.
- [ ] `docs/decisions.md` 2026-12-08 rows approve the scope and the dev tooling (they do).
- [ ] NOT verifiable locally: the CI steps themselves. Leave a note that the first PR run must be green before `[x]`.

## 2. X.282 (P2): `AlertError` import in `task_handlers.py`

- [ ] Run `test_an_alert_refusal_during_a_rerun_fails_the_task_permanently_on_the_first_attempt` (`test_query_alerts.py`).
- [ ] Revert only the import in a scratch copy: the test must fail (task `queued`, not `failed`). Restore.

## 3. X.281 (P1): AI egress gateway and per-call provenance

### 3a. Gateway (`ai_controls.py`, `test_ai_egress_guard.py`)
- [ ] `grep` for `OpenAICompatibleLLM(`, `OpenAICompatibleEmbeddings(`, `.local(`, `.for_participant_data(` in
      `backend/app` yourself; only `ai_controls.py`, `agent/llm.py`, `agent/embeddings.py` may construct. Earlier direct
      sites were `routers/idea_brief.py:243`, `task_handlers.py:286`, `routers/qual_coding.py:103`: confirm all moved.
- [ ] Guard test mutation: add a direct constructor in a router; test must fail. Check aliasing and `import x as y`
      module-attribute forms (`llm_mod.OpenAICompatibleLLM(...)`): the guard only resolves `from ... import ... as`
      and bare names, so an attribute call through a module alias may slip past. Decide if that gap matters.
- [ ] Off / Suggestions-only / local-route behavior unchanged: `test_ai_controls.py`, `test_llm_participant_data.py`,
      `test_llm_usage.py`, `test_llm_retry.py`.
- [ ] `participant_llm_for_project` calls `ensure_ai_on` and never falls back to the third-party model;
      `embedder_for_project` refuses when AI is Off or local-only.
- [ ] Spec §1.2 principle 7 intent: no other egress path (connectors, `requests`/`httpx` to a model host) bypasses it.

### 3b. Provenance (`llm_usage.py`, `agent/llm.py`, `agent/embeddings.py`, `models.py::AiCall`)
- [ ] Acceptance: every call outcome (success, quota, schema, transport failure) writes exactly one `ai_calls` row with
      the actual model. Plus the schema verdict as a separate `kind="validation"` row linked by `parent_id`. Confirm the
      "exactly one" claim holds on retries (does a retried transient failure write one row per attempt or one per call?)
      and when `abort_call` deletes the usage row (the `ai_calls.usage_id` must not dangle or block it).
- [ ] No payload text stored: only SHA-256 digests, `parameters`, `provider` (hostname only). Read `parameters` at every
      call site: it must not contain prompt text, API keys, or participant data. `prompt_candidates` come from
      `prompt_refs_for_system_sha256`; check unregistered system prompts yield `[]`, not an error.
- [ ] `record_call` failure propagates (intended). Check the caller does not leave a half-finished state or a reserved
      token ticket (`before_call` reservation) unreleased when it raises.
- [ ] Actor and task id: `ai_context.request_scope` (middleware) and `task_scope` (task runner); `set_actor` in
      `dependencies.py`. Check contextvar behavior across FastAPI threadpool and worker threads, and that a task scope
      cannot leak a previous task's actor into the next (reset in `finally`: yes in the code read; test it).
- [ ] Parent ids: `usage_id` from `after_call`; confirm it is the same row the quota check counts.

### 3c. Append-only and migrations
- [ ] `alembic heads` shows one head (`20261208_0115`); `revision_ids.txt` lists 0114 and 0115;
      `20261208_0114` has `down_revision = 20261125_0112` (confirm 0113 does not exist or is on the same chain).
- [ ] Upgrade, downgrade (from empty and from populated), upgrade again on the disposable database. Downgrade of 0115
      must refuse when rows carry actor/task/parent ids (by design); downgrade of 0114 drops the table (no guard):
      decide whether that loses provenance silently.
- [ ] Triggers: `UPDATE`, `DELETE`, `TRUNCATE` on `ai_calls` each raise; the ORM guard in `ledger_guard.py` refuses too.
- [ ] No FK from `ai_calls.project_id`, so project delete does not hit the trigger; `project_lifecycle.py`
      `_EXCLUDED_FROM_CASCADE` includes `ai_calls`. Run the project-delete and user-erasure tests and confirm
      `ai_calls` rows survive with no PII (actor is a user id/name string: check whether erasure policy needs it
      pseudonymised; compare `llm_usage` handling).
- [ ] `alembic check` shows no model/migration drift; `AiCall` columns match both migrations.

### 3d. Regression and suite
- [ ] `pytest backend/tests/test_ai_call_provenance.py backend/tests/test_ai_egress_guard.py -n 0`.
- [ ] For each new test, break the fix once and see it fail (guard bypass, drop `record_call`, drop trigger).
- [ ] Full suite per `docs/TESTING.md` (builder reported 4296 passed, 0 failed; `@codex` reported 4270 passed earlier
      the same day: reconcile the counts). Record actual failures and what was not run.
- [ ] Non-goals respected: no data-class routing or consent (ARCH-001 1.2/1.3); X.256 quota fallback not changed.
- [ ] `CHANGELOG.md`: add a bullet under `## [Unreleased]` only if a user-visible surface changed (probably not; say so).

## 4. Closing the review

- [ ] Write one Work Log row per task (UTC order) with reviewer, evidence, and anything not run.
- [ ] X.281 `[x]` only by you, not the builder. X.280 and X.282 likewise; X.280 also needs a green first CI run.
- [ ] Commits are manual: leave the tree uncommitted unless the owner asks.

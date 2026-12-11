# Testing and engineering quality audit (ARCH-001)

Date: 2026-12-07 · Basis: static counts and reads; plus two safe checks I ran (below). Overlap: no existing audit covers tests, CI, lint, migrations, dependencies or debt; `docs/security-privacy-review.md` and `docs/step-by-step-journey-audit.md` are referenced elsewhere.

## 1. Commands run and actual results

| Command | Result |
|---|---|
| `python scripts/check_alembic_heads.py` | exit 0, no output: one Alembic head (migration-file read only; Python 3.14.6 local interpreter, CI uses 3.12) |
| `node --test backend/app/web/js/test/*.test.mjs` | `tests 307, pass 307, fail 0, cancelled 0, skipped 0`, 3.7 s |
| `git ls-files` for `.env`, `extraction.cookies` | no output (untracked) |

**Not run**: `pytest` (requires PostgreSQL; no disposable test DB provisioned, live DB use is prohibited), `alembic upgrade/downgrade/check`, `pip-audit`, docker build, evals. Consequently **the backend suite's pass state is unverified by this audit**; the ~3,070 backend tests are counted, not executed.

## 2. Measurements

- Tests: 326 `.py` files in `backend/tests` (~49.2k LOC; 329 directory entries include `gold/`, `golden/`, `__pycache__`); ~3,072 `def test_`; 8 files use `real_db`; 17 `slow` markers; 57 frontend `.test.mjs` (~4.0k LOC).
- Categories: ~20 `*_api.py` plus most feature tests via `api_helpers`; 24 `test_arc_*`; 9 migration tests; 1 adversarial (`test_adversarial.py`); 1 acceptance (`test_acceptance_suite.py`); 4 prompt tests with sha256 pins; 1 hygiene; **0 browser/e2e**.
- Python debt markers: ~30 TODO/FIXME-type hits (pattern overcounts), 29 `type: ignore`/`noqa`; 28 `except Exception` in `app` (most annotated), no bare `except:`.
- Migrations: 119 revisions, all with `downgrade`, 63 with data statements, ~6-9 data-migration tests.

## 3. CI pipeline (`.github/workflows/ci.yml`)

Jobs: `node` (Node 22 `npm ci`, `node --test`), `test` (Python 3.12, pgvector pg16 service, `pip-audit`, single-head check, `pytest -q`, `alembic upgrade head` -> `check` -> `downgrade base` -> `upgrade head`), `build` (docker build). Actions SHA-pinned, images digest-pinned. No lint, type check, coverage, SAST, secret scan, image scan or SBOM.

## 4. Findings

**QA-01 (High) No browser/DOM end-to-end tests. ADD.** No Playwright/Cypress; `.mjs` tests cover pure logic; `app.js`, `steps/*.js`, `sw.js` rendering untested; `docs/TESTING.md` admits browser smoke is manual. Gate approval, citation block, stale-on-reopen and undo UX unverified automatically. Action: headless smoke suite against the compose stack in CI.

**QA-02 (High) No evidence of AI quality. INVESTIGATE/ADD.** `tests/gold/gold_set.json` has 0 papers (Cohen ADHD set: 69); `evals/baselines.json` screening/extraction `unevaluated`, synthesis `eval: none`; CI never calls a model. Spec section 11 targets (kappa >= 0.8, false-exclusion < 2%, extraction P/R >= 90%) unmeasured; plan M2.9, M3.15, X.15 `[!]`. Action: wire Cohen set as the screening gold set; nightly/manual eval job publishing a report.

**QA-03 (High) No static analysis, lint or coverage. ADD.** No `pyproject.toml`, ruff, mypy, ESLint, `.editorconfig`, pre-commit; no `--cov`. Action: ruff + gradual mypy on `gates`, `audit`, `agent`, `task_queue`; coverage reporting; `checkJs` for JS.

**QA-04 (Medium) Migration data paths thinly tested. REFACTOR.** CI round-trip proves DDL symmetry on an empty DB only; no populated-DB upgrade/downgrade test; `0006_audit_events_append_only` downgrade drops the append-only triggers (the audit-integrity control). Action: populated-DB migration tests; policy limiting guard downgrades to dev; consider baselining old revisions.

**QA-05 (Medium) Error handling and logging not uniformly observable. REFACTOR.** Unannotated broad catches: `agent/executor.py:773,809`, `main.py:204`, `notes.py:314,359`, `task_queue.py:164,227,324`, `worker.py:38,53,70,94`, `migration_status.py:45,62`. Whether each persists failure state is unverified (INVESTIGATE). `logging_config.py` is `basicConfig`; no request/correlation id found by grep; 9 `print(` calls.

**QA-06 (Medium) Dependencies: pinned but ageing and unscanned for licence. INVESTIGATE.** `requirements*.txt` exact-pinned, no hashes; [INFERENCE] sqlalchemy 2.0.38, alembic 1.14.1, uvicorn 0.34.0, psycopg 3.2.5 several minors behind (not verified against an index); `requirements-arc.txt` includes PyMuPDF (AGPL-3.0) and `scholarly` (scrapes Google Scholar) with an owner decision pending; `pip==26.3` pinned in dev requirements. Action: Dependabot/renovate, hashes, resolve licence decision, `npm audit`.

**QA-07 (Medium) Documentation drift. REFACTOR.** `docs/traceability.md` snapshot 2026-10-19 (3,073 passed, "SQLite/offline") contradicts PostgreSQL-only policy; frontend "240 passed" vs 307 now; plan header counts not comparable with line greps; duplicate task IDs noted in the work log (X.227, X.273). Action: regenerate traceability from `plan_status.py` + pytest collection; CI uniqueness check.

**QA-08 (High) P0/P1 acceptance evidence contradicted. INVESTIGATE.** `milestone-reports/2026-12-05-independent-review-report-2026-12-05.md` sections 1-4 claim ACCEPTED (M2.11.9, X.16, X.51); its own section 5 re-audit rules NOT VERIFIED (unsigned checklist, 6 sources vs 30-50, no screenshots, localhost failed to start). Owner walkthrough: AI extraction and AI gap suggestions not operational, 66 `task.failed`, 192 audit events over 2 projects. Verified from the reports: failures were recorded, nothing fabricated. Action: keep tasks `[?]`/`[!]`; reproducible localhost first.

**QA-09 (Medium) Hotspots and stalled split. REFACTOR.** `models.py` 1,944, `schemas.py` 816, `screening.py` 1,267, `exit_conditions.py` 844, `executor.py` 816, `task_handlers.py` 739; X.146 (package split) `[!]`; no import-layering tests (INFERENCE).

**QA-10 (Medium) Frontend has no build/typing. INVESTIGATE.** Vanilla ES modules, no bundler/minification; logic/DOM separation with tests is good (RETAIN); `sw.js` cache staleness not checked. Action: JSDoc `checkJs`, asset-hash cache-bust test.

**QA-11 (Low) Container hygiene. RETAIN with fixes.** Digest-pinned base, non-root user, no dev deps; no Dockerfile HEALTHCHECK (compose has one); sandbox image `researchclaw/sandbox-generic:latest` unpinned; no image scan.

**QA-12 (Medium) Good test guardrails, narrow adversarial coverage. RETAIN/ADD.** `test_test_hygiene.py` (unique test names, no copy-pasted helpers), `conftest.py` template DB + per-worker DB + savepoint rollback + pinned `now()` + 10 s lock timeout. Gaps: 1 adversarial file; no property/fuzz tests (no `hypothesis`); parallelism capped at 4 with `--dist loadfile`; Windows xdist INTERNALERROR noted in docs. Action: property tests for dedupe/DOI/metrics/gates; mutation testing of gate and citation guards.

## 5. Strengths to preserve

Real PostgreSQL tests with isolation, single-head check in CI and pre-push hook, role-matrix test over every route, append-only audit tests (`test_audit_append_only`), SSRF/fencing tests (`test_arc_ssrf`, `test_arc_fencing`), prompt checksum tests, all external calls mocked via `httpx.MockTransport`, recorded failure-not-fabrication behaviour.

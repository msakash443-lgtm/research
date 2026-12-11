# Repository inventory (ARCH-001)

Date: 2026-12-07 · Reviewer: coding agent (read-only audit ARCH-001) · Scope: whole repository at `main` (HEAD `ee9bb2c`, merge of PR #21) · Method: desk review of code plus static counts; no application code, schema, plan or task status was changed.

Companion documents (same folder): `CURRENT_ARCHITECTURE.md`, `FEATURE_INVENTORY.md`, `DOMAIN_DEPENDENCIES.md`, `DATA_AND_AI_ARCHITECTURE.md`, `SECURITY_ETHICS_AUDIT.md`, `TESTING_QUALITY_AUDIT.md`, `ARCHITECTURE_GAP_ANALYSIS.md`, `MIGRATION_ROADMAP.md`.

Conventions used in all nine documents:

- **Verified** = read in code or measured by me. **Doc** = taken from a repository document and not re-checked. **[INFERENCE]** = reasoning from evidence, not observed.
- Counts come from static greps/AST scans. Where two counts disagree by 1-3 (for example test files 326 vs 329) the cause is stated.
- Dispositions: RETAIN, REFACTOR, ADD, RETIRE, INVESTIGATE.
- Nothing in these documents claims regulatory compliance (GDPR, DPDP, IRB). Controls are described as present or absent in code.

## 1. Technology stack

| Layer | Technology | Evidence |
|---|---|---|
| Language/runtime | Python 3.12 (image, CI); Node 22 for browser-logic tests | `Dockerfile`, `.github/workflows/ci.yml` |
| Web framework | FastAPI 0.136.3, Starlette 1.3.1, uvicorn 0.34.0 | `backend/requirements.txt` |
| ORM/migrations | SQLAlchemy 2.0.38, Alembic 1.14.1, psycopg 3.2.5 | same |
| Database | PostgreSQL 16 + pgvector; PostgreSQL only (`config.py` rejects other URLs in production, no SQLite code in `app/`) | `docker-compose.yml`, `config.py` |
| Auth | Google OIDC via authlib, signed session cookie (itsdangerous); dev passwordless login when `ENVIRONMENT=development` | `routers/auth.py`, `dependencies.py` |
| Documents | pypdf 7.1.1, python-docx 1.2.0 | requirements |
| Frontend | Vanilla ES modules, no bundler, no framework; vendored ProseMirror; service worker; IndexedDB draft/outbox | `backend/app/web/` |
| LLM | One OpenAI-compatible HTTP adapter (standard route + local route); separate embeddings client | `agent/llm.py`, `agent/embeddings.py` |
| Retrieval service | Vendored ARC retrieval service, separate deployable, HTTP boundary | `backend/arc_retrieval/`, `agent/arc_client.py` |
| Analysis sandbox | Docker, digest-pinned image, stdlib-only Python | `analysis_runner.py` |
| Object storage | Local filesystem or S3 (SigV4) | `object_storage.py` |
| CI | GitHub Actions: node tests, pip-audit, single-head check, pytest on PG16, migration round-trip, docker build | `.github/workflows/ci.yml` |

## 2. Size and layout (measured)

| Item | Value |
|---|---|
| Git-tracked files | 1,049 (969 under `backend/`, 43 under `docs/`) |
| `backend/app` Python | 299 modules, ~47.7k LOC; ~225 modules flat in `app/`; subpackages `routers/` (71-72 files, 14.0k LOC, 339-341 routes), `agent/` (6 files, 1.4k LOC), `connectors/` (16 files) |
| Data/config dirs | `prompts/` (29-30 versioned TOML), `research_types/` (6), `profiles/` (6 discipline), `privacy_profiles/` (3), `guides/`, `statements/` |
| `models.py` | 1,944 LOC, 84 tables, one `Base`, 157 foreign keys (64 to `projects.id`) |
| `schemas.py` | 816 LOC (plus 221 Pydantic classes declared inside routers) |
| Frontend | 70 JS files, ~11.6k LOC (excluding vendor/tests); `app.js` 1,154 LOC; 19 step files (6.6k LOC) |
| Migrations | 119 revision files (0001-0113 + date prefix), 2026-09-07 to 2026-11-25; one head (verified, see TESTING_QUALITY_AUDIT) |
| Tests | 326 `.py` files in `backend/tests` (329 directory entries incl. `gold/`, `golden/`, `__pycache__`); ~3,070 `def test_`; 57 frontend `.test.mjs` |
| Docs | 17 top-level docs, `plan.md` (891 lines, 372 KB), `CHANGELOG.md`, `milestone-reports/` (6 files) |

Top modules by LOC: `models.py` 1,944; `routers/screening.py` 1,267; `exit_conditions.py` 844; `schemas.py` 816; `agent/executor.py` 816; `routers/documents.py` 801; `routers/sources.py` 752; `task_handlers.py` 739.

## 3. Top-level directory roles

| Path | Role | Disposition |
|---|---|---|
| `backend/app/` | Application: routers, domain modules, models, web UI | RETAIN, REFACTOR (see gap analysis) |
| `backend/app/web/` | Static frontend served by FastAPI | RETAIN |
| `backend/arc_retrieval/` | Vendored retrieval service; hand-re-vendored (`NOTICE`) | INVESTIGATE (drift, licence, repo boundary) |
| `backend/migrations/` | Alembic history, ledger `revision_ids.txt` | RETAIN |
| `backend/evals/` | Offline eval harness, `baselines.json` | RETAIN, ADD (gold sets) |
| `backend/data/`, `data/` | Local runtime data / logs / objects (untracked runtime state) | RETAIN (ignored) |
| `docs/` | Spec, data model, decisions, security review, deployment, testing, traceability | RETAIN, REFACTOR (stale snapshots) |
| `milestone-reports/` | Milestone/independent-review records | RETAIN |
| `scripts/` | Plan status/archive, alembic-head check, test-Postgres helper, hooks | RETAIN |
| `.agents/skills/`, `skills-lock.json`, `.claude/` | Contributor-agent tooling | RETAIN |
| `.venv/`, `.venv-retrieval/`, `node_modules/`, `.pytest_cache/` | Local environments (untracked) | not part of product |

## 4. Process and governance artefacts

- `AGENTS.md` / `CLAUDE.md`: contributor rules (task claims in `plan.md`, branch-per-task PRs, independent review for P0/P1, human gates never automated, PostgreSQL only, never import ARC pipeline code, regression test per behavior change).
- `plan.md`: task board with `[x] [?] [~] [ ] [!]` states. Header claims 99 pending (49 `[?]`, 28 `[ ]`, 18 `[!]`, 4 `[~]`) - header claim, not re-counted.
- `docs/decisions.md`: append-only owner-decision log. `docs/traceability.md`: requirement traceability (stale snapshot, see QA-07).

## 5. Checks run in this audit (all non-destructive)

| Command | Result |
|---|---|
| `python scripts/check_alembic_heads.py` | exit 0: exactly one Alembic head (reads migration files only, no DB) |
| `node --test backend/app/web/js/test/*.test.mjs` | 307 tests, 307 pass, 0 fail (3.7 s) |
| `git ls-files` filtered for `.env`, `extraction.cookies` | neither tracked |
| `git status --short`, `git log` | read-only |
| AST/grep scans (import graph, route/auth scan, FK counts) | performed by read-only scouts; scripts wrote nothing to the repo |

Not run, by design: `pytest` (needs a PostgreSQL test database; policy forbids running against a live DB and no disposable instance was provisioned), `alembic upgrade/downgrade`, `pip-audit` (network call; would not send research data but was not requested), Docker build, any LLM-calling code.

# Current architecture (ARCH-001)

Date: 2026-12-07 · Scope: how the system is actually built and how composable it is · Basis: code (`main.py`, `database.py`, `dependencies.py`, `models.py`, `task_*.py`, `stage_*.py`, `gates.py`, `agent/`), measured import graph. See `REPOSITORY_INVENTORY.md` for conventions.

## 1. Shape

A **layered monolith**: one FastAPI process (plus a worker process using the same code), one PostgreSQL database, one SQLAlchemy `Base`, one static frontend.

```mermaid
flowchart LR
  Browser[Vanilla-JS UI + service worker] -->|/api, cookie session| Routers[routers/ 71 files, 341 routes]
  Routers --> Domain[~225 flat domain modules in app/]
  Domain --> Models[models.py: 84 tables, one Base]
  Routers --> Models
  Routers --> Audit[audit.py append-only events]
  Domain --> Agent[agent/: llm, executor, embeddings]
  Agent -->|OpenAI-compatible HTTP| LLM[(LLM provider / local model)]
  Agent -->|HTTP /v1/retrieve| ARC[arc_retrieval service]
  Routers --> Queue[(tasks table)]
  Worker[worker.py + task_runner] --> Queue
  Worker --> Handlers[task_handlers + *_task.py]
  Handlers --> Domain
  Models --> PG[(PostgreSQL 16 + pgvector)]
  Domain --> Obj[(object storage: local/S3)]
  Domain --> Sandbox[Docker analysis sandbox]
```

Request path: `routers/*` -> `dependencies.project_access(roles)` (authN, membership, role, archived-write refusal) -> domain function or inline logic -> `audit.record()` in the same transaction -> response. Long work is enqueued as a `tasks` row and executed by `worker.py` through `task_registry`/`task_runner` with leases, gate re-checks and payload scrubbing.

## 2. Backend

- **Routing**: 74 `include_router` lines in `main.py`, all under `/api`, **unversioned**. FastAPI app version `0.2.0` is the only version.
- **Service layer**: informal. Domain modules exist (e.g. `screening.py` 362 LOC), but routers hold much of the logic: 221 Pydantic classes inside routers (vs 61 in `schemas.py`), 334 direct `db.*` lines in routers; `routers/screening.py` (1,267 LOC) contains queue building, decision append, task orchestration and adjudication and imports `task_handlers`.
- **Authorization**: `dependencies.project_access(roles)` on 310 of 341 handlers; 22 use `current_user` only; 9 auth routes; role sets `owner`, `co_author`, `supervisor`, `reviewer`. `tests/test_role_matrix.py` iterates `app.routes` and fails on uncovered routes.
- **Workflow control**: single source of stage order in `stage_order.py` (per-project frozen `stage_plan_json` derived from `research_types/*.toml`), `stage_machine.py` advances one step and cannot satisfy a gate, `gates.py` holds G1-G11 policy, `exit_conditions.py` (844 LOC) holds readiness checks. `ProjectStage` is a 19-value enum in `models.py`.
- **Async work**: `task_queue.py` / `task_registry.py` (`register(type, on_failure, requires_gate, scrub_payload, max_run_seconds)`, lease contract `ClaimedTask.ensure_owned`) / `task_runner.py` / `worker.py`. 22 handlers registered; `task_runner` imports `task_handlers` for side-effect registration.
- **AI**: a pipeline, not a tool-using agent (see `DATA_AND_AI_ARCHITECTURE.md`).
- **Integrity guards**: 10 `*_guard.py` modules pair an ORM event listener with a Postgres plpgsql trigger (append-only audit, immutable excerpts/notes, claim-needs-evidence, etc.). They are imported at the bottom of `models.py` (lines ~1935-1944), forming the one deliberate import cycle.

## 3. Database

- 84 tables in one namespace. 157 FKs: 64 to `projects.id`, then `sources` 10, `documents` 9, `users` 7, `dataset_versions` 5, `ai_suggestions` 4. 156 FKs have no `ondelete`; project deletion is a hand-listed cascade in `project_lifecycle.py`.
- 42 unique constraints, 162 indexes, 18 check constraints, 71 JSON (not JSONB) columns, 8 composite same-project FKs, 0 row-level-security policies.
- Append-only enforced by triggers (audit, suggestion events, notes, excerpts, claim evidence).
- 119 Alembic revisions, three merge points, all define `downgrade`.
- Table clusters (de-facto domains, inferred from names and FKs; not enforced anywhere):
  identity/tenancy; workflow control (`gates`, `tasks`, `research_runs`, `artifacts`); literature/SLR; theory/ideation; quantitative analysis; qualitative; writing/output; notes and AI governance.

## 4. Frontend

Vanilla ES modules; `web/app.js` (1,154 LOC) boots, `web/js/steps/*.js` are 19 step views (overview, ask, frame, scope, search, sources, screen, criteria, evidence, gaps, results, write, verification, approvals, team, activity, guide, ...). Logic is separated into `*Logic.js` modules with Node tests. No `innerHTML` in app code; strict CSP. **No UI calls found** for datasets, qual coding, ethics pack, analysis plan/run, meta-analysis, design tools, interpretation, journals/submissions, preregistration, replication, alerts, bibliometrics, figures (grep of `app.js` and `js/`; a dynamically built URL could have been missed).

## 5. External boundaries

| Boundary | Mechanism | Assessment |
|---|---|---|
| ARC retrieval | `agent/arc_client.py`: POST `/v1/retrieve`, bearer token, bounded timeout, no redirects, cap 15 sources per run; vendored service imports nothing from `app` | Clean boundary (RETAIN); manual re-vendoring drifts (INVESTIGATE) |
| LLM | `OpenAICompatibleLLM`, standard + local route | Single adapter |
| Scholarly APIs | 10 connectors behind `connectors/base.py`, `factory.py`, breaker store | Good abstraction (RETAIN) |
| Zotero, Google Forms | Server-wide env credentials | Blocks multi-user (SEC-13) |
| Zenodo/OSF/ORCID/preprint | Routes return HTTP 501 | Placeholder |

## 6. Composability verdict

Rating: **2-3 / 5** (inference from the evidence below).

Physically: shallow. Flat `app/`, `models.py` imported by 158 modules, `main.py` fan-out 79, `task_handlers.py` fan-out 41, `exit_conditions.py` fan-out 18.
Logically: ~8 recognisable clusters, but no enforcement (no import rules, no packages), and quantitative, qualitative and mixed-methods tables hang directly off `projects`, so they are reusable only inside a project.

Real assets that already behave like platform primitives: `task_registry` (plugin point), per-project frozen stage chain, prompt registry versioning, DB-level guards, `suggestion_store` (proposal -> human decision -> event), connector abstraction, ARC HTTP boundary, `project_access` dependency.

Findings are in `DOMAIN_DEPENDENCIES.md` (ARC-01 to ARC-13) and `ARCHITECTURE_GAP_ANALYSIS.md`.

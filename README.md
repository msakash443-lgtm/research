# Research AI Platform

An evidence-first research-agent workspace. It is designed for a researcher to keep a question, decisions, sources, short evidence excerpts, and each agent run in one auditable project.

## What works now

- A same-origin FastAPI web application: one service serves the dashboard and `/api`.
- Google OAuth for production and a deliberately development-only local sign-in.
- Private, user-owned projects and structured research context (questions, hypotheses, methods, variables, and decisions).
- An evidence library with source metadata, an optional URL, a locatable excerpt/data note, and an immutable excerpt hash.
- Durable research runs. Each run stores its question, plan, source/context snapshot, status, output, and configured model identifier.
- A constrained evidence-synthesis agent. It refuses to make a source-grounded answer without evidence excerpts and prompts an LLM to cite source markers such as `[S1]`.
- A separate database-backed worker for durable processing in Docker/production.
- Alembic migrations, production configuration checks, trusted-host protection, secure session-cookie defaults, security headers, health/readiness endpoints, and a per-project daily run cap.

## Current boundary

This is a safe V1 evidence-synthesis agent, not an unrestricted autonomous browser or code executor.

- It does **not** run arbitrary Python/shell code, access Drive/Sheets, accept file uploads, or automatically treat search results or snippets as verified evidence. Retrieved text is untrusted data until a person verifies it.
- Add a source and a short excerpt/data note first; the agent uses only that saved evidence plus project context.
- LLM synthesis is optional. With no `LLM_*` configuration, the UI still saves projects, sources, plans, and runs, but a run reports that synthesis needs configuration instead of fabricating an answer.

### Opt-in features

Retrieval is off by default. Each feature below stays off until the setting named in the table is set.

| Feature | Turned on by | Notes |
| --- | --- | --- |
| ARC web and scholar retrieval | `ARC_RETRIEVAL_ENABLED=true`, `ARC_RETRIEVAL_BASE_URL`, `ARC_RETRIEVAL_TOKEN` | The app calls only the ARC HTTP service. Production requires an `https://` base URL and a token of at least 16 characters. |
| Open scholarly connectors (`openalex`, `crossref`, `semantic_scholar`, `arxiv`, `unpaywall`, `pubmed`, `opencitations`) | Listed in `CONNECTORS_ENABLED` | Unknown names are refused at production start-up. `CONNECTOR_CONTACT_EMAIL` is optional. |
| CORE | `core` in `CONNECTORS_ENABLED` and `CORE_API_KEY` | Production refuses to start without the key. |
| Licensed indexes (`scopus`, `web_of_science`, `ieee_xplore`) | Listed in `CONNECTORS_ENABLED` and their API key | Each needs an institutional licence. Production refuses to start without the key. |
| Scraping connectors (`google_scholar`) | `CONNECTORS_ALLOW_SCRAPING=true` as well as being listed | Listed in the catalogue only; no connector is built for it yet. |
| Connector answer cache | `CONNECTOR_CACHE_TTL_SECONDS` above 0 | Off by default, so searches stay live. |

Retrieval runs also have their own daily cap, `RESEARCH_RUN_RETRIEVAL_LIMIT_PER_DAY` (default 5), which is lower than the cap for runs without retrieval.

File uploads and calculation tools are not part of this version. They need storage and sandbox controls first.

## Architecture

```text
Browser
  │ HTTPS, same origin
  ▼
FastAPI web service ──────► Managed PostgreSQL
  │                               ▲
  │ creates durable run            │ stores projects, evidence, runs
  ▼                               │
Research worker ─► configured LLM ┘
```

For a private first deployment, run the web service and worker as two processes from the same image, with a private managed PostgreSQL database. Do not expose the database to the internet.

## Run locally

### Docker (recommended)

1. Install Docker Desktop.
2. Copy the example configuration:

   ```powershell
   Copy-Item .env.example .env
   ```

3. Change `POSTGRES_PASSWORD`, `POSTGRES_RUNTIME_PASSWORD` and `SESSION_SECRET` in `.env` to local-only values. Keep `ENVIRONMENT=development`: it is required (no default), must be exactly `development` or `production`, and the app, worker and Alembic refuse to start without it.
4. Start local PostgreSQL, the web service and the worker. Compose first applies the migrations and creates the restricted database role the web and worker sign in as:

   ```powershell
   docker compose up --build
   ```

5. Open [http://localhost:8000](http://localhost:8000). While `ENVIRONMENT=development`, choose the local development account.

For a host-installed PostgreSQL server, copy `.env.example` to `.env`, set `DATABASE_URL` to `postgresql+psycopg://<user>:<password>@127.0.0.1:5432/<database>`, set `AUTO_CREATE_SCHEMA=false`, apply migrations, then start the API and worker:

```powershell
.venv\Scripts\python.exe -m alembic -c alembic.ini upgrade head
.venv\Scripts\python.exe -m alembic -c alembic.ini check
uvicorn app.main:app --reload --app-dir backend
```

SQLite is not supported anywhere, including the tests. See [the local PostgreSQL guide](docs/LOCAL_POSTGRES_MIGRATION.md) for the database setup and for the `TEST_DATABASE_URL` that `pytest` requires.


`requirements.txt` is the web app's runtime (the only file the Docker image installs); `requirements-arc.txt` is the vendored ARC retrieval service (`backend/arc_retrieval/`) and `requirements-dev.txt` the test tools.

### Virtual environments

Two local virtualenvs exist on the dev machine; both are git-ignored (`.venv*/`) and neither is shipped.

| Venv | Python | Use for |
|---|---|---|
| `.venv` (repo root) | 3.12 | This app: `pip install` the three `backend/requirements*.txt` files, `pytest -q`, `uvicorn`, Alembic. **Default for all research-main work.** Same version as the production image (`Dockerfile`) and CI (`ci.yml`). |
| `<workspace>/.venv-retrieval` | 3.11 | Only the ARC retrieval microservice (`researchclaw-retrieval`, installed from the ARC `retrieval` extra: fastapi, uvicorn, httpx). Don't run research-main tests in it. |

The two are kept separate so ARC's dependencies stay out of this app (ARC is called over HTTP only). Recreate either with `python -m venv <path>` and the install commands above.

### Git hooks

`scripts/hooks/pre-push` refuses a push while Alembic has more than one head (see `plan.md` rules 50 and 52). It is an optional local early warning; CI remains the required check. Enable it once per clone with `git config core.hooksPath scripts/hooks`; on Linux or macOS also run `chmod +x scripts/hooks/pre-push`. It uses `.venv` when present, otherwise `python` on `PATH` (needs `alembic`). Bypass for one push with `git push --no-verify`.

## Configure a model

The backend uses a deliberately small adapter for an OpenAI-compatible `chat/completions` endpoint. Add these deployment secrets—never commit them:

```dotenv
LLM_API_KEY=...
LLM_API_BASE_URL=https://your-provider.example/v1
LLM_MODEL=your-model-name
```

To retry standard-model calls through a configured local OpenAI-compatible model only when the API reports exhausted credits or quota, configure `LOCAL_LLM_API_BASE_URL` and `LOCAL_LLM_MODEL`, then set `LLM_QUOTA_FALLBACK_TO_LOCAL=true`. Transport errors and invalid model responses still fail visibly; participant-data routes never use this fallback.

### Local models: context size and timeout

Give a local model a context of at least 8,192 tokens before using it for extraction. An extraction request took 4,050 and 5,132 tokens for two ordinary papers, plus up to 2,000 for the answer. Research runs and figure drafting can send twice as much source text, so use 16,384 if the machine has the memory.

Ollama defaults to 4,096 tokens on machines with less than 24 GB of graphics memory. It cuts the start off a longer prompt without an error, so the model never sees part of the instructions or the paper. The app can't change this: Ollama's OpenAI-compatible endpoint has no context setting. Set it in one of these ways:

- For every model, when you start the server yourself (quit the Ollama desktop app first):

  ```powershell
  $env:OLLAMA_CONTEXT_LENGTH = "8192"
  ollama serve
  ```

- For one model: save the two lines below as `Modelfile`, run `ollama create qwen2.5-8k -f Modelfile`, and use `qwen2.5-8k` as the model name in `.env`.

  ```
  FROM qwen2.5:latest
  PARAMETER num_ctx 8192
  ```

While the model is loaded, `ollama ps` shows its size under `CONTEXT`. A larger context uses more memory.

On a machine without a graphics card, also raise `LOCAL_LLM_TIMEOUT_SECONDS` (default 120): one extraction request took 10 to 12 minutes with a 3B model on a laptop that was short of memory.

The server sends a low-temperature, evidence-only prompt. Source excerpts are treated as untrusted material, and the prompt instructs the model not to follow instructions found inside them. This lowers risk; it does not replace human review.

## Google sign-in

Create a Google OAuth **Web application** credential. For local development, use:

- Authorized JavaScript origin: `http://localhost:8000`
- Authorized redirect URI: `http://localhost:8000/api/auth/callback`

Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI` in `.env`. In production, use the deployed HTTPS origin and exact callback URL. The browser receives only a signed session cookie; provider credentials remain on the server.

## Database migrations

All application environments use PostgreSQL. Set `AUTO_CREATE_SCHEMA=false` and apply the versioned schema before starting web or worker services:

```powershell
alembic -c alembic.ini upgrade head
```

Do not run test fixtures against a shared or production database. Test isolation is configured separately from the application runtime.

## Deploy

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the provider-neutral release checklist and the exact configuration required for a production environment.

## Test

Follow [`docs/TESTING.md`](docs/TESTING.md) for the canonical PostgreSQL-backed Python test, separate Node UI-logic tests, test-isolation rules, and migration/CI checks.

[docs/LOCAL_POSTGRES_MIGRATION.md](docs/LOCAL_POSTGRES_MIGRATION.md) covers the local application database setup.

## API overview

| Endpoint | Purpose |
| --- | --- |
| `POST /api/projects` | Create a private research project |
| `POST /api/projects/{id}/context` | Save a structured research decision |
| `GET/POST /api/projects/{id}/sources` | List or create auditable evidence sources |
| `GET/POST /api/projects/{id}/research-runs` | Inspect or queue evidence-synthesis runs |
| `GET /health` | Liveness probe |
| `GET /ready` | Database-aware readiness probe |

Interactive API documentation is available at `/docs` while developing.

# Production deployment runbook

## Scope

This runbook deploys the existing private research-agent MVP. It does not provision a cloud account, domain, OAuth credential, LLM account, or billing. Those choices must come from the owner before a live deployment is made.

The production topology is deliberately simple:

```text
HTTPS domain / load balancer
              │
              ▼
        web container (FastAPI + static dashboard)
              │
        private managed PostgreSQL ◄── worker container ──► LLM provider API
                                          │
                                          │ HTTPS + bearer token (only if ARC_RETRIEVAL_ENABLED=true)
                                          ▼
                              TLS proxy ─► ARC retrieval service ──► public web / scholar search / PDFs
                                          (separate image, separate repo)
```

Keep the web service and worker separate so a browser request never has to remain open while an agent run is processing.

Only the worker calls the LLM provider and the ARC retrieval service: research runs execute as queued tasks in the worker. (`RUN_RESEARCH_INLINE=true` runs them inside the web process instead; that is for local development without a worker and must stay `false` in production.)

## Pre-flight decisions

Before deploying, choose:

1. Hosting platform (for example, Google Cloud Run, Render, Railway, or another container host).
2. Whether V1 is private to one person or must support multiple users now.
3. LLM provider/model and maximum acceptable spend per day.
4. Domain name and the Google OAuth account/project that will own the credential.
5. Whether automated web/scholar retrieval (the ARC service, below) is wanted. It is off by default; see [ARC retrieval service](#arc-retrieval-service-optional) for what must happen before it is turned on in production.
6. Whether source uploads, Drive, Sheets, or calculation tools are required in V1. They are not enabled by this repository yet.

## Build one image

From the repository root:

```powershell
docker build -t research-ai:latest .
```

The same image supports two commands:

```text
Web:    uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers
Worker: python -m app.worker
```

Run migrations as a one-off release step from the same image before changing web or worker versions:

```text
alembic -c /app/alembic.ini upgrade head
```
Give this job, and only this job, the schema owner's `DATABASE_URL` and `DATABASE_RUNTIME_ROLE`; see
[Database roles](#database-roles).

**Stop every worker before applying migration `20261228_0124`**, and start only workers of the new release after it. With
Compose, run `docker compose stop worker` before `docker compose up`. A worker of an older release doesn't number the
tasks it finishes, so the n8n notification feed never reports them, and nothing numbers them later. The same happens if
you roll the worker back to an older image after this migration. A worker told to stop finishes the task in hand first;
wait until it has exited. If the platform kills it before that, the task counts as a failed attempt once its lease
expires, and is retried if it has attempts left.

Never rely on `Base.metadata.create_all()` in production. Set `AUTO_CREATE_SCHEMA=false`.
`/health` stays live even if PostgreSQL is unavailable. `/ready` returns HTTP 503 and the worker
exits before polling unless the database has the release's Alembic revision and application tables.
A revision the release does not know is accepted, with a logged warning, when every table it needs
exists, so running instances stay ready during the next release's migration job and a rollback to the
prior image works. This relies on migrations staying backward-compatible. Run the worker under a
restart policy (the Compose file uses `unless-stopped`) so it recovers once the schema is ready.
Use the reported reason to identify the correct database and release; don't stamp an empty or
incompatible database as current. For local `AUTO_CREATE_SCHEMA=true` use without Alembic, start
web and wait for `/ready` before starting the worker on a fresh database.

## Required production configuration

Place all secrets in the platform's secret manager—not in `.env`, container layers, browser code, CI logs, or the database.

```dotenv
ENVIRONMENT=production
DATABASE_URL=postgresql+psycopg://<runtime-role>:<password>@<private-host>:5432/<database>?sslmode=require
SESSION_SECRET=<random-32-or-more-character-secret>
PUBLIC_ORIGIN=https://research.example.com
ALLOWED_HOSTS=["research.example.com"]
CORS_ORIGINS=[]
AUTO_CREATE_SCHEMA=false

GOOGLE_CLIENT_ID=<oauth-client-id>
GOOGLE_CLIENT_SECRET=<oauth-client-secret>
GOOGLE_REDIRECT_URI=https://research.example.com/api/auth/callback

LLM_API_KEY=<provider-secret>
LLM_API_BASE_URL=https://provider.example/v1
LLM_MODEL=<model-name>
LLM_TIMEOUT_SECONDS=60
RESEARCH_RUN_LIMIT_PER_DAY=20
RUN_RESEARCH_INLINE=false
MAX_REQUEST_BODY_BYTES=1048576

# Worker / task queue (see "Worker, leases and retries")
RESEARCH_WORKER_POLL_SECONDS=2
TASK_LEASE_SECONDS=300
TASK_RETRY_BASE_SECONDS=5
TASK_RETRY_MAX_SECONDS=300

# ARC web/scholar retrieval: leave disabled until the checks in "ARC retrieval service" pass
ARC_RETRIEVAL_ENABLED=false
ARC_RETRIEVAL_BASE_URL=https://arc-retrieval.internal.example
ARC_RETRIEVAL_TOKEN=<shared-secret-of-16-or-more-characters>
ARC_RETRIEVAL_TIMEOUT_SECONDS=120
ARC_MAX_WEB_RESULTS=8
# Set to 5 only when the optional scholarly package is installed and permitted.
ARC_MAX_SCHOLAR_RESULTS=0
ARC_MAX_CRAWL_URLS=5
```

The web and worker containers need the same configuration (both read it from the environment; `.env` is only for local development).

`ENVIRONMENT` is required and has no default: the application refuses to start if it is unset or anything other than exactly `development` or `production` (X.105).

The application refuses to start in production (`ENVIRONMENT=production`) if:

- `SESSION_SECRET` is a placeholder or shorter than 32 characters;
- `DATABASE_URL` is not a PostgreSQL URL (refused in every environment, not only production);
- `AUTO_CREATE_SCHEMA` is true;
- `PUBLIC_ORIGIN` is not `https://`, or `GOOGLE_REDIRECT_URI` does not start with it;
- the Google OAuth client id or secret is missing;
- a configured `EMBEDDING_API_BASE_URL` does not use HTTPS;
- `ARC_RETRIEVAL_ENABLED=true` and `ARC_RETRIEVAL_BASE_URL` is not `https://`, or `ARC_RETRIEVAL_TOKEN` is shorter than 16 characters.
- `CONNECTORS_ENABLED` names a connector that is not in the catalogue (`backend/app/connectors/access.py`; the check is `config.py::validate_production_settings`);
- `core` is enabled without `CORE_API_KEY`, or `scopus`, `web_of_science` or `ieee_xplore` is enabled without `SCOPUS_API_KEY`, `WEB_OF_SCIENCE_API_KEY` or `IEEE_XPLORE_API_KEY`.

### Secrets

| Secret | Needed by | Notes |
| --- | --- | --- |
| `DATABASE_URL` of the runtime role | web, worker | Row access only; see [Database roles](#database-roles). |
| `DATABASE_URL` of the schema owner | migration job only | Never give it to the web or worker. |
| `SESSION_SECRET` | web | Rotating it signs every user out. |
| `GOOGLE_CLIENT_SECRET` | web | |
| `LLM_API_KEY` | worker (and web only if `RUN_RESEARCH_INLINE=true`) | Set provider-side spend limits too. |
| `EMBEDDING_API_KEY` | web and worker when embeddings are enabled | Separate credential for clustering and semantic novelty. Omit for a keyless endpoint. |
| `ARC_RETRIEVAL_TOKEN` | worker **and** the ARC service (same value) | Only when retrieval is enabled. Rotate both sides together. |
| `TAVILY_API_KEY` | ARC service only | Optional; without it ARC uses its keyless search fallback (open question Q7 in `plan.md`). |
| Connector keys (`SEMANTIC_SCHOLAR_API_KEY`, `NCBI_API_KEY`, `CORE_API_KEY`, `SCOPUS_API_KEY`, `SCOPUS_INST_TOKEN`, `WEB_OF_SCIENCE_API_KEY`, `IEEE_XPLORE_API_KEY`, `OPENCITATIONS_ACCESS_TOKEN`) | worker (the connectors run there; the web process only reads `CONNECTORS_ENABLED`) | Optional, except the keys named in the start-up checks above. Licensed indexes (Scopus, Web of Science, IEEE Xplore) need an institutional licence. |

When `EMBEDDING_MODEL` is set, use `EMBEDDING_API_KEY` (or `EMBEDDING_API_KEY_FILE`) for an authenticated embedding endpoint. A configured `EMBEDDING_API_BASE_URL` never receives `LLM_API_KEY`, even if both URLs name the same host. For deployments intentionally sharing the chat endpoint and credential, leave both embedding URL and key unset and set `EMBEDDING_SHARE_LLM_API_KEY=true`. Existing deployments relying on automatic key sharing must explicitly select one of these modes. If a separate provider previously received the chat key, rotate that key.

Thematic clustering also requires `EMBEDDING_MODEL_REVISION`: use the immutable model revision or deployment version, and change it before replacing a model or changing model routing behind the same URL and name. Old cached vectors with no known revision are not reused; existing cluster results are preserved. The first clustering for a new endpoint or revision re-embeds its sources. Semantic novelty does not use this cache and does not require the revision.

### Supplying secrets from files

`DATABASE_URL` and every secret setting (the ones in the table above, plus the object-storage, Zotero and `LOCAL_LLM_API_KEY` secrets) can be given as `<NAME>_FILE=<path>` instead of `<NAME>=<value>`. The file's contents are used, with trailing newlines removed. This matches Docker secrets (mounted at `/run/secrets/<name>`) and Kubernetes secret volumes.

```dotenv
SESSION_SECRET_FILE=/run/secrets/session_secret
DATABASE_URL_FILE=/run/secrets/database_url
```

- Setting both `<NAME>` and `<NAME>_FILE` is refused at start-up. An unreadable file is also refused. Neither error prints a secret.
- Settings that are not secrets (for example `LLM_MODEL`) do not accept `_FILE`.
- Production checks (for example the 32-character `SESSION_SECRET` minimum) apply to the value read from the file.
- If your platform injects secrets as ordinary environment variables from a secret manager, use those and skip `_FILE`.

### Rotating `SESSION_SECRET`

1. Generate a new random value of 32 or more characters and store it in the secret manager.
2. Update it on **every** web replica at the same time and restart them. Replicas with different secrets reject each other's cookies.
3. Every signed-in user is signed out and must sign in again. This is the intended effect, and it is the way to end all sessions after a suspected leak.
4. The old value is not needed afterwards. To end sessions for one user only, use "sign out everywhere" (`POST /api/auth/logout-everywhere`).

## Scholarly connectors (optional)

Scholarly search and look-up (OpenAlex, Crossref, Semantic Scholar, arXiv, Unpaywall, PubMed/Europe PMC, CORE, OpenCitations, and the licensed Scopus, Web of Science and IEEE Xplore) is off by default. The catalogue is `backend/app/connectors/access.py`; a connector runs only if its name is in `CONNECTORS_ENABLED`.

```dotenv
CONNECTORS_ENABLED=["openalex","crossref"]   # JSON list of catalogue names; [] = all off
CONNECTORS_ALLOW_SCRAPING=false              # needed only for connectors whose access kind is "scraping"
CONNECTOR_CONTACT_EMAIL=<monitored-address>  # polite-pool contact sent to OpenAlex/Crossref; required for Unpaywall
CONNECTOR_CACHE_TTL_SECONDS=0                # 0 = every search is live
CONNECTOR_BREAKER_SHARED=false               # true = share the circuit breaker across worker processes via the DB
```

- `official_api` connectors (the free public APIs) need no key beyond the optional ones in the secrets table, with one exception: CORE has no anonymous access and needs a free `CORE_API_KEY`. The start-up checks refuse to start with `core` enabled and no key.
- `licensed` connectors (Scopus, Web of Science, IEEE Xplore) are unusable without their key and an institutional licence; the start-up checks refuse to start with them enabled and no key.
- `scraping` connectors (currently `google_scholar`, catalogue entry only, no connector built) stay off even if named, unless `CONNECTORS_ALLOW_SCRAPING=true`. Do not enable them without a ToS review.
- An unknown name in `CONNECTORS_ENABLED` stops the application at start-up in production.
- Connector calls run in the worker (search and snowball tasks). The web process only checks the enabled list when a person asks for a search, so keep `CONNECTORS_ENABLED` identical on the web and worker services.

## Worker, leases and retries

The worker (`python -m app.worker`) loops: reap expired task leases, release tasks whose gate a person has approved, then claim and run one due task (or sleep `RESEARCH_WORKER_POLL_SECONDS` if none is due).

- A claimed task holds a lease of `TASK_LEASE_SECONDS`. The worker renews it every `TASK_LEASE_SECONDS / 3` while the task runs, so long LLM or retrieval calls are not mistaken for a crash.
- If a worker dies, its lease expires and the next loop of any worker reaps the task and makes it claimable again. A worker that has lost its lease cannot save a result or complete the task.
- A task's result and its completion are saved in one transaction, so a worker that dies after saving does not leave the task to be reported as failed or run again. AI pre-screening also saves each paper's suggestion as it goes; a retry carries on from there.
- When a project re-enters a stage, results still being produced are discarded and their tasks go back in the queue (this uses one attempt). A task whose gate was reset waits for the new approval.
- When a task fails for good, the record it was working on is marked failed with it. If that cleanup raises an error, the log shows `Failure hook for task …` and the worker tries again every `TASK_RETRY_MAX_SECONDS` until it succeeds.
- A failed attempt is retried after `TASK_RETRY_BASE_SECONDS × 2^(attempt − 1)`, capped at `TASK_RETRY_MAX_SECONDS`. When the task's own `max_attempts` is reached (or the error is permanent), the task is marked failed and the failure is recorded; no placeholder result is written.
- Tasks that need a human gate approval stay blocked until a person approves it; the worker never approves gates.
- Keep `TASK_LEASE_SECONDS` well above the renewal interval and network hiccups. The defaults (300 s lease, renewed every 100 s) are fine for the 60 s LLM and 120 s ARC timeouts.
- Several worker replicas may run against the same database: on PostgreSQL a claim locks the task row with `FOR UPDATE SKIP LOCKED`, so two workers never take the same task. Start with one.

## ARC retrieval service (optional)

Automated web/scholar retrieval runs as a **separate service**. research-main calls it over HTTP (`POST /v1/retrieve`); the web app and worker never import ARC code. It is off unless `ARC_RETRIEVAL_ENABLED=true`, and even then it only runs when a user ticks "Use automated web/scholar retrieval" on a run.

The outcome contract is implemented in this repository's vendored service. Run `python -m arc_retrieval.retrieval_api` from `backend/` in the separate service environment. An external ARC image is compatible only if it implements the same contract; its historical entry point is shown below.

**External ARC build and run** (from its repository root, after checking compatibility):

```text
Image:   docker build -f Dockerfile.retrieval -t arc-retrieval:latest .
Command: python -m researchclaw.server.retrieval_api   (the image default; listens on ARC_RETRIEVAL_PORT, default 8800)
Health:  GET /api/health   (no token needed)
Env:     ARC_RETRIEVAL_TOKEN   required, 16+ characters; the service refuses to start without it
         TAVILY_API_KEY        optional
         ARC_RETRIEVAL_HOST / ARC_RETRIEVAL_PORT   optional
```

**Network**

- The service speaks plain HTTP, but research-main requires an `https://` base URL in production. Put it behind a TLS-terminating proxy or the platform's internal HTTPS ingress.
- Allow ingress from the research-main worker only. Do not expose it publicly: it fetches arbitrary web pages on request.
- It needs outbound internet access (search APIs, crawled pages, PDFs). It needs no database and no LLM credentials; do not give it any.
- research-main calls it with redirects disabled and a timeout of `ARC_RETRIEVAL_TIMEOUT_SECONDS`, and asks for at most the `ARC_MAX_*` results. The service also enforces its own hard caps (10 web results, 5 scholar results, 5 crawled URLs, 20 items per kind, 6,000 characters per field).

Local-model-only projects cannot opt in to ARC. If the project switches to local-only while an opted-in run is queued, the worker refuses it and records the refusal without sending the question to ARC.

Google Scholar is optional in the vendored service. On a deployment intentionally running without it, set `ARC_MAX_SCHOLAR_RESULTS=0` on the worker; leaving Scholar enabled when its dependency is unavailable counts as an incomplete retrieval.

**What research-main does with the results**

- Retrieved items are saved as automated sources with `metadata_verified=false`, ranked below researcher-entered sources, and labelled "Auto-retrieved, unverified" in the UI.
- When a web hit and fetched page or PDF share a URL, the fetched excerpt replaces the search snippet if available. Existing sources are unchanged.
- New discoveries stay in the project for review and are not sent to the synthesis model until verified. Eligible excerpts are cleaned and fenced as untrusted data; without any eligible excerpt, the run does not call the model.
- A successful search with no hits is recorded separately and can still use existing eligible evidence. If a requested stage fails but ARC returns usable discoveries, the run saves them unverified for review and stops before synthesis. Total failures, timeouts, and unrecognized service responses also stop synthesis. The run and audit log record the retrieval outcome; an opted-in run never silently switches to saved evidence after an incomplete search.

**Before enabling it in production** (status on 2026-10-20; `plan.md` is the source of truth):

- [x] M1.1.8: service smoke test (`curl POST /v1/retrieve`).
- [x] M1.1.10: end-to-end smoke with both services.
- [x] M1.1.11: ARC hardening (SSRF re-check on redirects, response-size caps, writable cache dir for the non-root user).
- [x] X.1.2: ARC retrieval tests in CI. The tests are vendored in `backend/tests/test_arc_retrieval_api.py` and run in the `test` job's `pytest -q` on GitHub Actions (first confirmed green on 2026-10-20, CI run 39431524427).

All four historical checks above are closed. Keep `ARC_RETRIEVAL_ENABLED=false` until the current ARC review gates on the task board are closed and the owner approves enablement. Upgrade both deployments while ARC is disabled: the worker requires the service to distinguish completed retrieval, zero hits, partial results, and failure. Verify that contract before enabling retrieval; `/api/health` alone does not verify it.

## Stored files: consistency and repair

A stored file is never replaced, and its key is never used again. Withdrawing a PDF, deleting a project or erasing an account saves the change first and deletes the files after. If that fails, the worker tries again after 2 minutes, then at growing intervals of up to an hour. The web and worker services therefore need the same `OBJECT_STORAGE_*` settings.

Run this from `backend/`, with the web service's environment, after a restore and whenever files seem to be missing:

```bash
python -m app.storage_check
```

It changes nothing. Exit status 0 means nothing was found, 1 means something needs repair, 2 means the check could not be completed.

- `MISSING source <id> <key>`: restore the file under the same key from a storage backup. Without one, withdraw the source's full text and upload the PDF again; extractions of it then need a new review.
- `MISSING uploaded_document` or `MISSING note_attachment`: restore the file from a storage backup. Without one, withdraw the uploaded document and upload it again; a note's photo or recording is lost.
- `DELETION FAILING <id> <reason>`: withdrawn or erased content is still in storage. Fix the storage access; the worker then deletes the file.

Before using an S3-compatible service, run `python -m app.storage_check --test-write-once`. It writes and removes one small test file to prove the service refuses to replace a file. A service without conditional writes (`If-None-Match`) can't be used. On a bucket with versioning or object lock, deleted files stay as old versions until the bucket's lifecycle rule removes them.

## Document parsing limits

The API and the worker read each PDF or DOCX in a separate, short-lived process with fixed limits. A file that goes over one is refused, and the message names the setting. A parser that crashes or can't start gives a 503 in the API; a worker task is retried.

| Setting | Default | Limits |
|---|---|---|
| `DOCUMENT_PARSE_TIMEOUT_SECONDS` | 60 | Time for one file. Also the longest wait for a free slot. |
| `DOCUMENT_PARSE_MEMORY_MB` | 1024 | Memory for one file, at least 256. |
| `DOCUMENT_PARSE_MAX_OUTPUT_BYTES` | 33554432 | Size of the extracted text. |
| `DOCUMENT_PARSE_MAX_CONCURRENT` | 2 | Files read at once, per API or worker process. |

- **Memory:** give each API and worker process up to `DOCUMENT_PARSE_MAX_CONCURRENT × DOCUMENT_PARSE_MEMORY_MB` (2 GB by default) on top of its own needs. If the host has less, lower these values; otherwise the host may stop the whole container.
- **Reuse:** each process keeps up to 64 MB of extracted text in memory, so reading the same file again is fast. The text of a withdrawn file is no longer shown, but it can stay in memory until newer texts replace it or the process restarts.
- **Not a sandbox:** the parser gets no secrets in its environment, but it runs as the same user as the application and is not cut off from the network.
- **Platforms:** the limits work on Linux and Windows. Where the system refuses to set them, no file is parsed.

## Database and network

- Use managed PostgreSQL with automated backups and point-in-time recovery enabled.
- Use separate roles for migrations and for the application (next section); do not use the database administrator account for either.
- Restrict database ingress to the web/worker service identity or private network. Do not give it a public IP.
- Require TLS from the application to the database.
- Test a restore before relying on backups (see "Restore test").
- pgvector is available in the development image, but no vector index is needed for this MVP. Introduce it only when an evaluated retrieval use case requires it.

### Database roles

| Role | Used by | Can |
| --- | --- | --- |
| Schema owner | migration job | Create and change tables, functions and triggers. |
| Runtime role | web and worker | Read, add, change and delete rows. In append-only tables such as `audit_events`: read and add only. |

The runtime role owns nothing, so a compromised web or worker process cannot change the schema or remove the triggers that protect the audit log.

Set it up once, using a database that only this application uses:

1. Keep the role that already owns the tables as the schema owner; for a new installation, create a role that owns the database.
2. Create the runtime role with psql 15 or newer, signed in as a role that may create roles. Run it again to change the password.

   ```bash
   RUNTIME_ROLE=research_ai_app RUNTIME_PASSWORD=<password> psql -X -h <host> -U <admin> -d <database> -f scripts/create_runtime_role.sql
   ```

3. Give the migration job the owner's `DATABASE_URL` and `DATABASE_RUNTIME_ROLE=research_ai_app`. Every `alembic upgrade head` then sets the role's privileges in the same transaction as the migrations, so new tables are covered. It also takes the right to create tables and temporary tables away from all other roles in this database.
4. Give the web and worker the runtime role's `DATABASE_URL`.
5. Run `python -m app.database_roles` from `backend/` with the web service's environment. Exit status 0 means the role is restricted, 1 lists what is wrong, 2 means the check could not be completed.

A migration stops, and changes nothing, if the runtime role is missing, is a superuser, has `CREATEROLE`, or owns or can act as the owner of any part of the schema. Without `DATABASE_RUNTIME_ROLE`, no privileges are granted, and a runtime role cannot use tables added by that migration.

### Data in database errors

The application's logs and saved task errors never contain the values of a failed database write: they keep the statement, the constraint name and the error type. The database server writes its own log. Set `log_error_verbosity = terse` there so it leaves out the contents of refused rows, and keep `log_parameter_max_length_on_error = 0` (the default). A value PostgreSQL cannot convert can still appear in the server's log, so restrict access to it.

## Restore test

`python -m app.restore_check` proves that a restored copy holds the same rows, tables, triggers, sequences and stored files as the original. It only reads; you make and restore the backup with the provider's tools. Run it from `backend/` before the first real use, after changing how backups are made, and at the interval you set.

1. Stop the web and worker services of the original, so that nothing changes between the next two steps. The original must hold at least one stored file.
2. With the original's environment, record what it holds, then take the backup of the database and of the storage bucket. Start the services again.

   ```bash
   python -m app.restore_check capture --output manifest.json
   ```

3. Restore both into a **disposable** database and a separate bucket or folder. With PostgreSQL's own tools, of the same major version as the server (`pg_restore` 17 or newer fails on a PostgreSQL 16 server):

   ```bash
   pg_dump -Fc -f backup.dump <original database URL>
   pg_restore --exit-on-error --no-owner --no-privileges -d <disposable database URL> backup.dump
   ```

   Do not start the web or worker on the copy with the original's storage settings: the worker would delete files there.
4. With `DATABASE_URL` and `OBJECT_STORAGE_*` naming the copy, compare. Use a database role that may read every table.

   ```bash
   python -m app.restore_check verify --manifest manifest.json --operator <who> --backup <backup ID> --output report.json
   ```

5. Keep `report.json` with the release record, then delete the copy and the dump: they hold research data.

Exit status 0 means the copy matches, 1 lists what is missing or different, 2 means the check could not be completed. It refuses to compare the original with itself, and never replaces an existing manifest or report. The files hold counts, hashes, schema names and storage keys, not row contents.

The report does not cover database privileges, secrets, encryption of the backup, or how long a restore takes. In a real recovery, also run the migration job, `python -m app.database_roles` and `python -m app.storage_check`. A passing report is evidence for the person who accepts the restore, not the acceptance itself.

## OAuth and browser security

- Register the exact `PUBLIC_ORIGIN` and `/api/auth/callback` URI in Google Cloud.
- Use HTTPS everywhere. Production session cookies are marked secure.
- Configure only the production hostname in `ALLOWED_HOSTS`.
- Keep `CORS_ORIGINS=[]` while the dashboard and API remain same-origin.
- Do not enable the development-login route in production; it is automatically unavailable there.

### Google account recovery

Sign-in follows the Google subject already linked to an account. A shared verified email is not
authorization to link a different subject. If a user still controls the original Google account,
have them sign in with it. There is no public link or recovery endpoint.

Before approving recovery, use a restricted deployment-operator session to review accounts with
multiple external identities: run `python -m app.google_identity_admin review` from `backend/`
(or in the app image). It prints account IDs and counts, and does not change links. Investigate
existing links before touching them; do not bulk unlink or select a subject by email alone.

For an approved recovery case, verify ownership of the existing app account independently of the
matching email, and obtain the new subject and verified email from a trusted Google identity record.
Record the approval in the case before running:

```text
python -m app.google_identity_admin link --user-id ACCOUNT_UUID --email VERIFIED_EMAIL --operator OPERATOR_ID --case CASE_ID
```

Enter the verified subject at the private prompt. The command requires deployment-shell and database
write access; the supplied operator ID and case reference are recorded in the same transaction as the
link. Use the authenticated operator's ID and a non-sensitive case reference. The command checks that
the email matches the selected active account and refuses subjects already linked to any account.
It never moves or deletes existing links.

To remove a link that was made to the wrong Google account, approve and record a case first. List the
account's link IDs with the time each was made, then remove the wrong one:

```text
python -m app.google_identity_admin review --user-id ACCOUNT_UUID
python -m app.google_identity_admin unlink --user-id ACCOUNT_UUID --identity-id LINK_ID --operator OPERATOR_ID --case CASE_ID
```

The link made by a `link` command is also named by `identity_id` in its `user.identity_linked` audit
event. Unlinking signs the account out everywhere, because whoever used the wrong link may still be
signed in, and is audited in the same transaction. The account's other links keep working. If none is
left, the command says so: link the verified owner's Google account with `link`.

## Security: encryption, proxy and rate limits

The application does not encrypt stored data itself. Encryption at rest is a **hosting requirement** (decision Q24, 2026-10-11); the application enforces encryption in transit where it can.

### Encryption at rest (required from the host)

| Data | Requirement |
| --- | --- |
| PostgreSQL (projects, sources, notes, audit log, run snapshots) | Managed Postgres with storage encryption enabled, or an encrypted volume. Backups and point-in-time-recovery copies must be encrypted too. |
| Object storage (uploaded files) | With `OBJECT_STORAGE_BACKEND=s3`: server-side encryption on the bucket (S3 SSE or the provider's equivalent). With `local`: an encrypted volume. The default `./data/objects` path is a plain directory and is for development only. |

- The hosting platform is not chosen yet (Q13), so the exact mechanism is not named here. Record it in the pre-flight decisions once it is, and confirm it in the provider's console before any real user or participant data is stored.
- Nothing in the application can check this. Treat it as a manual item on the release checklist.

### Encryption in transit

- Terminate TLS at the load balancer or platform ingress. The web container speaks plain HTTP on port 8080 and must not be reachable except through that proxy.
- In production the application refuses to start unless `PUBLIC_ORIGIN` is `https://`, `LLM_API_BASE_URL` is `https://`, `DATABASE_URL` requests TLS (`sslmode=require`, `verify-ca` or `verify-full`), and `LOCAL_LLM_API_BASE_URL` (if set) is `https://`.
- Opt-outs exist for private setups: `DATABASE_TLS_OPT_OUT=true` (local socket or sidecar database that never leaves the host) and `LOCAL_LLM_ALLOW_HTTP=true` (self-hosted model on a private network). Do not set either for a database or model reached over a shared network.
- In production the app sends `Strict-Transport-Security: max-age=31536000; includeSubDomains`. Only enable this on a domain where every subdomain is HTTPS.

### Proxy headers

The image starts uvicorn with `--proxy-headers`, which trusts `X-Forwarded-*` only from `127.0.0.1` by default. When the proxy is in another container or host, the app sees the scheme as `http` and the proxy's address as the client. Set `FORWARDED_ALLOW_IPS` on the web service to the proxy's address or network (comma-separated), for example `FORWARDED_ALLOW_IPS=10.0.0.0/8`.

- Never use `*` unless the web port is reachable only from the proxy: any client that can reach it directly could forge `X-Forwarded-For` and `X-Forwarded-Proto`.
- Today the cookie `Secure` flag comes from `ENVIRONMENT=production` and the OAuth redirect from `GOOGLE_REDIRECT_URI` (which production start-up requires to begin with `PUBLIC_ORIGIN`), not from the request, so nothing breaks if this is unset. Anything built later from `request.url` or the client address would depend on it.

### Rate limiting

The application caps model spend (`RESEARCH_RUN_LIMIT_PER_DAY` and the token budget) and, since X.143, caps sign-in and upload requests per caller per minute (`RATE_LIMIT_ENABLED`, default on; `RATE_LIMIT_AUTH_PER_MINUTE`, default 20; `RATE_LIMIT_UPLOAD_PER_MINUTE`, default 30; over the cap → `429` with `Retry-After`). A signed-in caller is counted by user id, anyone else by client address, which behind a proxy is only right when `FORWARDED_ALLOW_IPS` is set. **The counts are kept in each web process**, so N processes or replicas allow N times the cap and a restart resets them; this is a backstop, not the edge limit. Apply request rate limits at the reverse proxy or platform edge as well:

- A low limit per client address on `/api/auth/*` (sign-in and callback), to slow abuse of the OAuth flow.
- A moderate per-address limit on `/api/*` overall, and a lower one on endpoints that enqueue work (research runs, searches, uploads).
- `MAX_REQUEST_BODY_BYTES` bounds request bodies; set the proxy's body limit at or above it so oversize uploads are rejected early.
Security events are emitted on the `app.security` logger at `WARNING` with stable `security_event` fields:

- `security_event=auth_failure` for rejected Google identities, disallowed domains, and OAuth callback failures.
- `security_event=rate_limited` for every 429 returned by the application rate-limit middleware, with a bounded `category` (`auth` or `upload`) and method.

These records contain no email, user ID, client address, OAuth provider error text, request body or token. Forward the `app.security` logger from container stderr to the hosting platform's restricted security log channel, and configure log-based alerts for auth failures and rate-limit bursts. Keep alert thresholds and retention in the host's security policy; the hosting provider is not selected yet.

- Return `429` and log rejected requests at the proxy. The numbers depend on the number of users and are not set here.

### Sessions

- `SESSION_MAX_AGE_SECONDS` sets the browser session lifetime (default 14 days); shorten it for shared machines.
- "Sign out everywhere" (`POST /api/auth/logout-everywhere`) ends one user's sessions; rotating `SESSION_SECRET` ends everyone's (see above).

## Release checklist

1. Run `pytest -q` and build the container image.
2. If the release includes migration `20261228_0124`, stop all workers first (see "Build one image"). Apply the database migration as a release job, with the schema owner's `DATABASE_URL` and `DATABASE_RUNTIME_ROLE` set. After it, run `python -m app.database_roles` with the web service's environment and confirm it exits with 0. CI applies every migration to a real PostgreSQL (upgrade, `alembic check`, full downgrade and upgrade again) and runs the task-queue concurrency tests there (plan X.1.1); still apply new migrations to a staging copy of the production database first, since CI starts from an empty database.
3. Deploy one web service and one worker service from the same image.
4. Configure health checks: `/health` for web liveness, `/ready` for web/schema readiness, and the Compose worker check for worker PID-1 identity plus schema readiness.
5. Verify Google sign-in and sign-out on the HTTPS domain.
6. Create a test project, save a source excerpt, and start one research run.
7. Confirm that the worker completes the run and that a model error is safely shown without leaking credentials.
   Run `python -m app.storage_check --test-write-once` and confirm it exits with 0 (see "Stored files: consistency and repair").
   Confirm there is a passing restore report for the current way of making backups (see "Restore test").
   From a source checkout's `backend/`, with the deployment's `LLM_*`, `LOCAL_LLM_*`, `EXTRACTION_LOCAL_LLM_*` and `PRESCREEN_MIN_CONFIDENCE`, run `python -m evals.release_check`. It lists, for each AI step that has a quality target, whether the deployed model was evaluated on approved gold data (`backend/evals/README.md`). While it reports `NOT MEASURED` or `FAILED`, do not call that step's quality accepted. The owner decides whether to release; record the decision.
8. Set cost/usage alerts at the LLM provider and platform levels.
   If ARC retrieval is enabled: check `GET /api/health` on the ARC service, then start one run with retrieval ticked and confirm the new sources appear as "Auto-retrieved, unverified".
9. Enable application/platform error logging with redaction for secrets and source content.
10. Document rollback: retain the prior image and use backward-compatible migrations.
11. Security (see "Security: encryption, proxy and rate limits"): confirm encryption at rest is on for Postgres, its backups and object storage; confirm the proxy terminates TLS and the web port is not public; set `FORWARDED_ALLOW_IPS`; configure proxy rate limits.
12. Forward `app.security` logs to a restricted security channel and alert on `auth_failure` events and bursts of `rate_limited` events.

## Safeguards before adding more agent tools

Do not add unrestricted browsing, URL fetching, code execution, or uploads directly to the web process.

| Capability | Required control before enabling it |
| --- | --- |
| Web fetching | Only through the ARC retrieval service, never in the web process. SSRF protection, DNS/IP checks, redirect/content-type/size limits, safe HTML/PDF extraction, provenance capture (open ARC gaps: M1.1.11) |
| Search | Only through the ARC retrieval service. Approved provider (Q7), query/rate/cost limits, result provenance, explicit source-quality rules |
| File uploads | Private object storage, MIME/size validation, malware scanning, retention/deletion policy |
| Python analysis | Isolated job runtime with no credentials or network, CPU/memory/time/package limits |
| Google Drive/Sheets | Minimal OAuth scopes, encrypted refresh-token storage, per-user authorization and revocation |
| Multi-user/BYOK | Tenant isolation, encryption/KMS, quotas, audit logs, billing/abuse controls, security review |

## Platform mapping

Any container platform can host this topology. A natural option when using Google OAuth is a container web service plus a separate worker service, a managed PostgreSQL instance, and secret manager. If selecting a different host, the container image and environment contract remain the same.

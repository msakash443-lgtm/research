# n8n task notifications (X.283)

The first workflow polls a project-scoped, read-only app API for terminal task summaries and emails each event. The Research app remains the source of truth; n8n cannot enqueue or mutate tasks, read source documents, or approve research gates.

## Setup

1. Apply the current Alembic migrations and run the app. On this workstation the existing Compose stack uses the loopback PostgreSQL host port `55432` because `5432` is occupied; the web app remains on `http://127.0.0.1:8000`.
2. Sign into the app as the project owner and create an n8n token:

   ```http
   POST /api/projects/{project_id}/n8n/tokens
   Content-Type: application/json

   {"name":"Research task notifications"}
   ```

   The response contains the plaintext token once. Store it in an n8n **Header Auth** credential with header name `Authorization` and value `Bearer <token>`. The database stores only the SHA-256 digest. The token can only read minimal terminal task summaries for its project. Never place it in a workflow export, URL, note, or execution data.
3. Import `integrations/n8n/task-completion-notifications.json`. In **Build poll URL**, replace `REPLACE_WITH_PROJECT_ID` with the target project UUID. Change the app URL if n8n is not running in Docker Desktop on the same host. `host.docker.internal:8000` is the example address for a container reaching the host-published app port; it is included in the development `ALLOWED_HOSTS` default. In production, configure `ALLOWED_HOSTS` to the app's actual hostname(s) only.
4. Attach the Header Auth credential to **Read task events**. Configure the SMTP credential, sender, and recipient on **Send task email**. The workflow is intentionally inactive after import; test it manually, then activate it.
5. Inspect delivery once, then revoke a token when retiring or replacing it:

   ```http
   GET /api/projects/{project_id}/n8n/tokens
   DELETE /api/projects/{project_id}/n8n/tokens/{token_id}
   ```

   Both requests also work while the project is archived; a token keeps working there until it is revoked. Token listing returns metadata only. Only project owners can create, list, or revoke tokens; those actions are audited without credential material.

## API contract

`GET /api/projects/{project_id}/n8n/task-events?limit=100` accepts either the signed-in user's app session or `Authorization: Bearer <project-token>`. Supplying a token scopes access to its exact project; another project ID returns 404. A token starts with the tasks that end after it was created, so importing the workflow does not backfill old task notifications.

- Each response carries a `cursor`; pass it back as `after` to read what follows. Tasks are numbered as they end, and a response never skips one that is still being saved, so none can appear behind a cursor. If a task is still being saved after three seconds, the answer is 503: poll again with the same cursor. Repeating a GET has no read-side effects; tasks completed between reads may appear in a later response. The example workflow advances its cursor only after its email node succeeds.

An email can repeat but is not skipped: if sending fails, or n8n crashes before saving its cursor, a later run sends that page again. An accepted email can still be lost by the mail system, so check task status in the app when it matters. The task UUID is included in each message for reconciliation. SMTP or n8n failure never changes the task's app status; the API remains available for polling after recovery. Polling returns up to 100 events per run; subsequent runs continue from the last successfully notified task.

The exported workflow contains no credential IDs or secrets. It has placeholders for the project, recipient, app URL, and SMTP setup. Do not commit a workflow exported after adding credentials or project-specific values.

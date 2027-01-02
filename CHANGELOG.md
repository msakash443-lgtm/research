# Changelog

All notable user-facing changes to this app are recorded here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Internal-only work (plan.md bookkeeping, test-only changes, refactors with no behaviour change) is not listed.

**Backfill note.** The repo has no git tags. The entries below cover the git history from 2026-09-10 to 2026-11-21 (89 commits) and are grouped under the app version reported by `backend/app/main.py` (`0.2.0`). Commit hashes are given so each entry can be traced with `git show <hash>`. Entries were derived from commit messages and the plan.md milestone closures, not from a line-by-line diff.

## [Unreleased]
- **Changed:** When the AI extracts a field and quotes the paper word for word but names the wrong page or section, the app now corrects the location if the quote is on exactly one page. Before, one wrong page discarded the whole extraction. The Verify extraction screen shows what the AI had cited. A quote that isn't in the paper, or that is on several pages with none of them cited correctly, is still rejected.
- **Fixed:** Words no longer run together in the text of some PDFs, mostly ones made with LaTeX. Quotes saved from such a PDF before this change still match.
- **Changed:** Checking a quote against a PDF ignores missing or extra spaces when nothing matches with the spaces as written. Letters, punctuation and word order must still be the same.
- **Fixed:** The idea brief says that it needs a selected idea before it is ready for G1. The form called the idea optional and gave no reason.
- **Fixed:** A saved highlight shows on its source card at once, not only after a reload.
- **Fixed:** Results check shows the title-and-abstract and full-text screening counts.
- **Fixed:** The failures table on Activity shows times in your own time zone. It labelled the server's local time as UTC.
- **Fixed:** When G4 can't be approved, the message names the paper by title, not by its internal id.
- **Fixed:** AI steps that need a structured answer, such as extraction, prescreening and figures, now send the model the exact format its answer is checked against. Before, the model had to guess it, and smaller local models often failed after three attempts. Each of these requests is somewhat longer.
- **Fixed:** Literature review projects can move past the Scoped stage. They, mixed-methods and qualitative projects were held back by gates that are not part of their research type; each type now waits only for its own earlier gates.
- **Fixed:** Crossref searches and the landscape scan return the most relevant papers first. A search with a result limit could return unrelated papers before: re-run Crossref searches made earlier.
- **Fixed:** The Numbers tab on the Write screen loads again instead of showing "Not Found".
- **Security:** The replication package no longer contains email addresses of invited people, or of whoever took a manuscript review snapshot. Packages exported earlier may contain them: check before sharing one.
- **Added:** Project invitations expire after 30 days; inviting the address again renews them. An owner can withdraw a pending invitation on the Team screen, and the invited person can decline it.
- **Fixed:** An owner who is removed while their request is waiting can no longer invite or remove members. Accepting an invitation while an owner corrects it no longer fails, and gives the corrected role.
- **Fixed:** Erasing an account also deletes the invitations sent to its address, and the personal data export now lists them.
- **Added:** Change a figure by describing the change. On the Figures screen, "Ask again" on an AI proposal takes an instruction such as "rename Trust to Interpersonal trust" and proposes the changed figure; each answer continues from the one before. `POST /api/projects/{project_id}/figures/{figure_id}/edit-requests` does the same for the newest accepted version (API). A change that would leave errors, quote text the document doesn't contain, or start from an outdated version is refused, and nothing is accepted for you.
- **Added:** Figure quality scores (API): `GET …/figures/{figure_id}/versions/{number}/quality` scores a version from 0 to 100 for quoted evidence, errors, warnings, label length, crossing links, colour contrast and, with `?preset=`, the journal's column width. Each score shows what was measured and its formula. No AI is involved.
- **Added:** Figure review (API): every project member can comment on a figure version, on one of its elements or on the whole figure, and an owner or supervisor can record their approval of a version. Comments and approvals stay with the version they were made on. An approval is a record only: nothing waits for it.
- **Added:** `GET /api/projects/{project_id}/suggestions?parent_id=` lists the answers that followed a suggestion.
- **Added:** Statistical charts (API): `POST /api/projects/{project_id}/figures` with `kind: "statistical_chart"`, `analysis_run_id`, `table` and `chart` draws a bar chart of means with SD error bars, or a correlation heatmap, from an analysis run's stored output. No AI is involved, and a chart can't be edited. Only a run that the current G8 approval covers can be charted or exported. Behind `RESEARCH_FIGURES_ENABLED` (default off).
- **Added:** Figure elements can cite project sources (API): a node or edge may carry `source_ids`. A source that is not verified, is retracted, or is a preprint in a peer-reviewed-only project is refused with `unverified_source`, and blocks the export if that happens later. The exported SVG lists the cited sources below the figure in the project's citation style.
- **Added:** Figure checks for the project's discipline. In psychology, a mediation edge without an "indirect effect" label gets a warning; in management studies, so does an edge without a hypothesis number, or numbers that skip. Warnings don't block the export.
- **Added:** Journal presets for figure export (API): `…/export.svg?preset=nature|elsevier|plos_one&column=single|double` uses the journal's font and smallest text size, and refuses a figure that is too wide for the column.
- **Added:** An invitation to a project now shows at the top of the app when you sign in with the invited address, with a button to join. Owners see pending invitations under Team. No email is sent, so tell the person to sign in.
- **Changed:** Inviting an address again corrects its pending invitation instead of adding a second one, and inviting someone who is already a member is refused. Removing a member also cancels any invitation they had not answered.
- **Fixed:** The Assistant tab on the Write screen opens again, with its actions and proposals.
- **Changed:** Semantic novelty and the unsaved landscape scan now need a `POST` request (`…/idea-brief/semantic-novelty` and `…/idea-brief/landscape-scan/preview`); the `GET` routes are gone. Supervisors and reviewers no longer see the landscape scan form, which always refused them.
- **Added:** A Figures screen, shown while `RESEARCH_FIGURES_ENABLED` is on. Upload your manuscript or proposal, read the extracted passages, ask for a conceptual framework or methodology flowchart, and see the drawing with its findings before you accept, correct or discard it. Each version shows the model, prompt, date and who accepted it, and can be exported as SVG once it has no errors. If the AI fails, the screen says why, and you can retry or draw the figure yourself.
- **Fixed:** Text typed while an earlier version of a section is being restored no longer replaces the restored version by itself. Both are shown and you choose what to keep.
- **Fixed:** Reopening a section no longer warns that your unsaved text is older than a newer version when that version was your own last save.
- **Added:** Under Versions, you can look for unsaved text that this browser kept before it recorded who wrote it. It warns that the author is unknown before showing anything. Text not marked as yours is recorded as pasted until you say what it is.
- **Added:** The Inbox says how many offline captures on this device will never sync because they were saved before the browser recorded an account. Their text is not shown.
- **Fixed:** Cancelling the choice for one conflicting offline edit no longer holds up your other offline captures.
- **Added:** Operators can remove a wrong Google link with `python -m app.google_identity_admin unlink`. The account is signed out everywhere and the change is audited. `review --user-id` lists an account's links. See "Google account recovery" in `docs/DEPLOYMENT.md`.
- **Changed:** `/ready` and worker startup now refuse a database that lacks a column or constraint its migration version should have, and name what is missing.
- **Security:** The AI's screening judgment on a record now stays hidden in more places until you have decided that record yourself. The audit trail and its export leave out the events that reveal it, the seed check shows its result once you have decided every seed paper it asked about, and a sampled AI exclusion can be seen and reviewed only after your own decision. This applies to every role, owners included.
- **Added:** `python -m app.restore_check` tells operators whether a restored backup holds the same database contents and stored files as the original, and writes a report to keep. See "Restore test" in `docs/DEPLOYMENT.md`.
- **Added:** `python -m evals.release_check` shows whether each AI model a deployment uses has passed the screening and extraction quality checks on approved reference data. Nothing has been measured yet, so it currently reports `NOT MEASURED`.
- **Security:** The web and worker can sign in to PostgreSQL as a restricted role that can't change tables or remove the protection of the audit log. Set `DATABASE_RUNTIME_ROLE` on the migration job and give the web and worker that role's `DATABASE_URL`; `python -m app.database_roles` checks the result. See "Database roles" in `docs/DEPLOYMENT.md`.
- **Security:** When saving to the database fails, the application's logs and the saved task error no longer contain the data that was being saved.
- **Changed:** Docker Compose now applies the migrations itself and creates the restricted role before the web and worker start. **Breaking for operators:** set `POSTGRES_RUNTIME_PASSWORD` in `.env` before the next `docker compose up`. A database created with `AUTO_CREATE_SCHEMA=true` has no migration history and is refused.
- **Fixed:** Deleting a project whose only history is a saved figure or a findings review is refused with the reason instead of failing with a server error.
- **Security:** PDF and DOCX files are now read in a separate process with limits on time, memory and text size, so a hostile or broken file can't stall or crash the app. A file over a limit is refused and the message names the limit. Operators: allow about 2 GB of extra memory for each API and worker process, or lower the new `DOCUMENT_PARSE_*` settings.
- **Changed:** Opening a stored paper again, or checking its quotes, reuses the text already extracted from the same file instead of reading the whole file each time.
- **Fixed:** A storage or database failure while a paper's PDF is withdrawn, a project is deleted or an account is erased no longer leaves a record that points to a missing file. The change is saved first and takes effect at once; if storage is down, the worker deletes the file later instead of the request failing.
- **Fixed:** When two PDFs are stored for the same paper at once, the first is kept and the second is refused. An upload that failed halfway no longer blocks uploading a corrected file.
- **Added:** `python -m app.storage_check` tells operators which records point to a missing file and which file deletions keep failing. With `--test-write-once` it also proves that the storage service refuses to replace a file.
- **Changed:** S3-compatible storage must support conditional writes (`If-None-Match`). A service that refuses them can no longer store files, because two uploads at once could overwrite each other. `OBJECT_STORAGE_S3_CONDITIONAL_PUT` is removed.
- **Fixed:** The evidence table, coverage matrix, conflicts and agreements, gap candidates, literature summary and findings map now use the same extraction that gate G4 checks. A newer extraction that nobody has verified no longer hides behind an older verified one, and a paper that is no longer included no longer counts as verified evidence. Replaced extractions can still be opened under "Earlier extractions". A findings map that relied on such evidence must be regenerated before G9.
- **Fixed:** A Web of Science search with a result cap no longer fetches some records twice and misses others. This happened when the last page needed fewer records than the first, for example with a cap of 75.
- **Fixed:** Running a saved search again, by hand or through an alert, now keeps the result cap it was first run with instead of going back to 500.
- **Fixed:** A database search no longer stops at a page whose records are all unusable when the service has more pages.
- **Fixed:** After the analysis plan (G8) is approved again, the Numbers list offers only results of current runs and their robustness checks. A number in the manuscript that still comes from an earlier run is reported by the section link check, and the manuscript can't be exported until it is replaced.
- **Changed:** A source or its claims can be edited or verified while its metadata is being checked against scholarly services; they no longer wait for the check. If the metadata changes meanwhile, it is checked again.
- **Fixed:** When the side panel looks for evidence, a passage nobody has verified is no longer described to the AI as verified because its source was merged into a verified one.
- **Fixed:** n8n task notifications no longer miss a task that is saved while another poll is under way, and the example workflow, which stopped at its first step, now runs and sends emails with the task's status, type and finish time. The feed uses one `cursor`/`after` value instead of the finish time and task ID: import the example workflow again.
- **Fixed:** Project owners can list and revoke n8n tokens while the project is archived. Two revocations at once are audited once.
- **Security:** The replication package no longer shows the AI's screening suggestions for records you have not decided yourself. The manifest says how many were withheld; decide those records and export again to include them.
- **Fixed:** Every top bar control, including Sign out, stays on screen at any window width. Controls move to another row when they do not fit, and on phones the theme picker no longer covers the app name.
- **Fixed:** The workspace and the sign-in screen start directly under the top bar again, instead of one full screen further down.
- **Fixed:** Screening keys no longer record decisions after you move to the Inbox, Privacy, another step or another project, or while a side drawer is open. Leaving the queue during a bulk decision stops it; the message says how many were recorded, and the rest stay in your queue.
- **Fixed:** When you switch projects or steps quickly, a slow answer from the earlier one no longer replaces the one you are on. Its open dialogs close, so a gate reason or an idea can't be saved to the wrong project. Drafts in the Capture window stay open.
- **Fixed:** The formal analysis can run only after a person approves the analysis plan (G8), and only on the plan that approval covers. After going back and approving G8 again, a fresh run is enough for G9: earlier runs stay on record but no longer block it, and the findings map must be regenerated from the new run. If the G8 approval changes while an analysis is running, its result is discarded. Research types without G8 are unchanged.
- **Changed:** Robustness checks now run after G8 is approved instead of before, on a run made under the current approval. Their variants are kept as comparisons and are not part of the G9 findings map.
- **Fixed:** Going back to an earlier stage now also stops background work already in progress from saving a result based on the old stage. The result is discarded and the work starts again, after the gate is approved again if it needs one. A Zotero push still records the items it has already created.
- **Fixed:** Background work that saved its result just before the worker stopped is no longer reported as failed or run a second time. When work fails for good, its research run or paper lookup is always marked failed too.
- **Fixed:** Approving a gate can no longer put a task that is already running back in the queue, and the audit log lists only the tasks actually released.
- **Changed:** Once G3 is approved, the screened records can't change until someone reopens screening. This now also covers adding, importing and merging sources, new and repeated database searches, Zotero pulls, web retrieval in research runs, AI pre-screening, auto-exclude settings and the review of sampled AI exclusions. Work queued before the approval ends with the reason and saves nothing. Scheduled search alerts wait and run after the reopen. The audit log records which papers each G3 approval covered, and a re-entry keeps the earlier approval's date and note.
- **Security:** Participant data stays off the standard AI model unless the operator has allowed it there. Each uploaded document needs an answer to whether it contains participant data (at upload, or later through the new classification request); until someone answers, figure drafting, checking and correction use only the local model. Once a project holds participant data, the Assistant, stage guidance, side-panel actions, section drafting, front matter and research runs also use only the local model, and semantic novelty and web retrieval are refused. Without a local model these are refused with the reason. Documents uploaded before this update count as unanswered. Literature steps such as screening and extraction are unchanged.
- **Security:** Locking a paper, note or section as "never send to AI" now also leaves out section claims that rest on the paper and earlier Assistant answers that were given the paper or note. A lock, or a change to the project's AI settings, made while an AI task is running stops its next request.
- **Fixed:** Verifying an extraction now covers the exact PDF that was checked. If that PDF is withdrawn or replaced, the extraction must be verified again before it counts for G4, meta-analysis, gap finding or interpretation. PDFs can still be withdrawn after G4; the project then cannot advance until a person reopens the gate and the evidence is checked again. The earlier review stays on record. After upgrading, extractions whose reviewed PDF was already withdrawn or replaced need a new review. **Breaking for API clients:** the verify request needs `pdf_sha256`, which the verification queue returns.
- **Fixed:** Manuscript export is refused when a cited source has been retracted since the section was written, and the refusal names the section and source. The section link check and the drafting and submission conditions report it too. The source keeps its verified title, authors and other details.
- **Security:** Queued AI work stops when the person who asked for it can no longer edit the project, or the project is archived. This covers side-panel actions, section drafting, front matter, figures, extraction, pre-screening, seed checks, clustering and research runs. Nothing more is sent, an answer still in progress is discarded, and the refusal is recorded in the audit log. Pre-screening suggestions saved before that point are kept.
- **Security:** Google Forms import is limited to the exact forms listed for each project and needs G7 design and ethics approval before Google is contacted. **Breaking for operators:** `GOOGLE_FORMS_ALLOWED_PROJECT_IDS` is replaced by `GOOGLE_FORMS_PROJECT_FORMS` (JSON object of project UUID to form ids, default empty). Imports are refused until it is set.
- **Fixed:** Web retrieval no longer fails a research run when a fetched page contains binary data. Non-text responses are not read as pages; the search snippet is kept.
- **Fixed:** A release stays ready, and its worker starts, when the database has been migrated ahead of it and its tables are present, so migration jobs and rollbacks no longer take it down.
- **Fixed:** The Docker Compose worker restarts until the database schema is ready, instead of staying stopped.
- **Fixed:** While recovered manuscript text is waiting for Use or Discard, the section is read only, so typing can no longer overwrite it.
- **Fixed:** Thematic clustering no longer mixes cached embeddings from different endpoints or model revisions. Set `EMBEDDING_MODEL_REVISION` before running clustering; previously saved clusters remain available.
- **Security:** Embedding endpoints no longer inherit the chat API key by default. Configure a dedicated embedding key, or explicitly opt in to sharing the chat key when embeddings use the chat endpoint.
- **Fixed:** Incomplete web or Scholar retrieval stops research synthesis instead of silently falling back to saved evidence. Partial discoveries are kept for review; successful searches with no hits are recorded separately.
- **Fixed:** Research synthesis uses only eligible, verified sources with evidence excerpts. New web and Scholar discoveries stay available for review without being sent to the synthesis model before verification.
- **Security:** Updated the PDF parser to `pypdf` 7.4.2 to fix CVE-2026-150312 and GHSA-rvrg-hgq3-7xhv (large memory use when decoding streams).
- **Fixed:** Offline captures replay in the order they were queued, even when two are saved in the same millisecond or the device clock moves backward.
- **Fixed:** ARC retrieval keeps crawled-page and PDF text when it matches a web search hit, instead of saving only the snippet. Existing sources are not overwritten.
- **Fixed:** Local-model-only projects cannot send research questions to automated web or scholar search. Runs still queued when the project switches to local-only are refused and logged.
- **Fixed:** Thematic clustering no longer hangs on projects that have a token budget and need more than one batch of embeddings. If clustering fails partway, a retry reuses the embeddings already paid for.
- **Fixed:** Unsaved manuscript drafts kept in the browser are offered only to the account that wrote them, so co-authors sharing a browser cannot see, replace or discard each other's text. Drafts kept before this update have no recorded author: they stay on the device but are no longer offered. Save open sections before updating.
- **Fixed:** Manuscript edits made during a pending save survive navigation. Confirming an older save no longer clears newer unsaved text.
- **Fixed:** If someone signs in to a different account in another tab, an open manuscript section can no longer save or restore under that account. The text stays on the device and is sent when the original account signs in again.
- **Security:** The replication package no longer includes n8n token records, which hold token hashes. The audit log in the package still names each token that was created.
- **Fixed:** Offline captures and note edits sync only to the account that created them. Older pending captures without an identified owner stay on the device and are never synced automatically.
- **Fixed:** Google sign-in no longer links an unfamiliar Google account just because it has the same verified email. Established sign-ins still work; recovery links require explicit operator approval and are audited.
- **Fixed:** `/ready` and the worker refuse empty or incompatible database schemas instead of treating a successful connection as readiness. `/health` remains a liveness probe.
- **Fixed:** The "database is N migration(s) behind" message now counts every pending migration when the migration history contains merged branches.
- **Added:** Project owners can issue project-scoped n8n credentials to poll task-completion/failure notifications; credentials are revocable and expose only minimal terminal task metadata. The development trusted-host default permits Docker Desktop's host gateway for the n8n poller.
- **Fixed:** ARC retrieval now reports when Google Scholar search is unavailable instead of presenting an empty paper list as a completed search.
- **Fixed:** Licence-checked PDF retrieval also starts when a voting change or undo settles full-text inclusion. Approved screening must be reopened before switching review modes.
- **Fixed:** Experimental studies can lock the analysis specification before collecting data. After human G8 approval, the owner can bind that specification once to a matching dataset without changing the tests, variables or seed.
- **Fixed:** Gap and research-question suggestions now exclude retracted, unverified and AI-locked papers before building candidate descriptions. Each suggestion records a fingerprint of the model input.
- **Fixed:** Literature summaries require final full-text inclusion, omit gaps without qualifying evidence and preserve section references and gap evidence in Markdown.
- **Added:** Manuscript review can be assembled deterministically and stored as an immutable, hash-identified snapshot; snapshots never alter manuscript sections.
- **Added:** Section assistance can propose outline, critique or language suggestions from bound claims; each result remains a reviewable suggestion and never changes a manuscript section automatically.
- **Added:** Methodology advice is available as a model-backed suggestion with recorded prompt/model/input provenance; genre outlines and deterministic writing checks remain advisory and never alter manuscript text.
- **Fixed:** Bulk requests made during an open-access lookup retain each requested schema and requester. A successful lookup queues each requested extraction once.
- **Fixed:** The evidence table refreshes individual task changes during bulk work and distinguishes PDF lookup failures from extraction failures.
- **Fixed:** Verify extraction opens the exact paper and schema selected in Evidence. If it has been superseded, the reviewer must choose again.
- **Fixed:** Stage coach recommendations show the project condition and link to its review screen. Model text cannot supply the destination.
- **Fixed:** Research Assistant excludes AI-locked papers, checks the next gate and pairs replies with their questions even when requests overlap. Older messages remain visible but are not sent as history without an explicit question link.
- **Fixed:** Switching projects or conversations clears unsaved Assistant drafts and note selections. Reloading a conversation preserves the reply selected for refinement.
- **Fixed:** The Assistant launcher now uses the selected theme’s text sizes and panel corners.
- **Fixed:** The design reference lists spacing, typography, motion and editor provenance tokens alongside each theme’s colours.
- **Fixed:** Member removal locks the project and membership row before checking the last-owner invariant, preventing concurrent removals from leaving a project without an owner.
- **Fixed:** When a scheduled search alert re-run is refused (for example the alert was removed or its search can no longer be re-run), the task now fails right away with the reason instead of being retried several times with a hidden internal error.
- **Fixed:** Saving an Assistant note to another project now requires a write role there (reviewers and supervisors are refused) and refuses archived destinations; a note capture can no longer attach to a conversation from another project; captured ideas now record their id in the audit event.
- **Fixed:** In the Evidence table, papers-as-columns rows now show readable field names, queued and running extractions have their own colour, and selecting a cell marks it and moves focus to the source quote panel, which names the field.
- **Fixed:** AI extraction now switches to the configured fallback model when the primary model's answer is rejected (for example evidence that is not in the PDF), not only when the primary is unreachable, says in the audit record which pass of a double extraction used it, and records an audit entry when an extraction fails on both models.
- **Fixed:** Research Assistant chat no longer sends the new question twice or feeds earlier failed attempts back to the model, fences earlier turns as untrusted text, keeps your question when the assistant fails unexpectedly, and records every failed model call in the audit log.
- **Fixed:** The AI "How to proceed" explanation is now also on the Overview, shows which model produced it, and is given gate status, stale artifacts and failed tasks; every model call (including a rejected answer) is recorded in the audit log, with the model that actually answered.
- **Fixed:** Asking again for automatic AI extraction (or the PDF fetch that precedes it) after the earlier attempt failed now queues a new attempt instead of returning the old failed task; the failed attempt stays on record.
- **Fixed:** The Evidence table no longer carries a schema chosen in one project over to another project, and automatic AI extraction no longer queues a paper that already has an extraction under an older version of the selected schema.
- **Fixed:** The Evidence table now keeps checking a queued or running extraction for up to 20 minutes (and resumes after reopening the step), labels failed extractions as retryable with a "Retry AI extraction" button, and no longer shows a failed PDF fetch as an extraction failure once a PDF has been uploaded.
- **Fixed:** Enabled AI projects can now request evidence-linked gap and research-question drafts from Gaps & questions, review the proposals and copy one into the existing human-owned form; hypotheses remain human-authored.
- **Fixed:** G3 now recognizes the required typed rationale for an “Any other” (`E_OTHER`) full-text exclusion, including exclusions made from the Evidence table.
- **Added:** The Evidence table now lets a researcher exclude a paper that cannot be extracted reliably, with a required reason recorded as an audited full-text screening decision.
- **Fixed:** The Screen step now restores its Undo action after a page refresh or return to the step, using only the signed-in reviewer's current saved decisions.
- **Changed:** Local Docker development routes web and worker containers to the host Ollama OpenAI-compatible endpoint at `http://host.docker.internal:11434/v1` with model `qwen2.5:latest`.
- **Changed:** AI extraction bounds PDF prompt text to 12,000 characters, sends evidence-bearing sections before page-order fallback, and caps structured output at 2,000 tokens to avoid CPU-model timeouts.

- **Fixed:** X.165: Recommended-condition override reasons accept and validate Unicode code points consistently with the API.
- **Fixed:** X.177: qualitative projects no longer require the experimental G8 analysis-plan check to enter analysis.
- **Security:** X.202: AI extraction is discarded if full-text inclusion is revoked while the model is processing the source.
- **Changed:** X.233.4: the Evidence table column headings show readable field names ("Research Question") instead of the raw schema keys.
- **Fixed:** X.274: the Research Assistant no longer fails with a server error when you send a message or refine an idea (missing imports); it only reads your own notes, and note text and source titles are cleaned and fenced as untrusted before they reach the model.
- **Added:** X.233.9/.10: Research Assistant now supports persistent project-scoped conversations, selected unlocked notes, and explicit idea/refinement and destination-project note capture.
- **Security:** Research Assistant message and refinement routes honor each project's AI-off setting; refined proposals persist as messages with model/prompt provenance.
- **Changed:** X.225: an uninvolved project reviewer may read the documented discussion and adjudicate a screening conflict; participants remain ineligible, and the ruling is appended and audited.
- **Fixed:** X.224: screening AI-suggestion audit events are withheld from a reviewer until they have made a current decision on that source.
- **Fixed:** X.265: a reviewer who is not the project owner no longer sees other reviewers' screening-decision artifacts in the artifact list or the re-run path (dual-screen blinding).
- **Fixed:** X.260: a Crossref retraction notice is no longer flagged `retracted` itself; only the paper that lists the notice under `updated-by` is.
- **Security:** X.262: dependencies upgraded to FastAPI 0.136.3, Starlette 1.3.1 (fixes CVE-2025-62727, a Range-header denial of service on `/assets`) and Authlib 1.9.1 (the first release OSV lists no advisories for; it pulls in `joserfc`).
- **Security:** X.262: Updated `anyio` from 4.9.0 to 4.16.0.
- **Fixed:** X.258: the Evidence table step no longer shows an error on every load; it now shows the "Conflicts & agreements" panel (conflicting, inconsistent and agreeing verified findings with quotes, source-text links and "Make this a gap").
- **Fixed:** X.259: the manual extraction form lists every problem the server reports (for example a quote not found in the PDF) instead of "Something went wrong (HTTP 422…)".
- **Fixed:** X.262: the "never send to AI" lock is now enforced on front-matter proposals (409 `ai_locked`, and again in the worker), AI extraction (route, worker, and `extractions/ai/auto` reports `ai_locked`), thematic clustering, semantic novelty and gap/research-question suggestions. A locked item is never embedded or put in a prompt.
- **Security:** X.262: DOCX uploads are refused (422 `unreadable`) when they hold more than 1000 parts or declare more than 100 MiB uncompressed, and PDF/DOCX text extraction no longer blocks the event loop.
- **Changed:** X.262, breaking for operators: the server-wide Zotero library and Google Forms token are per-project opt-in. List project UUIDs in `ZOTERO_ALLOWED_PROJECT_IDS` and `GOOGLE_FORMS_ALLOWED_PROJECT_IDS` (JSON lists, default empty = no project may use them); other projects get 403.
- **Added:** X.262: `ALLOWED_SIGN_IN_DOMAINS` (JSON list, default empty = any verified Google account). A refused account, including an existing user from a removed domain, gets 403.
- **Changed:** X.262: a browser session now lasts at most `SESSION_MAX_AGE_SECONDS` (14 days) from sign-in; activity no longer extends it. **Everyone is signed out once when this is deployed**, because older cookies carry no sign-in time.
- **Fixed:** X.262: a failed Google sign-in callback answers 401 instead of 500; Google sign-in uses PKCE; successful sign-ins and "sign out everywhere" are audited; rate-limit refusals are logged without the caller's address.
- **Security:** X.262: state-changing requests (POST, PUT, PATCH, DELETE) whose `Origin` or `Referer` is another site are refused with 403 `Cross-origin request refused.`; `PUBLIC_ORIGIN` and `CORS_ORIGINS` are trusted.
- **Changed:** X.262: `CORS_ORIGINS=["*"]` is refused at startup in every environment, and non-HTTPS CORS origins in production; `/openapi.json` is no longer served in production.
- **Security:** X.262: a web-clip note link or a Zotero item URL must be http(s) (`javascript:` and similar are refused), and the front end no longer sets a `javascript:`, `data:` or `vbscript:` href. Connector API keys no longer reach the logs (httpx request logging is held at WARNING).
- **Security:** X.262: the vendored ARC crawler blocks every non-global address (including 100.64.0.0/10 and IPv4-mapped IPv6), and no longer logs the research topic on failure. `docker-compose.yml` publishes the web port on 127.0.0.1 only; CI runs with read-only token permissions.
- **Security:** X.268: CI pins GitHub Actions and container images, audits all requirements, and emits identifier-free `app.security` events for authentication failures and rate-limit refusals; dependencies include patched `dnspython==2.9.2`, `pytest==9.0.3` and `pip==26.3`; the worker Compose service has a process/database healthcheck.
- **Added:** research document upload (M8.1): PDF and DOCX files stored per project with checksum, withdraw and audit events, behind `RESEARCH_FIGURES_ENABLED` (default off).
- **Fixed:** M8.1: `uploaded_document.created` audit events contain only the upload ID, SHA-256, and size.
- **Added:** text extraction for uploaded research documents (M8.2): uploads are checked by extracting their text (422 with a `code`: `no_extractable_text`, `encrypted`, `too_long`, `unreadable`); DOCX headings become sections; `GET …/uploaded-documents/{upload_id}/content` returns the text, sections and checksum. Behind `RESEARCH_FIGURES_ENABLED` (default off).
- **Added:** figure store foundation (M8.3): versioned figures (append-only `figure_versions`), human edits, accepted AI suggestions as new versions, and an SVG preview rendered with Graphviz (`GRAPHVIZ_DOT_PATH`; 503 when the binary is missing). Behind `RESEARCH_FIGURES_ENABLED` (default off).
- **Added:** conceptual framework generation from an uploaded paper (M8.4): `POST /api/projects/{project_id}/figures` queues a draft that becomes a pending suggestion for a person to accept. Every quote in the draft must appear in the paper, or nothing is stored and the failure is audited. 409 when AI is off. Behind `RESEARCH_FIGURES_ENABLED` (default off).
- **Added:** methodology flowchart generation (M8.5): the same route accepts `kind: "methodology_flowchart"`; a flowchart with more than one start, no end, or a step it cannot reach is refused and nothing is stored. Behind `RESEARCH_FIGURES_ENABLED` (default off).
- **Added:** figure accuracy check (M8.6): `POST …/figures/{figure_id}/versions/{number}/check` queues an AI labelling of each element as supported, unsupported or contradicted, or an abstention with a reason; `GET` on the same path returns the deterministic findings (quotes not found in the paper, dangling edges, unreadable labels) and the latest AI check. The check changes nothing in the figure. Behind `RESEARCH_FIGURES_ENABLED` (default off).
- **Added:** figure correction (M8.7): `POST …/figures/{figure_id}/versions/{number}/correct` queues an AI correction of a version that fails its checks. The corrected figure is stored as a pending suggestion only if it passes the deterministic checks with no error; otherwise nothing is stored and the failure is audited. `GET …/figures/{figure_id}/suggestions/{figure_suggestion_id}` returns the proposal and its diff from the version it corrects. Accepting it writes an AI-accepted version. Person edits now audit how many nodes and edges each change touched. Behind `RESEARCH_FIGURES_ENABLED` (default off).
- **Added:** figure SVG export (M8.8): `GET …/figures/{figure_id}/versions/{number}/export.svg` downloads a version as an attachment with a `<metadata>` element (figure id, version, origin, model id, prompt version, source document sha256, export time). A version with deterministic errors is refused with 409 `figure_has_errors` and its findings; nothing is exported or audited in that case. Behind `RESEARCH_FIGURES_ENABLED` (default off).

## [0.2.0] - backfill, 2026-09-10 to 2026-11-21

### Foundations and M0 (2026-09-10 to 2026-10-09)

- **Added:** access control, audit log, citation verification, ARC retrieval integration and screening with AI pre-screen (`76e15b3`, 2026-10-06).
- **Added:** snowballing and research source connectors (`f6b428d`, `f835c8b`, 2026-10-08).
- **Added:** M0 closed with S3 object storage backend, discipline profiles, token budget override, and access-control and audit-log sign-off (`c2280c6`, 2026-10-09).
- **Changed:** app moved from `research/` to the repository root; reference docs moved to `docs/` (`76e15b3`, 2026-10-06).
- **Fixed:** CI workflow working directory and run defaults (`9d27e23`, `257199d`, 2026-10-06).

### Literature core, M1 (2026-10-10)

- **Added:** saved-query alerts: subscribe, list, run, delete, and a sweep that records new-versus-union results (`d1a5cb7`, merged `b858515`).
- **Added:** Zotero two-way sync, off by default. Pull imports Zotero items as sources; push sends verified sources only (`d1a5cb7`).
- **Changed:** BibTeX export writes each field on a single line (`d1a5cb7`).

### Screening, AI controls and workspace (2026-10-13 to 2026-10-16)

- **Added:** M2 screening and AI controls, reconciled with M3 extraction and claims (`d4fba78`, `1bba91c`, 2026-10-13).
- **Added:** workspace AI, ledger, provenance reports, similarity, manuscript export, and account erasure (`6d664fc`, 2026-10-14).
- **Added:** citation counts, research briefs, and design tools (`856ed52`, `6358f5e`, 2026-10-15).
- **Changed:** shared step navigation and a Results flow in the web UI (`ed1d857`, 2026-10-16).
- **Fixed:** Postgres task-queue tests run serially to avoid a `CREATE TYPE` race (`194ad9a`, 2026-10-14).

### Analysis, qualitative coding and drafting (2026-10-17 to 2026-10-19)

- **Added:** analysis plans and runner, datasets and dataset versions, preregistration, validity plans, ethics pack, exclusion rules, measure library, and robustness checks (`2a20207`, 2026-10-18).
- **Added:** qualitative coding with codebook and transcripts; idea briefs, idea clustering and scoping, landscape scan and semantic novelty (`2a20207`).
- **Added:** CSL citation styles, number citation, and manuscript checks (`2a20207`).
- **Added:** survey support, including Google Forms (`2a20207`).
- **Added:** AI disclosure and credit statements (`2a20207`).
- **Added:** section drafting with an approval gate, interpretation findings, own-paper lookup, notebook export, and retention purge (`8797399`, 2026-10-19).

### Privacy, reporting, observability and journals (2026-10-22)

- **Added:** privacy profiles (default, GDPR, DPDP), processor register, personal-data export, and project archive and lifecycle (`70b52e0`).
- **Added:** accuracy report, bias warnings, deviation log, full-text coverage, overclaim and number-consistency checks (`70b52e0`).
- **Added:** journal tables, reporting checklists, genre templates, manuscript format, and AI-disclosure formats (`70b52e0`).
- **Added:** observability dashboard, LLM pricing and usage reservations, pagination, and structured logging (`4169c47`).
- **Changed:** rate limiting and content-length limits in middleware; LLM retry and task runner hardened (`4169c47`).
- **Added:** M6 and M7 front matter, review workflows, journal screening, and submissions (`7289ad8`).

### Fixes and identifiers (2026-10-23 to 2026-10-24)

- **Changed:** qualitative codes already in the codebook (active, renamed or merged) no longer need a definition; a supplied definition for a known code is ignored with a note in the response (`e990527`).
- **Fixed:** Google Forms response fetch is capped at 100 pages (`e990527`).
- **Changed:** processor register lists full-text hosts only for enabled connectors (`e990527`).
- **Added:** validated ORCID and ROR identifiers for people and institutions (`949e5fe`).
- **Fixed:** number-consistency check uses half-up rounding (`949e5fe`).
- **Added:** manuscript word and figure checks, construct spelling-variant check, and an account privacy screen in the web UI (`949e5fe`).

### Context and open-access fetch (2026-11-04 to 2026-11-07)

- **Added:** context amend and retire, and a warning when migrations are behind (`744c962`, 2026-11-04).
- **Added:** queued local open-access full-text fetch and evidence extraction workflow (`082c6f2`, 2026-11-05).
- **Changed:** backend updates (`66d81f2`, 2026-11-07).

### Objectives, methodology and research types (2026-11-09 to 2026-11-13)

- **Added:** research objectives, landscape scan runs, methodology advisor, question matching, and research-question critique (`425d3d9`, 2026-11-11).
- **Added:** survey, experimental and mixed-methods research types; evidence synthesis prompt v5 (`425d3d9`).
- **Added:** gap-mining and strategy steps in the web UI (`425d3d9`).
- **Changed:** journey guidance, source verification and overview step wording (`0545e5a`, 2026-11-11).

### Gap suggestions, research plan and screening discussion (2026-11-16)

- **Added:** gap suggestions and research plan (`f1deaaf`, `575efec`).
- **Added:** screening discussion notes and updated screen step in the web UI (`f1deaaf`).

### Responsibilities, literature summary and venue checks (2026-11-19)

- **Changed:** research objectives retire copied context objectives; live objectives feed agent context and exports (`59e2dce`).
- **Added:** reviewer discussion and independent third-reviewer adjudication for screening, with append-only discussion notes and a new review UI (`59e2dce`).
- **Added:** peer-reviewed-only filter; journal candidate ISSNs and venue check (`59e2dce`).
- **Added:** project responsibilities and team UI (`59e2dce`).
- **Added:** literature summary, available as JSON or Markdown (`59e2dce`).
- **Added:** `scripts/start_test_postgres.ps1` for a throwaway test cluster (`59e2dce`).

### Adjudication and design system (2026-11-21)

- **Changed:** screening adjudication keeps both original decisions (`6b942d7`).
- **Added:** full-text open-access fetch queued on a settled full-text include, including an arbiter ruling (`6b942d7`).
- **Added:** design-system theme tokens with scholarly, dense and modern themes, provenance tints, and docs and guard tests (`6b942d7`).
- **Removed:** stale cookies file and old milestone reports (`6b942d7`).

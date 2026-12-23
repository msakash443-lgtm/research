# Security and ethics audit (ARCH-001)

Date: 2026-12-07 · Desk review of code and configuration; not a penetration test; nothing deployed or exercised. Overlaps `docs/security-privacy-review.md` (X.4, 2026-10-07 with later status lines); that document is referenced, not restated. **No compliance (GDPR, DPDP, IRB, ISO) is claimed.** Secret values were never printed or decoded.

## 1. Summary

| Area | State | Biggest gap |
|---|---|---|
| Authentication/session | Strong in production (validator, HttpOnly/SameSite/Secure, session epoch, absolute lifetime) | Dev login bypass hinges on one env flag (SEC-05); open registration by default (SEC-09) |
| Authorization | 310/341 handlers `project_access`; role-matrix test iterates all routes; no cross-project IDOR found in a scan of every `db.get`/`select(...id==...)` | Single-level model; stale note access after removal (SEC-06, SEC-08) |
| Web hardening | Strict CSP, Origin check, no `innerHTML`, no API caching in SW | GET routes with side effects (SEC-18) |
| Input/egress safety | SSRF-safe fetcher, object-store key validation, DOCX bomb guard, sandboxed analysis | No AV scan (SEC-15) |
| Participant ethics | **No participant, consent, withdrawal** | SEC-01 / AI-1 Critical |
| Encryption at rest | None in app; delegated to host | SEC-02 |
| Secrets | `SecretStr`, `*_FILE`; credential artefacts in git history | SEC-04 |
| Audit | Append-only, not tamper-evident | SEC-11 / AI-3 |
| Observability | Per-project aggregates only | SEC-12 |

No Critical security vulnerability (unauthenticated data path, cross-project IDOR) was found. The single Critical in this audit is the missing participant/consent model, an ethics-governance gap against the target.

## 2. Verified strengths (RETAIN)

- **SEC-R1** `dependencies.project_access`: 404 for non-members, 403 wrong role, writes refused on archived projects; `tests/test_role_matrix.py` (1,238 LOC) fails on uncovered routes.
- **SEC-R2** `safe_fetch.py`: single DNS resolution with pinned address, `is_global`, port and redirect checks per hop, size/time caps, `trust_env` off.
- **SEC-R3** `object_storage.py`: strict key validation, atomic write-once writes.
- **SEC-R4** DOCX entry-count/size guard (relies on python-docx entity resolution default, [INFERENCE]).
- **SEC-R5** `OriginCheckMiddleware`, CSP `script-src 'self'; style-src 'self'`, HSTS in production, OpenAPI off in production.
- **SEC-R6** Production config validator (session secret, TLS, HTTPS origins, PostgreSQL only).
- **SEC-R7** Frontend: no `innerHTML`/`outerHTML`/`insertAdjacentHTML` in app code; `safeHref` denylist.
- **SEC-R8** Analysis sandbox flags: digest-pinned image, `--network none`, `--read-only`, `--cap-drop ALL`, `no-new-privileges`, resource limits, timeout.
- **SEC-R9** Figure SVG label escaping + `check_svg`.
- **SEC-R10** CSV formula guards (duplicated four times; consolidate, Low).
- **SEC-R11** CI: pip-audit, SHA-pinned actions, digest-pinned images, migration round trip.

## 3. Findings

### Critical / High

**SEC-01 (High; ethics-Critical, see AI-1) No participant-data lifecycle or consent model. ADD.** Evidence: no consent/participant entity in `models.py`; `QualExcerpt.text`, `DatasetVersion.content` plain `Text`; only 7 DELETE routes, none for datasets, transcripts, excerpts, sources or notes; `UploadedDocument` withdraw sets `withdrawn_at` and keeps bytes; `project_lifecycle.delete_project` refuses any project with an append-only row and `create_project` always writes `project.created` (doc-stated: every API-created project undeletable); `erasure.erase_account` pseudonymises user and scrubs only unfiled notes; `retention.py` covers run snapshots only. Gap: consent withdrawal and erasure of participant data cannot be honoured in the data model. Action: participant/consent registry, purge path with tombstones, per-data-class delete/anonymise and retention.

**SEC-02 (High) No encryption at rest. ADD.** Zero crypto references in `app/`; local object store plain files; S3 SSE not set by code; `DEPLOYMENT.md` delegates and says the app cannot check. Action: field/envelope encryption for participant classes, or startup assertion / recorded deployment attestation.

**SEC-03 (High, INVESTIGATE) AI egress enforced per call site, not by data class.** Only `routers/qual_coding.py:103` uses `for_participant_data`; `OpenAICompatibleLLM(settings)` is a public constructor; `embeddings.py` builds its own client. A project holding participant data can reach the third-party model via other features if that data enters their prompts [INFERENCE]. Action: tag project/dataset as participant data; egress wrapper; test enumerating LLM constructors.

### Medium

**SEC-04 Credential artefacts in git history. REFACTOR/process.** `extraction.cookies` added `a420b9d` (2026-12-01), deleted `a434f93` (2026-12-04), reachable from `origin/main`, `origin/AKASH`, `origin/revathi`; contains a 127.0.0.1 `session` cookie expiring 2026-12-13 (not decoded). `local_e2e.cookies` added `507631d`, deleted, expired. Currently `.env` and `extraction.cookies` exist on disk, are untracked and gitignored (confirmed by `git ls-files` in this audit); `.env` never committed. Local `.env` `SESSION_SECRET` is 8 characters (production validator would refuse it). Action: gitleaks in CI; rotate local secret; decide on history purge (remote visibility unknown); write cookie jars to temp dir in scripts.

**SEC-05 Dev-login bypass.** `config.py:69`, `routers/auth.py:173-186`, `dependencies.py:35-56`: `ENVIRONMENT=development` gives passwordless login as any email plus `X-User-Id` header login; `.env.example` ships `ENVIRONMENT=development`. Action: separate `ALLOW_DEV_LOGIN`, refuse non-loopback origin in development. REFACTOR.

**SEC-06 Stale authorization on filed notes.** `routers/notes.py:72-78` `_load_own_note_for_change` checks ownership/archive state only; removed or demoted members still edit/archive/lock; `edit_note`, `archive_note`, `lock_note` call `audit.record` without `project_id`. Action: recheck role or detach on removal; include `project_id`. REFACTOR.

**SEC-07 Rate limiting weak.** `middleware.RateLimitMiddleware`: per process; anonymous key is `scope["client"]` = proxy address behind `--proxy-headers` without `FORWARDED_ALLOW_IPS` [INFERENCE: shared bucket of 20/min on `/api/auth/*`]; only auth and four upload suffixes covered; LLM routes unthrottled and `project_token_budget` default 0 = unlimited; any member including reviewer can trigger paid calls (`assistant.send_message`). Action: shared limiter, per-user limits on LLM/enqueue routes. REFACTOR.

**SEC-08 Single-level authorization.** 14 non-GET routes allow `READ_ROLES` (5 with inline checks); `create_report` persists a row, assistant and `stage_coach` spend budget as any member; role logic split; `Project.owner_id` and owner member row two sources of truth; no role change, self-leave, admin or org layer; `invite_member` has no invitee consent and 404 vs 409 reveals account existence. Action: central policy table, single owner representation, invite acceptance, generic response. REFACTOR/ADD.

**SEC-09 Open registration default.** `allowed_sign_in_domains=[]` (`config.py:75`) lets any verified Google account sign up; production validator does not force a choice. REFACTOR.

**SEC-10 Database integrity is app-enforced.** 156/157 FKs lack `ondelete`; 8 composite same-project FKs vs 46 cross-entity single-column FKs between project-scoped tables; no RLS; migrations and runtime share `DATABASE_URL` (`migrations/env.py:21`) so the app role needs DDL and can drop audit triggers, contradicting the least-privilege statement in `DEPLOYMENT.md`; `users.email` uniqueness case-sensitive (app lowercases); 15 FK columns lack a leading index (e.g. `assistant_messages.actor_id`, `dataset_versions.parent_id`, `section_approvals.version_id`). Action: composite FKs/trigger guards, separate migration role, optional RLS, `lower(email)` unique. REFACTOR/INVESTIGATE.

**SEC-11 Audit/accountability.** No hash chain, request/session id or IP; some payloads hold free text (gate `note`, `project.created` title, `project.profile_changed`) contradicting the "ids, counts, statuses only" doc claim; `Task.requested_by` in untyped JSON; no authorization re-check when a worker executes a task [INFERENCE]. Action: hash chain, correlation id, typed `requested_by`, pre-execution authorization. REFACTOR.

**SEC-12 No platform observability.** Per-project aggregates only; no request ids, metrics, error tracking; plain-text logs; sync routes (e.g. `assistant.send_message`) hold a DB session across a blocking LLM call with default pool 5+10 [INFERENCE: pool exhaustion risk]. ADD.

**SEC-13 Integration credentials server-wide** (Zotero, Google Forms env secrets with `*_ALLOWED_PROJECT_IDS`); no per-user store. ADD.

**SEC-14 Analysis sandbox deployment gap.** Image has no Docker CLI and compose mounts no socket, so sandbox returns 503 in shipped topology; enabling needs a socket (privilege escalation) or gVisor/Firecracker; `docker_argv` has no `--user`. INVESTIGATE.

### Low

- **SEC-15** Uploads: content-type + magic bytes + extraction; no AV; in-process pypdf/python-docx; body buffered up to 50 MB; filename stored unsanitised (safe via `textContent`).
- **SEC-16** IndexedDB drafts and offline outbox unencrypted; not cleared on sign-out or erasure.
- **SEC-17** `allowed_hosts` defaults include `localhost`/`testserver` in production; validator does not require the real host.
- **SEC-18** ~13 GET handlers write (`list_gates`, `get_stage`, `/replication`, `export-my-data`, exports); SameSite=Lax allows cross-site GET navigation.
- **SEC-19** Supply chain: direct pins only, no hashes/lockfile, no Dependabot, image scan, SBOM or SAST; unpinned apt graphviz; no Dockerfile HEALTHCHECK.
- **SEC-20** Unauthenticated `/health` (version) and `/ready` (migration detail).

## 4. Ethical governance checklist (target vs evidence)

| Requirement | Evidence of control | Status |
|---|---|---|
| Researcher accountability for gates | `decide_gate` role + preconditions, owner-only G7/G8/G11, conditional update | Present (verified in code) |
| Human approval before AI content becomes record | `suggestion_store` pending state; claims `verified=False`; ledger refuses AI span without accepted suggestion | Present for most paths; screening auto-exclude sampled |
| Participant consent and withdrawal | none | **Absent** |
| Sensitive data classification | none | **Absent** |
| AI egress control for sensitive data | local route for qual suggestions only | **Partial** |
| Audit trail | append-only | Present; not tamper-evident |
| Research integrity | citation blocking; advisory overclaim/bias/similarity | Present/partial |
| Reproducibility | prompt pinning, replication export | Partial |
| Ethics approval workflow (IRB tracking, amendments, approval number) | templates only (`ethics_pack.py`) | **Absent** |
| Data management plan lifecycle | template only | **Absent** |

## 5. Documentation claims vs code

- Verified: production validator items, HSTS/CSP, `*_FILE` secrets, session epoch, `app.security` log events, append-only triggers, export/erasure, ARC token/SSRF module, compose loopback bindings.
- Stale or false: "none of the 24 logging calls" (35 measured); "53 direct children of projects" (64 FK columns); cookie "holds only the user id" (also `session_epoch`, `issued_at`); "No request rate limiting" row stale (X.143 added limiter); `.env.example` "Only 'local' is implemented" (S3Store exists); `DEPLOYMENT.md` least-privilege app user (SEC-10); `DEPLOYMENT.md` "do not add code execution" vs the Docker analysis sandbox; `audit.py` "ids, counts, statuses only" (SEC-11); `CLAUDE.md` "never import ARC pipeline code" vs vendored `backend/arc_retrieval/` (not imported by `app/`, test-asserted).
- Host-dependent, unverifiable from code: encryption at rest, proxy TLS, `FORWARDED_ALLOW_IPS`, DB role privileges, S3 SSE, backups/restore.

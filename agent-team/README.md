# agent-team

A planner, builder, reviewer and router for Claude Code, triggered by slash commands. Rules come from `CLAUDE.md`. Scope: see the `plan.md` task and `docs/decisions.md` entry for this directory.

## Commands (type in a Claude Code session in this repo)

| Command | What happens |
|---|---|
| `/team-plan [focus]` | planner proposes eligible tasks; claims nothing |
| `/team-build <TASK-ID>` | builder, then reviewer, up to 2 rounds; stops for you |
| `/team-review <TASK-ID>` | reviewer only, over uncommitted changes |
| `/team <request>` | router picks planner, builder, reviewer, or stops for a human |

The command prompts are in `commands/`; Claude Code reads the copies in `.claude/commands/`. Agent prompts are in `agents/`, with copies in `.claude/agents/`. Edit the `agent-team/` source and copy over.

## What stays with you

Claim the task in `plan.md` (`[~]`, `owner:`, UTC `since:`) before `/team-build`; the coordinator stops if it is unclaimed. Agents never claim, stage, commit, push, edit `plan.md`, approve gates or deployment, or mark `[x]`. You review the diff and commit. The reviewer is read-only; its `VERDICT:` is advice.

## Guard

`.claude/settings.json` holds deny rules and registers `hooks/pre-tool-use.sh`, which applies `guard/lib.sh` before each Bash, Read, Edit, Write call, including subagents'. It blocks: git write operations, secret files (`.env`, cookies, `.pem`, `.key`), edits to tracked migrations, `alembic` commands that connect to a database, `pytest` unless `TEST_DATABASE_URL` is on loopback, `researchclaw` imports, and edits to `agent-team/` and `.claude/` agent, command and settings files. Unparseable input is blocked.

Prerequisite on Windows: Git Bash or WSL as the `bash` on `PATH` (the Windows Store `bash.exe` stub does not work). Export a disposable loopback `TEST_DATABASE_URL` (`docs/TESTING.md`) before starting Claude Code, or pytest is blocked.

`guard/check.sh` exposes the same rules as a command for any other tool: `check.sh command "<cmd>"`, `check.sh file read|write <path>`, `check.sh content <path> < text`; exit 0 allows, 2 blocks.

## Limits

The guard matches command text; it is a guard rail, not a sandbox. The claim check and the review loop are prompt instructions the coordinator follows, not enforced code. There is no commit-time or CI backstop; human review of the diff is the final check.

#!/usr/bin/env bash
# Tool-neutral guard rules derived from CLAUDE.md. Source this file; functions call `exit 2` to block.
# Requires bash (Git Bash or WSL on win32). Matches text, so it is a guard rail, not a sandbox.

_q="'"

guard_deny() { echo "BLOCKED by agent-team guard: $1" >&2; exit 2; }

# guard_file <read|write> <path>
guard_file() {
  local mode=$1 p=$2 base rel root
  [ -n "$p" ] || guard_deny "empty file path"
  p=${p//\\\\//}
  p=${p//\\//}
  base=${p##*/}

  case "$base" in
    .env.example) ;;
    .env|.env.*|*.cookies|*.pem|*.key) guard_deny "secret file '$base' is off limits" ;;
  esac

  [ "$mode" = read ] && return 0

  case "$p" in
    */agent-team/*|agent-team/*|*/.claude/settings*.json|.claude/settings*.json|*/.claude/agents/*|.claude/agents/*|*/.claude/commands/*|.claude/commands/*)
      guard_deny "agent-team and .claude agent/settings files are human-edited only" ;;
  esac

  case "$p" in
    */backend/migrations/versions/*|backend/migrations/versions/*)
      rel=backend/migrations/versions/${p##*backend/migrations/versions/}
      root=${CLAUDE_PROJECT_DIR:-${GUARD_ROOT:-.}}
      if git -C "$root" ls-files --error-unmatch -- "$rel" >/dev/null 2>&1; then
        guard_deny "'$rel' is a tracked (applied) migration; add a new migration instead"
      fi ;;
  esac
}

# guard_content <path> <text>   (text being written to path)
guard_content() {
  case "$1" in
    *.py)
      if printf '%s' "$2" | grep -Eq '(import|from)[[:space:]]+researchclaw'; then
        guard_deny "do not import ARC pipeline code (researchclaw); use its HTTP service boundary"
      fi ;;
  esac
}

# guard_command <shell command text>
guard_command() {
  local cmd=$1 pat_env
  [ -n "$cmd" ] || guard_deny "empty command"

  if printf '%s' "$cmd" | grep -Eq '(^|[;&|(`])[[:space:]]*git[[:space:]]([^;&|]*[[:space:]])?(commit|push|branch|merge|rebase|stash|reset|tag|add|checkout|restore|switch|clean|cherry-pick|revert|am|apply|rm|mv)([[:space:]]|$)'; then
    guard_deny "git write operations need explicit user authorization; leave work uncommitted"
  fi

  pat_env="(^|[[:space:]/\"$_q=])\\.env([[:space:]\\\\\"$_q;&|)]|\$)|\\.env\\.(local|prod|production|staging)|extraction\\.cookies"
  if printf '%s' "$cmd" | grep -Eq "$pat_env"; then
    guard_deny "command touches a secret file (.env, cookies)"
  fi

  if printf '%s' "$cmd" | grep -Eq 'alembic[^;&|]*[[:space:]](upgrade|downgrade|stamp|current|check)([[:space:]]|$)|--autogenerate'; then
    guard_deny "alembic commands that connect to a database are blocked; use the pytest migration harness"
  fi

  if printf '%s' "$cmd" | grep -Eq '(^|[^[:alnum:]_])pytest([^[:alnum:]_]|$)'; then
    case "${TEST_DATABASE_URL:-}" in
      *@127.0.0.1[:/]*|*@localhost[:/]*|*@\[::1\]*) ;;
      *) guard_deny "pytest needs TEST_DATABASE_URL on loopback (disposable server, docs/TESTING.md), exported before launching the agent" ;;
    esac
    if printf '%s' "$cmd" | grep -Eq '(^|[^[:alnum:]_])DATABASE_URL='; then
      guard_deny "do not set DATABASE_URL for tests"
    fi
  fi
}

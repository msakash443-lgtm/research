#!/usr/bin/env bash
# Agent-agnostic CLI for the guard rules. Exit 0 = allowed, 2 = blocked (reason on stderr).
# Call it from any agent's pre-execution hook, wrapper, or shell shim.
#
#   check.sh file read|write <path>
#   check.sh content <path>        (new file text on stdin)
#   check.sh command <command text>
set -u
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib.sh
. "$here/lib.sh"
GUARD_ROOT=${GUARD_ROOT:-$(cd "$here/../.." && pwd)}

case "${1:-}" in
  file)    [ $# -eq 3 ] || guard_deny "usage: check.sh file read|write <path>"
           case "$2" in read|write) ;; *) guard_deny "mode must be read or write" ;; esac
           guard_file "$2" "$3" ;;
  content) [ $# -eq 2 ] || guard_deny "usage: check.sh content <path> < text"
           guard_content "$2" "$(cat)" ;;
  command) [ $# -ge 2 ] || guard_deny "usage: check.sh command <command text>"
           shift; guard_command "$*" ;;
  *)       guard_deny "usage: check.sh file|content|command ..." ;;
esac
exit 0

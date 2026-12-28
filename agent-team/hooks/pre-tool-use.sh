#!/usr/bin/env bash
# Claude Code PreToolUse adapter: parses the hook JSON and applies the neutral rules in ../guard/lib.sh.
# Exit 2 blocks the call. Fails closed on unparseable input.
set -u
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=../guard/lib.sh
. "$here/../guard/lib.sh"
GUARD_ROOT=${GUARD_ROOT:-$(cd "$here/../.." && pwd)}
in=$(cat)

field() {
  printf '%s' "$in" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\(\([^\"\\\\]\|\\\\.\)*\)\".*/\1/p" | head -n1
}

tool=$(field tool_name)
[ -n "$tool" ] || guard_deny "cannot parse tool_name"

case "$tool" in
  Read|Edit|Write|MultiEdit|NotebookEdit)
    p=$(field file_path)
    [ -n "$p" ] || p=$(field notebook_path)
    [ -n "$p" ] || guard_deny "cannot parse file path for $tool"
    if [ "$tool" = Read ]; then
      guard_file read "$p"
    else
      guard_file write "$p"
      guard_content "${p//\\\\//}" "$in"
    fi ;;
  Bash)
    cmd=$(field command)
    [ -n "$cmd" ] || guard_deny "cannot parse command"
    # JSON carries newlines as \n; they separate commands, so restore them before matching.
    cmd=${cmd//\\n/$'\n'}
    cmd=${cmd//\\r/$'\n'}
    guard_command "$cmd" ;;
esac
exit 0

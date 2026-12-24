"""Exit 1 when a commit loses Work Log rows that its base commit has (X.329).

Usage: python scripts/check_work_log.py BASE [HEAD]

The Work Log is append-only: a row may move verbatim from plan.md to docs/plan-archive/ (scripts/plan_archive.py),
but it may not be edited or removed. Correct a row by adding a new one. Reads commits, not the working tree.
"""
import argparse
import subprocess
import sys
from collections import Counter

PLAN = "plan.md"
ARCHIVE = "docs/plan-archive"
WORK_LOG_HEADING = "## 5. Work log"
ROW_PREFIX = "| 20"


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE, encoding="utf-8").stdout


def _rows(text: str) -> Counter[str]:
    return Counter(line.rstrip() for line in text.split("\n") if line.startswith(ROW_PREFIX))


def work_log_rows(commit: str) -> tuple[Counter[str], Counter[str]]:
    """Count the live and the archived Work Log rows of a commit."""
    _, heading, live = _git("show", f"{commit}:{PLAN}").partition(f"\n{WORK_LOG_HEADING}")
    if not heading:
        raise ValueError(f"{PLAN} at {commit} has no '{WORK_LOG_HEADING}' heading")
    live = live.partition("\n## ")[0]  # a row moved to a later section has left the log
    archives = _git("ls-tree", "-r", "--name-only", "--full-tree", commit, f"{ARCHIVE}/").splitlines()
    archived = "\n".join(_git("show", f"{commit}:{path}") for path in archives if path.startswith(f"{ARCHIVE}/work-log-"))
    return _rows(live), _rows(archived)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("head", nargs="?", default="HEAD")
    args = parser.parse_args(argv)
    # Identical rows in one place are separate entries. A row that is both live and archived is one entry stored
    # twice (a bad merge can bring archived rows back), so removing either copy loses nothing.
    base_live, base_archived = work_log_rows(args.base)
    head_live, head_archived = work_log_rows(args.head)
    lost = list(((base_live | base_archived) - (head_live + head_archived)).elements())
    if not lost:
        return 0
    print(
        f"{len(lost)} Work Log row(s) in {args.base} are missing or edited in {args.head}:\n"
        + "\n".join(f"  {row[:160]}" for row in lost)
        + f"\nMerge current main and keep the Work Log rows from both sides of {PLAN}. Rows are append-only: correct one "
        "by adding a new row, and archive old ones with scripts/plan_archive.py.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())

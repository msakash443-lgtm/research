"""Pure traceability checks for docs/traceability.md and plan.md (X.250), enforced in CI (X.251).

The checker reports structural defects without modifying either file. Snapshot repair is the only
write operation and is deliberately opt-in and limited to the snapshot line.

A task counts as known when it has a line in plan.md or in the archive of finished tasks. Findings in
`WARN_ONLY` are printed as warnings and do not fail the check until X.253 has cleared them.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

TASK_RE = re.compile(r"^\s*-\s+\[([^]])\] \*\*([^*]+)\*\*\s*(.*)$")
REQ_RE = re.compile(r"\bREQ-[A-Za-z0-9_.-]+\b")
SNAPSHOT_RE = re.compile(r"^> Snapshot: .*", re.MULTILINE)
TEST_FILE_RE = re.compile(r"[A-Za-z0-9_./*-]+\.(?:m?js|py)\b")
TEST_DIRS = ("backend/tests", "backend/app/web/js/test")
WARN_ONLY = frozenset({"orphan_req_ids", "snapshot_drift"})


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def parse_tasks(text: str) -> dict[str, tuple[str, str]]:
    tasks = {}
    for line in text.splitlines():
        match = TASK_RE.match(line)
        if match:
            tasks[match.group(2).strip()] = (match.group(1), match.group(3))
    return tasks


def parse_rows(text: str) -> list[dict[str, str]]:
    rows = []
    for line in text.splitlines():
        if not line.startswith("|") or line.startswith("|---"):
            continue
        cells = _cells(line)
        if len(cells) < 6 or cells[0] in {"Spec", "---"}:
            continue
        rows.append(dict(zip(("spec", "requirement", "tasks", "surface", "tests", "status"), cells)))
    return rows


def dead_test_files(row: dict[str, str], root: Path) -> list[str]:
    """The test files a row names that do not exist. A name may be a path from the repository root, a bare file name
    in one of `TEST_DIRS`, or a `*` pattern, which must match at least one file."""
    missing = []
    for name in TEST_FILE_RE.findall(row["tests"]):
        folders = [root / folder for folder in TEST_DIRS]
        if "/" in name:
            found = (root / name).is_file()
        else:
            found = any(True for folder in folders for _ in folder.glob(name))
        if not found:
            missing.append(name)
    return missing


def check(plan_text: str, matrix_text: str, root: Path = Path("."), archive_text: str = "") -> dict:
    tasks = parse_tasks(archive_text) | parse_tasks(plan_text)
    rows = parse_rows(matrix_text)
    req_ids: list[str] = []
    duplicate_ids: list[str] = []
    missing_req: list[int] = []
    unknown_tasks: list[str] = []
    orphan_task_refs: list[str] = []
    dead_tests: list[str] = []
    done_without_test: list[int] = []
    for index, row in enumerate(rows, 1):
        ids = REQ_RE.findall(row["requirement"] + " " + row["spec"])
        if not ids:
            missing_req.append(index)
        for req in ids:
            if req in req_ids and req not in duplicate_ids:
                duplicate_ids.append(req)
            req_ids.append(req)
        refs = re.findall(r"\b(?:M\d+(?:\.\w+)*|X\.\d+(?:\.\d+)*)\b", row["tasks"])
        for task_id in refs:
            if task_id not in tasks:
                unknown_tasks.append(task_id)
        dead_tests.extend(dead_test_files(row, root))
        marks = set(re.findall(r"\[(.)\]", row["status"]))
        if marks == {"x"} and (not row["tests"].strip() or row["tests"].strip() in {"—", "-"}):
            done_without_test.append(index)
    snapshot = SNAPSHOT_RE.search(matrix_text)
    referenced = set(req_ids)
    for task_id, (_, rest) in tasks.items():
        reqs = REQ_RE.findall(rest)
        if reqs and not referenced.intersection(reqs):
            orphan_task_refs.extend(reqs)
    return {
        "rows": len(rows), "duplicate_req_ids": sorted(set(duplicate_ids)), "missing_req_rows": missing_req,
        "unknown_task_ids": sorted(set(unknown_tasks)), "orphan_req_ids": sorted(set(orphan_task_refs)),
        "dead_test_files": sorted(set(dead_tests)), "done_without_tests": done_without_test,
        "snapshot_drift": snapshot is None or snapshot.group(0) != snapshot_text(plan_text),
    }


def failures(result: dict) -> list[str]:
    """The kinds of finding in a `check` result that must fail CI."""
    return [key for key, found in result.items() if found and key != "rows" and key not in WARN_ONLY]


def derive_status(matrix_text: str, plan_text: str) -> str:
    tasks = parse_tasks(plan_text)
    out = []
    for line in matrix_text.splitlines():
        if not line.startswith("|") or line.startswith("|---"):
            out.append(line)
            continue
        cells = _cells(line)
        if len(cells) < 6 or cells[0] == "Spec":
            out.append(line)
            continue
        refs = re.findall(r"\b(?:M\d+(?:\.\w+)*|X\.\d+(?:\.\d+)*)\b", cells[2])
        marks = [tasks[ref][0] for ref in refs if ref in tasks]
        status = "[x]" if marks and all(mark == "x" for mark in marks) else "[?]" if any(mark == "?" for mark in marks) else "[~]" if any(mark == "~" for mark in marks) else "[!]" if any(mark == "!" for mark in marks) else "[ ]"
        cells[5] = status
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out) + ("\n" if matrix_text.endswith("\n") else "")


def snapshot_text(plan_text: str) -> str:
    match = re.search(r"^\| Last updated \| (.+?) \|$", plan_text, re.MULTILINE)
    baseline = re.search(r"^\| Test baseline \| (.+?) \|$", plan_text, re.MULTILINE)
    updated = match.group(1) if match else "unknown"
    tests = baseline.group(1) if baseline else "unknown"
    return f"> Snapshot: {updated} · test baseline {tests}"


def fix_snapshot(matrix_text: str, plan_text: str) -> str:
    replacement = snapshot_text(plan_text)
    if not SNAPSHOT_RE.search(matrix_text):
        raise ValueError("traceability matrix has no Snapshot line")
    return SNAPSHOT_RE.sub(replacement, matrix_text, count=1)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, default=Path("plan.md"))
    parser.add_argument("--matrix", type=Path, default=Path("docs/traceability.md"))
    parser.add_argument("--archive", type=Path, default=Path("docs/plan-archive/tasks-done.md"))
    parser.add_argument("--derive-status", action="store_true")
    parser.add_argument("--fix-snapshot", action="store_true")
    args = parser.parse_args(argv)
    plan_text = args.plan.read_text(encoding="utf-8")
    matrix_text = args.matrix.read_text(encoding="utf-8")
    if args.fix_snapshot:
        args.matrix.write_text(fix_snapshot(matrix_text, plan_text), encoding="utf-8", newline="\n")
        return 0
    if args.derive_status:
        print(derive_status(matrix_text, plan_text))
        return 0
    result = check(plan_text, matrix_text, args.plan.parent, args.archive.read_text(encoding="utf-8"))
    print(json.dumps(result, indent=2, sort_keys=True))
    for key in sorted(WARN_ONLY):
        if result[key]:
            print(f"::warning file={args.matrix.as_posix()}::Traceability: {key} is not clean (X.253 clears it)")
    failed = failures(result)
    for key in failed:
        print(f"::error file={args.matrix.as_posix()}::Traceability: {key}: {result[key]}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

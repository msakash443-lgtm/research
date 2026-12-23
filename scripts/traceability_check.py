"""Pure traceability checks for docs/traceability.md and plan.md (X.250).

The checker reports structural defects without modifying either file. Snapshot repair is the only
write operation and is deliberately opt-in and limited to the snapshot line.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

TASK_RE = re.compile(r"^\s*- \[([^]])\] \*\*([^*]+)\*\*\s*(.*)$")
REQ_RE = re.compile(r"\bREQ-[A-Za-z0-9_.-]+\b")
SNAPSHOT_RE = re.compile(r"^> Snapshot: .*", re.MULTILINE)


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


def test_files(row: dict[str, str], root: Path) -> list[str]:
    missing = []
    for name in re.findall(r"[A-Za-z0-9_./-]+\.m?js|[A-Za-z0-9_./-]+\.py", row["tests"]):
        candidates = (root / name, root / "backend" / "tests" / Path(name).name)
        if not any(candidate.exists() for candidate in candidates):
            missing.append(name)
    return missing


def check(plan_text: str, matrix_text: str, root: Path = Path(".")) -> dict:
    tasks = parse_tasks(plan_text)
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
        dead_tests.extend(test_files(row, root))
        status = row["status"]
        if status.startswith("[x]") and (not row["tests"].strip() or row["tests"].strip() in {"—", "-"}):
            done_without_test.append(index)
    referenced = set(req_ids)
    for task_id, (_, rest) in tasks.items():
        reqs = REQ_RE.findall(rest)
        if reqs and not referenced.intersection(reqs):
            orphan_task_refs.extend(reqs)
    return {
        "rows": len(rows), "duplicate_req_ids": sorted(set(duplicate_ids)), "missing_req_rows": missing_req,
        "unknown_task_ids": sorted(set(unknown_tasks)), "orphan_req_ids": sorted(set(orphan_task_refs)),
        "dead_test_files": sorted(set(dead_tests)), "done_without_tests": done_without_test,
    }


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
    parser.add_argument("--derive-status", action="store_true")
    parser.add_argument("--fix-snapshot", action="store_true")
    args = parser.parse_args(argv)
    plan_text = args.plan.read_text(encoding="utf-8")
    matrix_text = args.matrix.read_text(encoding="utf-8")
    result = check(plan_text, matrix_text, args.plan.parent)
    if args.fix_snapshot:
        args.matrix.write_text(fix_snapshot(matrix_text, plan_text), encoding="utf-8")
        return 0
    if args.derive_status:
        print(derive_status(matrix_text, plan_text))
    else:
        import json
        print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if any(result[key] for key in result if key not in {"rows"}) else 0


if __name__ == "__main__":
    raise SystemExit(main())

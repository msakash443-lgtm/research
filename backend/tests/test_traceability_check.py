import importlib.util
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "traceability_check.py"
spec = importlib.util.spec_from_file_location("traceability_check", SCRIPT)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

PLAN = """
- [x] **X.1** Done — `req: REQ-5.1a`
- [?] **X.2** Review — `req: REQ-5.1b`
"""
MATRIX = """
| Spec | Requirement | Tasks | Screen / endpoint | Tests | Status |
|---|---|---|---|---|---|
| 5.1 | REQ-5.1a Idea | X.1 | `/x` | `backend/tests/test_traceability_check.py` | [x] |
| 5.2 | REQ-5.1b Search | X.2 | `/y` | `backend/tests/test_traceability_check.py` | [?] |
"""


def test_parser_reports_clean_fixture(tmp_path):
    result = checker.check(PLAN, MATRIX, tmp_path)
    assert result["rows"] == 2
    assert result["duplicate_req_ids"] == []
    assert result["unknown_task_ids"] == []
    assert result["done_without_tests"] == []


def test_checker_reports_duplicates_unknown_tasks_dead_files_and_missing_requirements(tmp_path):
    matrix = """
| Spec | Requirement | Tasks | Screen / endpoint | Tests | Status |
|---|---|---|---|---|---|
| 5.1 | REQ-1a | X.1 X.9 | `/x` | `missing_test.py` | [x] |
| 5.2 | REQ-1a | X.2 | `/y` | — | [x] |
| 5.3 | no id | X.2 | `/z` | `backend/tests/test_traceability_check.py` | [ ] |
"""
    (tmp_path / "backend" / "tests").mkdir(parents=True)
    (tmp_path / "backend" / "tests" / "test_traceability_check.py").write_text("")
    result = checker.check(PLAN, matrix, tmp_path)
    assert result["duplicate_req_ids"] == ["REQ-1a"]
    assert result["unknown_task_ids"] == ["X.9"]
    assert result["dead_test_files"] == ["missing_test.py"]
    assert result["missing_req_rows"] == [3]
    assert result["done_without_tests"] == [2]


def test_derive_status_uses_plan_as_authority():
    matrix = checker.derive_status(MATRIX, PLAN)
    assert "| 5.1 | REQ-5.1a Idea | X.1 | `/x` | `backend/tests/test_traceability_check.py` | [x] |" in matrix
    assert "| 5.2 | REQ-5.1b Search | X.2 | `/y` | `backend/tests/test_traceability_check.py` | [?] |" in matrix


def test_fix_snapshot_only_replaces_the_snapshot_line():
    plan = "| Last updated | 2026-12-16 |\n| Test baseline | 10 passed |\n"
    matrix = "> Snapshot: old\n| A | B |\n"
    fixed = checker.fix_snapshot(matrix, plan)
    assert fixed == "> Snapshot: 2026-12-16 · test baseline 10 passed\n| A | B |\n"

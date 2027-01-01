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


def test_a_finished_task_counts_as_known_from_the_archive_and_the_plan_line_wins():
    archive = "-  [x] **X.9** Finished long ago\n- [x] **X.2** Older copy\n"
    matrix = "| 5.1 | REQ-1a | X.2, X.9, X.10 | — | — | `[ ]` |\n"

    assert checker.check(PLAN, matrix, Path("."), archive)["unknown_task_ids"] == ["X.10"]
    assert (checker.parse_tasks(archive) | checker.parse_tasks(PLAN))["X.2"][0] == "?"


def test_test_files_are_found_by_name_path_or_pattern_in_both_suites(tmp_path):
    for name in ("backend/tests/test_a_connector.py", "backend/app/web/js/test/inbox.test.mjs"):
        (tmp_path / name).parent.mkdir(parents=True)
        (tmp_path / name).write_text("")
    named = "`test_*_connector.py`, `inbox.test.mjs`, `backend/tests/test_a_connector.py`, `test_b_*.py`, `tests/test_a_connector.py`, `gone.test.mjs`"

    dead = checker.dead_test_files({"tests": named}, tmp_path)

    assert dead == ["test_b_*.py", "tests/test_a_connector.py", "gone.test.mjs"]


def test_the_command_fails_on_enforced_findings_and_only_warns_about_the_rest(tmp_path, capsys):
    (tmp_path / "plan.md").write_text("- [ ] **X.1** Open — req: REQ-9z\n", encoding="utf-8")
    (tmp_path / "archive.md").write_text("", encoding="utf-8")
    arguments = [f"--{name}={tmp_path / file}" for name, file in (("plan", "plan.md"), ("matrix", "matrix.md"), ("archive", "archive.md"))]

    (tmp_path / "matrix.md").write_text("> Snapshot: old\n| 5.1 | REQ-1a | X.1 | — | — | `[ ]` |\n", encoding="utf-8")
    assert checker.main(arguments) == 0
    warned = capsys.readouterr().out
    assert "::warning" in warned and "orphan_req_ids" in warned and "snapshot_drift" in warned and "::error" not in warned

    (tmp_path / "matrix.md").write_text("> Snapshot: old\n| 5.1 | REQ-1a | X.7 | — | `test_gone.py` | `[x]` |\n", encoding="utf-8")
    assert checker.main(arguments) == 1
    failed = capsys.readouterr().out
    assert "unknown_task_ids: ['X.7']" in failed and "dead_test_files: ['test_gone.py']" in failed


def test_a_done_row_without_a_test_is_reported_when_its_status_is_in_backticks():
    matrix = "| 5.1 | REQ-1a | X.1 | — | — | `[x]` (reviewed) |\n| 5.2 | REQ-1b | X.2 | — | — | `[x]` data, `[?]` UI |\n"
    assert checker.check(PLAN, matrix)["done_without_tests"] == [1]

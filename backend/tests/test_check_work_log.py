"""CI refuses a change that loses Work Log rows, as the PR #25 merge did (X.329)."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_work_log.py"
_spec = importlib.util.spec_from_file_location("check_work_log", SCRIPT)
check_work_log = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_work_log)

FIRST = "| 2026-12-01 | A | X.1 | first – done |"
SECOND = "| 2026-12-02 09:00Z | B | X.2 | second |"
THIRD = "| 2026-12-03 | C | X.3 | third |"


@pytest.fixture
def commit(tmp_path, monkeypatch):
    """Commit a plan with these live and archived rows in a throwaway repository; return the commit id."""
    monkeypatch.chdir(tmp_path)

    def git(*args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", *identity, *args], check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    archive = tmp_path / "docs" / "plan-archive" / "work-log-old.md"
    archive.parent.mkdir(parents=True)

    def make(live, archived=(), later_section=()):
        table = "| Date | Who | Tasks | Outcome |\n|---|---|---|---|\n"
        plan = "## 2. Tasks\n| 2026-01-01 | not a log row |\n\n## 5. Work log (append-only)\n" + table
        plan += "".join(f"{row}\n" for row in live)
        if later_section:
            plan += "\n## 6. Notes\n" + "".join(f"{row}\n" for row in later_section)
        (tmp_path / "plan.md").write_text(plan, encoding="utf-8")
        archive.write_text("".join(f"{row}\n" for row in archived), encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "plan")
        return git("rev-parse", "HEAD")

    return make


@pytest.mark.parametrize(
    ("live", "archived"),
    [
        ([FIRST, SECOND, THIRD], []),
        ([SECOND, FIRST], []),
        ([SECOND, THIRD], [FIRST]),
    ],
    ids=["appended", "reordered", "archived"],
)
def test_a_plan_that_keeps_every_work_log_row_passes(commit, capsys, live, archived):
    base = commit([FIRST, SECOND])
    commit(live, archived)

    assert check_work_log.main([base]) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("live", "archived", "lost"),
    [
        ([FIRST, THIRD], [], SECOND),
        ([FIRST, SECOND.replace("second", "changed")], [], SECOND),
        ([SECOND], [], FIRST),
    ],
    ids=["removed", "edited", "dropped-instead-of-archived"],
)
def test_a_lost_work_log_row_is_refused_and_named(commit, capsys, live, archived, lost):
    base = commit([FIRST, SECOND])
    commit(live, archived)

    assert check_work_log.main([base]) == 1
    error = capsys.readouterr().err
    assert "1 Work Log row(s)" in error and lost in error


def test_an_archived_row_copied_back_into_the_plan_is_refused(commit, capsys):
    base = commit([SECOND], [FIRST])
    commit([FIRST, SECOND], [FIRST])

    assert check_work_log.main([base]) == 1
    error = capsys.readouterr().err
    assert "are now in both" in error and FIRST in error and "missing or edited" not in error


@pytest.mark.parametrize(
    ("base_rows", "base_archive", "head_rows", "head_archive"),
    [
        ([FIRST, FIRST], [], [FIRST], []),
        ([], [FIRST, FIRST], [], [FIRST]),
        ([FIRST], [FIRST], [], [FIRST]),
        ([FIRST], [FIRST], [FIRST], []),
    ],
    ids=["both-live", "both-archived", "live-one-lost", "archived-one-lost"],
)
def test_losing_one_of_two_identical_rows_is_refused(commit, capsys, base_rows, base_archive, head_rows, head_archive):
    base = commit(base_rows, base_archive)
    commit(head_rows, head_archive)

    assert check_work_log.main([base]) == 1
    assert "1 Work Log row(s)" in capsys.readouterr().err


def test_a_row_moved_to_a_later_section_of_the_plan_is_refused(commit, capsys):
    base = commit([FIRST, SECOND])
    commit([FIRST], later_section=[SECOND])

    assert check_work_log.main([base]) == 1
    assert SECOND in capsys.readouterr().err


def test_a_row_lost_from_the_archive_is_refused(commit, capsys):
    base = commit([SECOND], [FIRST])
    commit([SECOND])

    assert check_work_log.main([base]) == 1
    assert FIRST in capsys.readouterr().err


def test_an_unknown_base_commit_is_an_error_not_a_pass(commit):
    commit([FIRST])

    with pytest.raises(subprocess.CalledProcessError):
        check_work_log.main(["0" * 40])

"""The live traceability matrix (X.251): every task and test file `docs/traceability.md` names must exist. Findings that
X.253 still has to clear only warn. How each check works is tested in `test_traceability_check.py`."""

import warnings
from pathlib import Path

from tests.test_traceability_check import checker

ROOT = Path(__file__).resolve().parents[2]


def test_every_task_and_test_file_the_matrix_names_exists():
    plan, matrix, archive = (
        (ROOT / name).read_text(encoding="utf-8")
        for name in ("plan.md", "docs/traceability.md", "docs/plan-archive/tasks-done.md")
    )

    result = checker.check(plan, matrix, ROOT, archive)

    for key in sorted(checker.WARN_ONLY):
        if result[key]:
            warnings.warn(f"traceability: {key} is not clean (X.253 clears it)", stacklevel=1)
    assert result["rows"] > 100  # the table was read
    assert {key: result[key] for key in checker.failures(result)} == {}

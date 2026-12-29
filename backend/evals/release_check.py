"""Is every measured AI step evaluated on approved gold data with the model this deployment uses? (X.301.3)

    python -m evals.release_check            # from backend/, with the deployment's LLM settings

Calls no model. It reads the committed reports, so CI can't replace it: only the deployment knows its models. A model is
identified by its configured name; a different model served under the same name can't be noticed here.

Exit status: 0 every step passed for every configured model; 1 a step failed or was not measured; 2 not checked.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.config import Settings, get_settings
from evals.baselines import BASELINES, load_approvals, approval_for
from evals.run_eval import (
    REPORTS, deployed_models, extraction_gold, extraction_hash_for, load_criteria, load_gold, screening_dataset_hash,
)


def load_reports(directory: Path = REPORTS) -> list[dict[str, Any]]:
    """Every evaluation report, newest first, with its file name."""
    reports = [
        {**json.loads(path.read_text(encoding="utf-8")), "file": path.name} for path in sorted(directory.glob("*.json"))
    ]
    return sorted(reports, key=lambda report: report["created_at"], reverse=True)


def check(
    settings: Settings, *, baselines: dict[str, Any], gold: dict, criteria: list[dict[str, str]],
    approvals: list[dict[str, str]], reports: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One row per measured prompt and configured model. The newest report that fits counts, whatever it says."""
    screening_hash, extraction_hash = screening_dataset_hash(gold, criteria), extraction_hash_for(gold)
    has_gold = {"screening": bool(gold["papers"]), "extraction": bool(extraction_gold(gold))}

    def fits(report: dict[str, Any], ref: str, kind: str, model: str) -> bool:
        if (report.get("kind"), report.get("prompt"), report.get("model_id")) != (kind, ref, model):
            return False
        if kind == "screening":
            return (report["dataset_sha256"], report.get("min_confidence")) == (screening_hash, settings.prescreen_min_confidence)
        return report["dataset_sha256"] == extraction_hash(str(report.get("schema")))

    rows = []
    for ref, entry in sorted(baselines.items()):
        kind = entry["eval"]
        if kind == "none":
            continue
        for route, model in deployed_models(settings, kind).items():
            row = {"prompt": ref, "kind": kind, "route": route, "model": model, "status": "not measured", "report": None}
            rows.append(row)
            if not has_gold[kind]:
                row["detail"] = "there is no gold data for this step yet"
                continue
            report = next((item for item in reports if fits(item, ref, kind, model)), None)
            if report is None:
                row["detail"] = "no report for this model with the current gold data, prompt and settings"
                continue
            row["report"] = report["file"]
            approval = approval_for(approvals, kind, report["dataset_sha256"])
            if approval is None:
                row["detail"] = "nobody has approved the gold data of this report"
                continue
            row["status"] = report["result"]["status"]
            row["detail"] = f"gold data approved by {approval['approved_by']} on {approval['approved_on']}"
            if row["status"] != "passed" and entry.get("report") == report["file"] and entry.get("accepted_by"):
                row["detail"] += f"; result accepted by {entry['accepted_by']}: {entry.get('reason')}"
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)
    try:
        settings = get_settings()
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, error["loc"])) or error["msg"] for error in exc.errors())
        parser.exit(2, f"Not checked: the deployment settings are not valid ({fields})\n")
    rows = check(
        settings, baselines=json.loads(BASELINES.read_text(encoding="utf-8")), gold=load_gold(),
        criteria=load_criteria(), approvals=load_approvals(), reports=load_reports(),
    )
    if not rows:
        print("Not checked: this environment has no AI model configured.", file=sys.stderr)
        return 2
    for row in rows:
        print(f"{row['status'].upper()} {row['prompt']} {row['route']} model={row['model']} "
              f"report={row['report'] or 'none'}: {row['detail']}")
    open_rows = sum(row["status"] != "passed" for row in rows)
    print(f"{open_rows} of {len(rows)} without a passing evaluation. This does not replace a person's acceptance.")
    return 1 if open_rows else 0


if __name__ == "__main__":
    raise SystemExit(main())

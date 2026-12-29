# Evaluation harness (plan X.5)

Measures the AI steps against the scholar's hand-labelled gold set (`backend/tests/gold`, X.15) using
the spec §11 targets, and makes sure no prompt change ships without a fresh measurement.

## Pieces

- `app/evaluation.py`: the metrics (pure functions).
  - Screening: Cohen's kappa ≥ 0.8 on the papers the AI decided. The share of "maybe" answers is
    reported next to it. The false-exclusion rate (gold *include* the AI suggested excluding) must be
    below 2%.
  - Extraction: field-level precision and recall ≥ 90% on the critical fields.
  - Any AI failure, or a metric that can't be computed, makes the result **incomplete**, never passed.
- `evals/run_eval.py`: runs the real prompt and model over the gold set and writes a report to
  `evals/reports/`. Reports hold paper ids and outcomes only, no titles or abstracts.
- `evals/screening_criteria.json`: the criteria the scholar screened the gold set with
  (`[{code, kind, text}]`). Empty until Q10 is answered.
- `evals/gold_approvals.json`: which gold data a person approved for measuring quality. Empty until then.
- `evals/release_check.py`: whether the models a deployment uses have a passing report.
- `evals/baselines.json`: one entry per prompt version the app uses, checked by
  `tests/test_eval_baselines.py`.

## The rule CI enforces

For every prompt version the app calls:

1. There must be an entry in `baselines.json`, and no entry for a prompt version the app no longer uses.
   A new prompt version therefore can't merge without a new entry.
2. `eval: "none"` needs a reason (there is no gold dataset type for that step yet).
3. `eval: "screening"`:
   - **While the gold set is empty:** status `unevaluated` with a reason.
   - **Once it has papers:** status `passed` or `failed`, plus a `report` path. That report must name
     this prompt version and carry the dataset hash of the *current* gold set and criteria. Changing
     the prompt, the gold set or the criteria therefore fails CI until someone re-runs the evaluation
     and updates the entry. A `failed` baseline also needs `accepted_by` and a `reason`: shipping a
     known regression is a person's decision.
4. `eval: "extraction"`: the same, but the trigger is the gold set's verified extractions
   (`papers[].extraction`), and the report's hash must match the current gold extractions under the
   extraction schema version the report names (`schema`). A report for a schema version the app no
   longer has does not count.
5. A report counts only if its gold data is approved and it names the model it measured.

CI never calls a model (no credentials, and it would cost tokens).

## Approving gold data

The person responsible for the gold set approves the exact data, never an AI. Print its hash, then add
an entry to `gold_approvals.json`:

```bash
python -m evals.run_eval screening --dataset-hash
```

```json
{"kind": "screening", "dataset_sha256": "<hash>", "approved_by": "<name>", "approved_on": "<date>", "reference": "<where the approval is recorded>"}
```

Any change to the gold set or criteria (for extraction: to the gold extractions or schema) gives another
hash and needs a new approval.

## Before a release: the deployed model

CI can't see which model is deployed. From `backend/`, with the deployment's LLM settings:

```bash
python -m evals.release_check
```

It calls no model. For each measured prompt and each configured model it shows the newest report made
with that model, the current gold data and the current settings: `PASSED`, `FAILED`, `INCOMPLETE` or
`NOT MEASURED`. Exit code 0 = all passed, 1 = at least one did not, 2 = not checked. It compares model
names, so give a changed model a new name. The result does not replace a person's acceptance.

## Running

From `backend/`, with `LLM_API_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` set:

```bash
python -m evals.run_eval screening
```

Exit code 0 = passed, 1 = failed, 2 = incomplete. Commit the report and point the baseline entry at it.

`--route` chooses the configured model: `standard` (`LLM_MODEL`, the default), `local`
(`LOCAL_LLM_MODEL`), `extraction-local` or `extraction-fallback` (`EXTRACTION_LOCAL_LLM_MODEL` and its
fallback). A run uses that one model only, even when quota fallback is on.

Extraction runs the same way, over the gold set's verified extractions (`papers[].extraction`), and
reads each gold paper's abstract:

```bash
python -m evals.run_eval extraction --schema default
```

Gap metrics wait for the gap miner (M3.9) and a gold format for known gaps.

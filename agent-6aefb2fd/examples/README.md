# ENTIRELY SYNTHETIC end-to-end example

The 12 rows here were invented only to exercise interfaces, missing values, an exact export duplicate, an IQR flag, two planned analyses and six figure types. They are not UCI data, an official case, a prepared answer, a baseline, a score or scientific evidence.

From the installed Skill directory (`/skills/weekly-skill`), with a new empty output directory:

```bash
python scripts/pipeline.py check-deps
python scripts/pipeline.py validate \
  --case examples/synthetic-case.json \
  --plan examples/synthetic-plan.json
python scripts/pipeline.py run \
  --case examples/synthetic-case.json \
  --plan examples/synthetic-plan.json \
  --task examples/synthetic-task.md \
  --output /app/output
```

`source.path: synthetic-data.csv` resolves relative to the plan. The synthetic-only duplicate rule removes the repeated r2 export row from the analysis population while retaining it and its flags in the cleaned artifacts. The outlier is flagged, not deleted. Welch and Pearson methods, direction, alpha and the Holm family are frozen before computation; these are interface demonstrations, not domain recommendations.

## Resume and deliberate recovery drill

```bash
# Reuses each stage only after every declared hash validates.
python scripts/pipeline.py run \
  --case examples/synthetic-case.json \
  --plan examples/synthetic-plan.json \
  --task examples/synthetic-task.md \
  --output /app/output --resume
```

The test suite injects a statistics-stage failure, checks the failed `result.json`, resumes without injection, tampers with a cleaned artifact, and confirms that the stale stage and every downstream stage rerun. The fault-injection option is intentionally hidden from ordinary CLI help and must not be used for real analysis.

## Illustrative output structure only

The following is a schema sketch, not an execution result. Actual numbers, paths, versions, hashes and statuses come only from a run.

```json
{
  "case_id": "synthetic-example-only",
  "status": "<complete|partial|failed from actual run>",
  "summary": "<actual row/figure accounting>",
  "analysis_results": "<actual estimates, CIs, diagnostics and p-values>",
  "quality": "<actual reconciliation and generated/failed counts>",
  "stages": "<actual per-stage commands, return codes and skip validation>",
  "checkpoints": "<actual input/upstream/output hash records>",
  "sources": "<actual case/plan/task/source hashes>",
  "artifacts": "<actual raw, cleaned, tables, figures and report>",
  "change_records": "<actual per-row missing/duplicate/outlier/exclusion records>",
  "uncertainty": "<actual limitations and not-estimable items>"
}
```

For a successful run, inspect `result.json`, `report/report.md`, `run-manifest.json`, `checkpoints/`, and `logs/attempts/`. The repository's `../validation/` is development evidence, not part of the installed Skill and not an official result.

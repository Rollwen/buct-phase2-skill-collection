# ENTIRELY SYNTHETIC minimum invocation example

These hand-invented rows demonstrate only the file interface and deliberate missing/duplicate/outlier accounting. They are not UCI data, an official case, an expected answer, a formal test output, or scientific evidence.

From the installed Skill directory (`/skills/weekly-skill`):

```bash
# Structural inventory only; standard library, no statistics.
python scripts/inspect_source.py \
  --csv examples/synthetic-data.csv \
  --output /app/work/synthetic-inventory.json

# Agent-authored plan and original contract validation; no scientific imports.
python scripts/analyze.py \
  --case examples/synthetic-case.json \
  --plan examples/synthetic-plan.json \
  --validate-only

# Full computation, only in a runtime satisfying requirements.txt.
python scripts/analyze.py \
  --case examples/synthetic-case.json \
  --plan examples/synthetic-plan.json \
  --output /app/output
```

The full command reads `synthetic-data.csv` relative to the plan. It fixes Welch's comparison and a Mann-Whitney sensitivity analysis before computation, flags rather than deletes IQR outliers, removes one intentionally duplicated export row under an explicit synthetic-only rule, applies the declared Holm family, and uses seed 20261222. These choices demonstrate syntax and are not recommended defaults for real data.

## 示意输出 / illustrative output only

The following is a **schema sketch, not an execution result**. Actual values, artifact paths, hashes, versions, statuses and uncertainty are generated at run time. No numerical synthetic answer is supplied.

```json
{
  "case_id": "synthetic-example-only",
  "status": "<complete|partial|failed from actual run>",
  "summary": "<actual row/analysis accounting>",
  "analysis_results": "<actual estimates, CIs, diagnostics and p-values; not precomputed here>",
  "sources": "<actual path and SHA-256>",
  "hashes": "<actual input/code/artifact SHA-256 values>",
  "logs": "<actual analysis-log.jsonl path and SHA-256>",
  "artifacts": "<actual snapshots, tables, figures, plan and code>",
  "change_records": "<actual missing/duplicate/outlier actions and source rows>",
  "uncertainty": "<actual limits and failed/not-estimable items>"
}
```

In an environment without scipy/pandas, the honest full-run outcome is a failed `result.json` with available hashes/log evidence and no statistical results; `--validate-only` and `--check-deps` remain usable. The scripts never install dependencies.

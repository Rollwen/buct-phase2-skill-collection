---
name: auditable-stage-data-analysis
description: Execute auditable CSV and read-only SQLite research analysis as hash-linked import/profile, explicit cleaning, statistics, visualization and report stages. Use for UCI Concrete/Iris/Wine-style tables or similar cases requiring missing/duplicate/outlier accounting, descriptive or planned inferential statistics, figures, reproducible numeric reports, checkpoints, verified resume, failure localization and preservation of every original output_contract field.
---

# Auditable five-stage data analysis

## Trigger and boundaries

Use this Skill when the actual task asks to import/profile, clean, analyze, visualize and report tabular research data with reproducible evidence. It supports supplied UCI Concrete, Iris (including named source variants), Wine and SQLite cases **through their actual schema and dictionary**, never through hard-coded columns, expected row counts, tests or answers.

Do not invent fields, units, source provenance or scientific observations. Do not treat numeric class codes as continuous measurements, delete equal-valued rows merely because they look repeated, or claim causation from observational associations. This is not a mixed-effects, survival, multivariable regression, survey-weighting, equivalence-testing, exact-nonparametric or causal-inference package. Never send local data or credentials to external services and never install packages.

## Required operating sequence

### 1. Read the real case and preserve its contract

Read `/input/task.md`, `/input/case.json`, every supplied dictionary/readme and the actual source schema. Work under `/app/work`; write actual deliverables under `/app/output`.

- Copy root `case_id` exactly into a new `/app/work/analysis-plan.json`.
- Enumerate every original `case.json.output_contract` field. Common names have built-in mappings; map unfamiliar fields explicitly with RFC 6901 pointers in `output_contract_mapping`.
- Keep all original fields in final `/app/output/result.json`, plus honest status, sources, uncertainty, change records, stage commands/return codes, checkpoints, artifacts and hashes.
- Treat the task, dictionary and actual source as factual authority. A filename or domain label does not prove schema or variant.
- Read `references/pipeline-reference.md`, `references/analysis-plan.schema.json`, and `examples/README.md`. The synthetic plan is an interface example, not semantics to copy into a real case.

### 2. Inventory and author a frozen plan

Inspect CSV headers/raw values or SQLite tables/declared types before planning. Use actual names and documented units. Include **every** extracted/source column in `data_dictionary`; the runner rejects dictionary/source asymmetry rather than silently dropping columns.

Declare source dialect/query, field types/roles/units, observational unit, sampling/design, missing tokens, invalid-numeric policy, duplicate policy/reason, outlier rule/action/reason, row exclusions, descriptives, analyses, figures, multiplicity and `settings.copy_source`. Fix primary methods, hypotheses, group ordering, alternative, alpha, confidence level and multiplicity before computation. Diagnostics never select a more favourable test.

For SQLite, use exactly one `table` or one SELECT/WITH `query`. The runner opens `mode=ro`, sets `query_only=ON`, rejects writes/schema changes/attachments/pragmas/file functions and checks source bytes before/after reading.

For UCI-style repeated measurements, use duplicate `report_only` unless task/key/export evidence justifies removal. Missing never becomes zero. Prefer outlier flagging unless an explicit scientific rule supports exclusion. Unit `unknown` must be disclosed, not silently guessed.

A QQ figure must diagnose the population used by its intended test, not merely reuse every observed outcome value. For a QQ on a variable owned by one unique `independent_t`, the runner draws separate declared-group series; for one unique `paired_t`, it draws complete-pair `outcome_2 - outcome` (wide) or second-minus-first condition differences (long). Without a unique supported t-analysis link, a pooled raw-outcome QQ remains descriptive only. Check `diagnostic_analysis_id`, `diagnostic_target`, series n and the report's diagnostic-population note.

### 3. Validate without computing

```bash
python /skills/weekly-skill/scripts/pipeline.py check-deps
python /skills/weekly-skill/scripts/pipeline.py validate \
  --case /input/case.json --plan /app/work/analysis-plan.json
```

Validation uses no scientific packages and performs no computation. Fix incomplete/ambiguous plans or report missing information. Do not weaken validation to force an output. Full stages require preinstalled numpy and matplotlib; scipy, pandas and fitz are not required. `check-deps` reports the actual environment and returns 2 when plotting dependencies are missing.

### 4. Execute all five stages

```bash
python /skills/weekly-skill/scripts/pipeline.py run \
  --case /input/case.json \
  --plan /app/work/analysis-plan.json \
  --task /input/task.md \
  --output /app/output
```

The parent spawns `import_profile -> clean -> statistics -> visualize -> report` as separate subprocesses. It records argv, cwd, stdout/stderr, return codes and events for each. It writes `result.json` only after stage outcomes are known. Exit codes are 0 `complete`, 3 `partial`, 2 failed/invalid.

Principal artifacts are:

- `import_profile/`: raw JSONL/CSV snapshots, structural profile, optional source copy;
- `clean/`: all raw rows with source-row/missing/invalid/duplicate/outlier/inclusion flags, cleaning counts/reasons;
- `statistics/`: canonical statistics JSON and descriptive/inferential CSV;
- `visualize/`: runtime PNGs and population/axis/n/hash metadata;
- `report/`: Markdown report populated from statistics JSON and its payload;
- `checkpoints/`, `logs/attempts/`, `runs/`, `run-manifest.json`, and root `result.json`.

The report links each numeric row to a pointer such as `statistics/statistics.json#/analysis_results/0`; it does not independently recalculate prose numbers. Every raw row remains in cleaned artifacts: `cleaned_output_rows == raw_rows`, and `included + excluded == raw_rows`.

### 5. Resume only after hash validation

For an interrupted/failed run of the **same** case and plan, use:

```bash
python /skills/weekly-skill/scripts/pipeline.py run \
  --case /input/case.json --plan /app/work/analysis-plan.json \
  --task /input/task.md --output /app/output --resume
```

A stage skips only if case, plan, optional task, source, all code files, immediate upstream outputs and every declared stage output match their recorded SHA-256 values. A skipped stage links its original executed command and return code. Any mismatch reruns that stage and disables downstream skipping for the attempt. Do not use a new output directory for resume. For a changed scientific question/plan, use a new output directory and label the analysis separately rather than rewriting the primary result.

### 6. Handle failures and inspect before responding

On failure, read `result.json.failure`, the named stage's `execution.json`, `error.json`, stdout/stderr and global/stage JSONL logs. Completed checkpoints remain intact. Missing dependency, empty data, invalid type, zero variance, sparse cells, ambiguous pairs, query failure, permission error and source mutation must remain explicit; never replace them with synthetic data or guessed numbers.

Before responding, verify:

- [ ] Actual source/dictionary were read; `case_id` and every original contract field survive.
- [ ] Case/plan/task/source/code/input/upstream/output hashes and current stage return codes are present.
- [ ] Raw/clean/included/excluded counts reconcile; every excluded row has visible flags/reasons.
- [ ] Duplicate/outlier/missing behavior exactly matches the frozen plan; no zero-filling or silent projection occurred.
- [ ] Variable-wise/complete-pair/group n, units, estimate direction, CI method, raw/adjusted p and limitations match JSON.
- [ ] Figures agree with the included population and have labels, n, paths and hashes; failed figures are disclosed. Independent-t QQ series are group-wise and paired-t QQ uses the same complete-pair differences as the test, never pooled pre/post rows.
- [ ] Report numeric pointers resolve to the same values in `result.json` and `statistics.json`.
- [ ] Not-estimable/failed requested items make status `partial` when stages otherwise finish; a stage failure is `failed`.
- [ ] Interpretation separates statistical significance, practical importance and causality. Non-significance is not equivalence.

## Local self-check

`python /skills/weekly-skill/tests/test_pipeline.py --work-dir /app/work/skill-tests` runs only invented integration tests: full CSV and SQLite runs, all-skip resume, injected statistics failure and recovery, cleaned-output tampering/downstream invalidation, dangerous-query/contract rejection, probability reference values and report linkage. These are not official answers, baseline comparisons or scores.

The included CSV, plan and expected-free schema sketch under `examples/` are entirely synthetic. Runtime PNGs are generated, never supplied as prepared submission binaries.

# Auditable stage pipeline reference

This document specifies interfaces and methods, not case answers. Derive a new plan from the actual `case.json`, `task.md`, data dictionary and source on every run.

## 1. Inputs and invocation

Required inputs are a UTF-8 case JSON, an explicit plan JSON and an existing CSV or SQLite source. `case_id` must match exactly. Relative `source.path` resolves against the plan directory. Passing `task.md` is strongly recommended so its bytes enter every checkpoint.

```bash
python /skills/weekly-skill/scripts/pipeline.py validate --case /input/case.json --plan /app/work/analysis-plan.json
python /skills/weekly-skill/scripts/pipeline.py run \
  --case /input/case.json --plan /app/work/analysis-plan.json --task /input/task.md --output /app/output
```

Use a new/empty output directory for a new analysis. To continue the same analysis, add `--resume`; an existing `run-manifest.json` without `--resume` is rejected to prevent mixing artifacts. A lock prevents concurrent writers. The CLI returns 0 for `complete`, 3 for `partial`, and 2 for a failed stage/invalid invocation. Worker stages return 0 on success and 2 on error. All stage processes run without a shell.

Python >=3.10 is required. Import, cleaning and statistics use only the standard library. Visualization lazily imports preinstalled numpy and matplotlib (Agg); scipy, pandas and fitz are neither imported nor installed. `check-deps` reports actual versions and returns 2 if numpy or matplotlib is unavailable. If visualization cannot start, prior checkpoints and a failed contract-preserving `result.json` remain available.

## 2. Frozen plan

The JSON Schema is `analysis-plan.schema.json`; `pipeline.py validate` performs additional fail-closed semantic validation without jsonschema. A plan contains:

- `source`: CSV encoding/delimiter, or SQLite `table`/single `query` (exactly one);
- `data_dictionary`: every source column with exact name, declared type, role, unit (`1`, documented unit, or `unknown`) and description;
- `design`: question, observational unit, sampling and independent/paired/one-sample/cross-sectional/other structure;
- `cleaning`: exact missing tokens, invalid numeric policy, duplicate policy/reason, outlier rule/action/reason and explicit exclusions;
- `descriptives`, `analyses`, `figures`, `multiplicity`, `output_contract_mapping`, and `settings.copy_source`.

Dictionary and source columns must match as sets; an omitted column is an error, not silent projection. Numeric class codes should be categorical when their semantics are labels. Repeated numeric rows in Concrete/Iris/Wine-like data are not automatically accidental duplicates: use `report_only` unless actual key/export evidence supports a drop policy. Unknown required units stay `unknown` and must be disclosed. Do not infer causal design from a p-value.

After seeing results, do not rewrite a primary hypothesis, direction, exclusion, method or multiplicity family to improve significance. Create a separately labelled exploratory plan and output directory instead.

## 3. Stages and artifacts

Stages execute in this exact order, each as a subprocess with its own event log, stdout/stderr, argv and return code.

| Stage | Principal outputs | Operation |
|---|---|---|
| `import_profile` | `raw_snapshot.jsonl`, `raw_snapshot.csv`, `profile.json`, optional source copy | Validate case/plan/schema; capture raw rows/types, source SHA-256, raw missing/parse profile. No row filtering. |
| `clean` | `cleaned.jsonl`, `cleaned.csv`, `cleaning.json` | Apply explicit conversions, missingness, duplicate/exclusion/outlier rules. Every raw row remains with source row and flags. |
| `statistics` | `statistics.json`, `descriptive_statistics.csv`, `inferential_statistics.csv` | Use only `__included=true`; calculate variable-wise complete-case summaries and frozen analyses. |
| `visualize` | `figures.json`, runtime `figures/*.png` | Generate distributions/points/counts/correlation displays from the same included rows; record axes, n and hashes. |
| `report` | `report.md`, `report_payload.json` | Populate all tables from statistics JSON, link figures, preserve limitations and JSON pointers. |

The parent then writes root `result.json` and `run-manifest.json`, plus `runs/<attempt>/run-manifest.json`. Earlier attempt logs and run manifests are retained. Non-finite JSON values become null and cannot be quoted as numeric findings.

### Cleaning order and no-loss invariant

1. Snapshot raw extracted values and source row numbers.
2. Apply only plan/global/field missing tokens and declared type conversion. SQLite NULL is missing. Invalid numeric either stops the clean stage or becomes flagged missing under `coerce_with_flag`; non-finite values become flagged missing. Missing is never zero.
3. Detect exact raw/key duplicates; apply `report_only`, `exact_drop_first`, `key_drop_first`, or `key_error` exactly.
4. Apply explicit row rules (`eq/ne/lt/le/gt/ge/in/is_missing/not_missing`) with reasons.
5. Compute outlier thresholds on currently eligible rows: IQR `[Q1-factor*IQR,Q3+factor*IQR]` (default factor 1.5), or robust z `0.6745*(x-median)/MAD` (default threshold 3.5). Flag or exclude only as planned. MAD=0 yields no robust-z flags and a warning.
6. Retain all rows and reconcile `cleaned_output_rows == raw_rows` and `included + excluded == raw_rows`.

Statistics and figures use included rows only; variable-wise missingness can further reduce n. Excluded rows are not physically erased. `row_changes` records each affected source row, flags and reasons.

## 4. Checkpoint and resume algorithm

`checkpoints/<stage>.json` is written last, after a successful worker. It records:

- schema, stage, attempt, execution record and success status;
- SHA-256 and paths for case, plan, optional task, actual source, and all four code files;
- the complete output-name/hash map of the immediate upstream checkpoint;
- SHA-256 for every declared output, including dynamic PNGs and the stage event log.

On `--resume`, a stage is skipped only if its checkpoint exists, schema/stage/status match, every input/code/source/upstream value is exactly equal, every declared output exists within the output directory, and all output hashes match. A skipped record links the original executed command and return code and has `executed_this_attempt=false`. If any check fails, that stage reruns and downstream skipping is disabled for the attempt even if a rerun happens to reproduce identical bytes. Thus stale evidence is never silently reused.

On failure, `result.json` and the run manifest identify `failure.stage`, command, worker return code, exception/traceback and stdout/stderr paths. Completed checkpoints remain reusable. Root `status` is `failed`; requested but unmapped contract fields become explicit `not_completed` objects in this failure path. Successful-plan validation instead rejects unmapped fields before computation.

## 5. Statistical methods

All methods, hypotheses, group ordering, alternatives, alpha and confidence levels are fixed in the plan. Diagnostics never auto-switch tests. Ordered two-group levels are `[reference, comparison]`; mean and rank effects use comparison minus reference.

| Type | Implementation and limitations |
|---|---|
| `one_sample_t`, `paired_t` | Mean-difference t CI and Hedges-g difference with normal-approximation CI. Paired wide (`outcome_2`) or long (`pair_id`, `condition`, two levels); duplicate pair/condition is not estimable. |
| `independent_t` | Student or Welch t, mean-difference t CI, pooled-SD Hedges g and approximate CI. Per-group moments and median-centred Levene/Brown-Forsythe diagnostics are descriptive. |
| `mannwhitney` | U, rank-biserial correlation and normal asymptotic p with tie correction; two-sided continuity correction. Small n and absence of an effect CI are disclosed. |
| `one_way_anova` | Classic or Welch F, group means, eta squared and omega squared. Eta decomposition remains descriptive for Welch. |
| `kruskal` | Tie-corrected H, chi-square asymptotic p, medians and untruncated epsilon squared. |
| `chi_square` | Pearson independence statistic, expected-cell diagnostic and Cramer's V. Sparse tables are warned about, not silently collapsed or replaced. |
| `pearson` | Complete-pair r, t-based p and Fisher-z back-transformed CI (n>=4); inspect scatter/linearity. |
| `spearman` | Average-tie ranks and descriptive coefficient/complete-pair n; no inferential p is emitted in this dependency-free version. |

Descriptives include eligible/valid/missing n, mean, sample SD, standard error, t mean CI, median, type-7 Q1/Q3, min/max, IQR and skewness; categorical levels have counts/proportions. Distribution tails use continued-fraction/series incomplete beta/gamma algorithms. Mean/effect CIs are unadjusted for multiplicity. Hedges-g CIs are normal approximations, not exact.

Families support `none`, `holm`, `bonferroni`, and `benjamini_hochberg`. Raw p, adjusted p, family/method/size and decision p are all retained. A large p does not prove equivalence; a small p does not prove practical or causal importance. Shapiro-Wilk is not claimed without scipy; moments and optional QQ plots are diagnostics, not proofs.

## 6. Figures and numeric/report linkage

Figures are `histogram`, `boxplot`, `scatter`, `categorical_bar`, `qq`, or `correlation_heatmap`. Continuous analyses should show distributions/points rather than only means. Heatmap cells use pairwise complete Pearson r. Figure metadata records actual valid n/groups/counts, axes and units. A figure error remains explicit and makes the run partial if other stages complete.

A `qq` figure is automatically linked to its intended t diagnostic when exactly one supported analysis owns its `variable`: an `independent_t` produces separate QQ series for the two declared groups, while a `paired_t` produces complete-pair second-minus-first differences in wide or long format. This prevents a pooled group-mean mixture or pooled pre/post rows from being mislabeled as the test's normality diagnostic. If no unique supported t analysis owns the variable, the raw pooled-outcome QQ remains available as a descriptive display and is marked `pooled_outcome_without_unique_supported_t_analysis`. Analysis-linked records include `diagnostic_analysis_id`, `diagnostic_target`, per-series n/mean/sample SD/min/max, axis labels and a report-visible population note. QQ displays remain diagnostics; they neither prove normality nor select a replacement test.

The report writer reads `statistics.json`; it does not recompute values for prose. Every descriptive and inferential table row includes an RFC 6901 pointer such as `statistics/statistics.json#/analysis_results/0`. `result.json` receives the same analysis objects. Figure hashes and population metadata link displays to cleaned data. This supports direct numeric-to-JSON verification.

## 7. Result and original output contract

Canonical keys include `case_id`, `status`, `summary`, `design`, `data_dictionary`, `profile`, `quality`, `cleaning`, `descriptive_statistics`, `analysis_results`, `statistics`, `figures`, `artifacts`, `sources`, `hashes`, `logs`, `checkpoints`, `stages`, `change_records`, `uncertainty`, `warnings`, `runtime`, `errors`, `failure`, and `report`.

Every original `case.json.output_contract` field is copied by exact name into root `result.json`. Common aliases are built in; unfamiliar fields require `output_contract_mapping` with an RFC 6901 pointer into the canonical object. `case_id` always comes from the case. The original contract is also retained. Unknown fields are never silently discarded. A non-estimable requested analysis or failed figure yields `partial`, not a false `complete`.

## 8. Scope and failure handling

This is not a mixed-effects, survival, multivariable regression, survey-weighting, equivalence-testing, exact nonparametric, BCa bootstrap or causal-inference package. It does not download UCI snapshots or assume their row counts/column names. The supplied actual data and dictionary are authoritative.

Empty tables, missing columns, invalid types, zero variance, sparse cells, ambiguous pairs, failed queries, permissions, unavailable plotting packages and source mutation are reported at the responsible stage. SQLite opens by URI `mode=ro`, sets `query_only=ON`, accepts one SELECT/WITH only, rejects writes/schema changes/attachments/pragmas/file functions, and verifies source bytes before/after reading. Byte hashes establish identity, not scientific provenance. WAL-sidecar/external provenance and causal identification remain outside the hash guarantee.

Run `tests/test_pipeline.py --work-dir <writable-validation-dir>` for synthetic end-to-end, SQLite read-only, contract, probability reference, failure/resume and hash-staleness checks. No test uses official data or prepared answers.

# Analysis-plan reference (interface and methods)

This is a method reference, not an answer key. The Agent must derive a new plan from each actual `/input/case.json`, `task.md`, dictionary and source. The synthetic example is deliberately non-scientific.

## 1. Plan lifecycle and paths

1. Read task, case, dictionary and source inventory.
2. Write and validate the complete plan before descriptive or inferential computation.
3. Record the plan SHA-256; execute exactly that plan.
4. Do not edit hypotheses, group ordering, primary method, exclusions or multiplicity after inspecting results. If new information requires a change, stop, write a new timestamped plan and label the new analysis exploratory; do not present it as the frozen primary analysis.
5. Recompute all hashes after a legitimate plan revision and retain the change record.

Relative `source.path` values resolve against the plan directory. Absolute paths are accepted. Use a UTF-8 JSON file matching `analysis-plan.schema.json`; the runner additionally performs fail-closed semantic validation without requiring `jsonschema`.

## 2. Source interfaces

### CSV

```json
{
  "type": "csv",
  "path": "/input/actual.csv",
  "encoding": "utf-8-sig",
  "delimiter": ","
}
```

CSV is read as raw text first. Declared dictionary types are then applied. Empty/default missing conversion is not delegated to pandas defaults: only the plan's global and field-level `missing_tokens` define missingness. Numeric parsing failures either stop the run (`error`) or become flagged missing (`coerce_with_flag`), as explicitly selected.

### SQLite

```json
{
  "type": "sqlite",
  "path": "/input/actual.sqlite",
  "query": "SELECT specimen_id, group_label, outcome FROM actual_table WHERE outcome IS NOT NULL"
}
```

Use exactly one of `table` or `query`. The database must already exist and is opened by URI in `mode=ro`; `PRAGMA query_only=ON` is also set. Queries may begin with `SELECT` or `WITH`, have at most one trailing semicolon, and cannot contain writes, schema changes, pragmas, attachments or file/extension functions. Query failure, missing tables/columns and zero rows are reported, not replaced by synthetic data. The raw result of the fixed query is snapshotted before cleaning.

For either source, `settings.copy_source=true` copies the original source into the runtime evidence bundle and records its SHA-256. Hashing identifies bytes; it does not prove scientific provenance.

## 3. Dictionary and design

Each dictionary item requires:

- `name`: exact source column;
- `type`: `numeric`, `integer`, `categorical`, `boolean`, `datetime`, or `text`;
- `role`: outcome, group, identifier, covariate, etc.;
- `unit`: unit from supplied documentation, `1` for unitless, or `unknown` with a limitation;
- `description`: field semantics and source variant where relevant;
- optional `missing_tokens`, `allowed_values`, and `boolean_mapping`.

Class codes in Wine/Iris-like files must not be treated as continuous merely because they are digits. Concrete mixture measurements and compressive strength must use the supplied units. Identically valued rows can represent genuine specimens/flowers/wines; exact-row duplication alone is not proof of an accidental duplicate. Use `report_only` unless task/key evidence supports removal.

Design must declare research question, observational unit, sampling and structure. Ordered `group_levels` are `[reference, comparison]`; all mean/rank effects use the documented comparison-minus-reference direction. Paired wide data use `outcome` and `outcome_2`; paired long data use `pair_id`, `condition`, and exactly two `condition_levels`. Duplicate pair/condition combinations stop that analysis because pairing is ambiguous.

## 4. Cleaning and quality accounting

Order of operations:

1. Snapshot raw extracted data.
2. Apply explicit missing tokens and declared type conversion; count invalid values.
3. Count exact duplicates; apply only the declared exact/key policy.
4. Apply explicit row-exclusion rules and record matched counts/reasons.
5. Compute outlier thresholds on the eligible analysis population; flag or exclude only as declared.
6. Save flags/source row numbers and final cleaned analysis table.
7. Compute variable-wise complete-case descriptive and inferential samples.

`iqr` uses `[Q1-factor*IQR, Q3+factor*IQR]`, default factor 1.5. `robust_z` uses `0.6745*(x-median)/MAD`, default absolute threshold 3.5. If MAD is zero, no robust-z flags are produced by the current implementation; this must be considered when reviewing quality. Outliers are not intrinsically errors. Missing, invalid and non-finite values are not converted to zero. Analysis-wise omission is reported through n; no claim of missing-at-random is automatically made.

## 5. Descriptive output

Numeric summaries report total, missing, valid and non-finite counts, mean, sample SD (`ddof=1`), standard error, t-based mean CI, median, Q1/Q3, min/max, IQR and skewness where estimable. Categorical summaries report counts and proportions by observed non-missing level. Grouped summaries use the declared group variable; missing group labels form a pandas `dropna=False` descriptive group where supported. The CSV flattens nested values as JSON text; `result.json` retains full structure.

Mean CIs describe uncertainty in a population mean under model/design assumptions. They are not individual prediction intervals or observed data ranges.

## 6. Fixed inferential methods

The `rationale`, null/alternative hypotheses, `alternative`, `alpha`, `confidence_level`, and `effect_ci` are mandatory for every analysis. Diagnostics are returned with each result and never change the test automatically. For Pearson and Spearman, `alternative` controls the SciPy p-value (`two_sided` is translated only at the API boundary); it does not change the coefficient or silently select a direction after seeing results.

| `type` | Required choices and output | Assumptions / effect and interval |
|---|---|---|
| `one_sample_t` | `outcome`, `null_value`; t mean-difference CI | Independence and approximate mean-model suitability; Shapiro outcome diagnostic. Hedges-g correction of mean difference/SD with normal-approximation CI when `analytic`. |
| `independent_t` | `outcome`, `group`, two `group_levels`, `equal_variances` | Independent units; per-group Shapiro and median-centred Levene diagnostics. Mean-difference t/Welch CI; pooled-SD Hedges g with normal-approximation CI when `analytic`. |
| `paired_t` | wide or long paired fields | Independent pairs and suitable paired differences; Shapiro differences. Mean paired-difference t CI and Hedges-g difference with approximate CI. |
| `mannwhitney` | two independent ordered groups | Shape/location interpretation depends on distribution shape; report stochastic-ordering effect. Rank-biserial = `P(comparison>reference)-P(comparison<reference)`; optional group-resampling percentile bootstrap CI. |
| `wilcoxon` | wide or long pairs | Symmetric difference distribution is needed for a location-shift interpretation; zero handling via `zero_method`. Matched-pairs rank-biserial; optional paired-resampling percentile bootstrap CI. |
| `one_way_anova` | `method: classic` or `welch` | Independent groups; per-group Shapiro and Levene. F/dfs/p, group means, eta squared, omega squared; optional eta percentile bootstrap CI. Eta decomposition is descriptive when Welch F is used. |
| `kruskal` | two or more independent groups | Kruskal-Wallis H, group medians and epsilon squared `(H-k+1)/(N-k)` without truncating negative values; optional percentile bootstrap CI. |
| `chi_square` | categorical `row`, `column` | Independent observations and expected-cell diagnostic. Pearson chi-square and unadjusted Cramer's V; optional row-resampling percentile bootstrap CI. |
| `fisher_exact` | categorical `row`, `column`; exactly 2x2 | Conditional exact p and sample odds ratio. `log_wald` CI is approximate, with 0.5 added to all cells only when a zero exists; it is not a conditional exact CI. |
| `pearson` | numeric `x`, `y` | Inspect linearity/scatter and independence; Fisher-z analytic CI assumes suitable bivariate normal structure. Coefficient is itself the effect size, not a slope or causal effect. |
| `spearman` | numeric/ordinal `x`, `y` | Monotonicity and independence; coefficient with optional row-resampling percentile bootstrap CI. Ties use scipy's standard implementation and merit inspection. |

If a key effect CI uses `none`, the plan must have a substantive reason in `notes` and the final interpretation must identify the missing uncertainty estimate. Prefer an appropriate analytic or prespecified bootstrap interval. Bootstrap intervals are percentile, not BCa; independent groups are resampled separately, pairs/rows are resampled together, and each analysis has a deterministic seed derived from `settings.seed` and analysis ID. Failed/degenerate replicates are omitted and successful counts are disclosed.

Small n, zero variance, empty levels, too few pairs or singular tables can make an analysis `not_estimable`. The runner retains other completed analyses and marks the overall run partial.

## 7. Assumptions are diagnostics, not a significance switch

Shapiro-Wilk requires n>=3 and is not run above n=5000; a QQ plot and design knowledge are preferred for large samples. Levene uses the median centre (Brown-Forsythe). A non-significant diagnostic does not prove normality/equal variances; a significant diagnostic does not license replacing the primary test with whichever alternative has the smaller p-value. State the impact on the fixed primary result and interpret any prespecified sensitivity analysis as sensitivity evidence.

Expected counts below 5 trigger a chi-square warning. Fisher exact is not silently substituted. For multiple groups, do not put three groups into a two-sample t-test; use a declared omnibus method and separately planned pairwise analyses if asked.

## 8. Multiplicity

Each analysis may name a `family`; `multiplicity.families` maps that family to one method:

- `holm`: family-wise error control, monotone step-down adjusted p-values;
- `bonferroni`: `min(1, m*p)`;
- `benjamini_hochberg`: monotone BH adjusted p-values for FDR interpretation;
- `none`: explicit no adjustment, with rationale.

Only valid numeric p-values in the family enter `m`; not-estimable tests remain visible with adjusted p null. `decision_p_value` uses adjusted p when available. All current effect/mean CIs are **unadjusted** unless explicitly described otherwise; do not claim agreement between an unadjusted CI and a Holm/BH/Bonferroni decision. Report raw p, adjusted p, method, family size and CI side by side. The synthetic family is only an interface demonstration, not a universal recommendation to combine primary and sensitivity tests.

## 9. Figures

- `histogram`: numeric `variable`, optional `group`; inspect shape, not just mean/SD.
- `boxplot`: numeric `variable` and categorical `group`; shows distribution summaries and fliers.
- `scatter`: numeric `x`, `y`; use for correlation/linearity inspection.
- `categorical_bar`: counts for categorical `variable`, optional `group`; not a mean-only bar chart.
- `qq`: numeric `variable`, optional `group`; normality diagnostic.

PNG files are generated at runtime from the cleaned population and hashed. No prepared PNG is included in the text-only submission. Missingness can make figure n differ across variables.

## 10. Canonical result and original contract

Canonical keys are:

```text
case_id, skill_version, status, summary, design, data_dictionary, source,
quality, cleaning, descriptive_statistics, analysis_results, figures,
artifacts, sources, hashes, logs, uncertainty, warnings, change_records,
runtime, errors
```

`output_contract_mapping` uses JSON pointers such as `/analysis_results`, `/quality`, `/hashes`, `/logs`, and `/uncertainty`. The runner also recognises common field aliases. It always takes `case_id` from the case. An unmapped original contract field is a pre-computation validation error. If a run itself fails, the failure writer retains any unmappable field with an explicit `not_completed` object rather than silently dropping it.

Status is `complete`, `partial`, or `failed`; individual analyses can be `ok` or `not_estimable`. Logs and uncertainty are required evidence, not optional prose. Returned non-finite scientific values are converted to JSON null and must not be quoted as numbers.

## 11. Dependencies, installation and reproducibility

Full execution declares Python >=3.10, numpy>=1.24, scipy>=1.10, pandas>=2.0 and matplotlib>=3.7 (`requirements.txt`). Provision them in the target runtime using its approved environment process, for example `python -m pip install -r requirements.txt` in an isolated environment when installation is permitted. The submission itself never invokes pip, downloads packages or changes the environment. Source inspection, plan validation and dependency checks use the standard library and remain available without the scientific stack.

The runtime records actual Python/platform/package versions, not fabricated ones. Random procedures are seeded. Absolute artifact paths make a specific run inspectable; source/plan/code hashes and copied execution resources make numerical reproduction possible on a compatible runtime.

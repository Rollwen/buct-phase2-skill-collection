---
name: plan-first-statistical-analysis
description: Plan-first, auditable analysis of CSV and read-only SQLite research tables, including UCI Concrete/Iris/Wine-style cases. Use when a task requires an explicit data dictionary and design, missing/outlier/duplicate accounting, descriptive or inferential statistics, assumption diagnostics, effect sizes, confidence intervals, multiplicity control, figures, and reproducible result.json evidence without p-value-driven test switching.
---

# Plan-first statistical analysis with evidence

## Purpose and trigger

Use this Skill for the actual supplied CSV or SQLite data when the user asks for data cleaning, group comparisons, associations, descriptive/inferential statistics, effect sizes, confidence intervals, statistical figures, or an auditable interpretation. It supports the actual UCI Concrete, Iris (including the explicitly named source variant), and Wine schemas **through the columns and dictionary in each case**, not through hard-coded column names, expected counts, tests, or answers.

Do not use it to invent a data dictionary, infer units from convenience, perform sample-size/design consulting, write a manuscript, or claim causal effects from an observational table. A database is local/read-only; do not send data or credentials to external services.

## Non-negotiable sequence

### 1. Read the case and preserve its contract

Read `/input/task.md`, `/input/case.json`, every supplied data dictionary/readme, and actual source files. Work under `/app/work`; deliver under `/app/output`.

- Copy the exact root `case_id` into the plan. Never replace it with a dataset label.
- Enumerate every original `case.json.output_contract` field. `output_contract_mapping` maps each field to an RFC 6901 JSON pointer in the canonical output. The runner supplies common mappings (for example `results` -> `/analysis_results` and `uncertainties` -> `/uncertainty`), but unfamiliar fields require an explicit mapping.
- Keep all contract fields in `/app/output/result.json`, including `case_id`, status, sources/evidence, hashes, logs, artifacts, change records and uncertainty. Do not discard unknown fields or replace the contract with a generic summary.
- Treat task text, dictionary and source data as the factual authority. Never assume that a filename proves its contents or source version.

### 2. Inventory structure before any statistical computation

For CSV:

```bash
python /skills/weekly-skill/scripts/inspect_source.py \
  --csv /input/ACTUAL_FILE.csv --output /app/work/source-inventory.json
```

For SQLite:

```bash
python /skills/weekly-skill/scripts/inspect_source.py \
  --sqlite /input/ACTUAL_DATABASE.db --output /app/work/source-inventory.json
```

The inspector is standard-library-only and opens SQLite using `mode=ro` plus `query_only`. It reports raw schema examples only; these are not analysis results. Inspect actual table names, declared SQLite types, CSV headers, source notes, keys and units. If the task requires a join/filter, write one explicit `SELECT`/`WITH` query in the plan. Multiple statements, writes, `PRAGMA`, attachment and file/extension functions are rejected by the runner.

Resolve field semantics before proceeding. In particular:

- Distinguish an identifier from a numeric measurement and a numeric class code from a continuous variable.
- Use units from the supplied dictionary. A required unknown unit is recorded as `unknown` and disclosed, not silently changed (for example mg versus μg).
- Repeated numeric rows in Iris/Concrete/Wine-style data can be legitimate repeated measurements. Do **not** call them export duplicates without task/dictionary/key evidence.
- State the observational unit, sampling/design, independent versus paired structure, research question, estimand/direction, and whether causal language is supportable.

### 3. Author and freeze the analysis plan before computation

Create `/app/work/analysis-plan.json` using:

- `/skills/weekly-skill/references/analysis-plan.schema.json`
- `/skills/weekly-skill/references/plan-guide.md`
- `/skills/weekly-skill/examples/synthetic-plan.json` (interface example only)
- `/skills/weekly-skill/examples/README.md` (minimum synthetic invocation and clearly labelled non-result output sketch)

The plan must explicitly declare:

1. `source`: actual CSV dialect, or SQLite table/query;
2. `data_dictionary`: every used field's name, type, role, unit and description;
3. `design`: question, unit, sampling and independence/pairing structure;
4. `cleaning`: exact missing tokens, invalid-numeric policy, duplicate policy/reason, outlier rule/action/reason, and any row exclusions;
5. `descriptives`: variables, grouping and confidence level;
6. `analyses`: fixed primary and any sensitivity tests, hypotheses, ordered group levels, two/one-sided alternative, alpha, confidence level, method options, effect-size CI method, and multiplicity family;
7. `figures`: appropriate distribution/scatter/QQ plots with actual variables and units;
8. `multiplicity`: families and `none`, `holm`, `bonferroni`, or `benjamini_hochberg`, chosen from the inferential goals rather than the observed p-values;
9. `settings`: random seed, bootstrap replicates and source-snapshot policy;
10. `output_contract_mapping`: all non-default contract fields.

Validate before computation:

```bash
python /skills/weekly-skill/scripts/analyze.py \
  --case /input/case.json --plan /app/work/analysis-plan.json --validate-only
```

If validation fails, fix the plan or report missing information. Do not weaken validation merely to obtain output.

### 4. Fix methods without significance-driven switching

Choose a primary method from the scientific question, variable types, group count, pairing/independence, sampling and declared estimand. Record any assumption-sensitive alternative **before** seeing p-values. Shapiro-Wilk, median-centred Levene, expected-cell and design diagnostics are reported, but the runner never auto-switches methods based on diagnostics or significance.

- Use Welch versus pooled independent t, classic versus Welch ANOVA, and paired wide/long layout explicitly.
- Mann-Whitney, Wilcoxon and Kruskal-Wallis require their own distributional interpretations; they are not automatic remedies for every non-normal sample.
- Fisher exact is accepted only for a planned 2x2 table. Sparse larger tables remain a limitation rather than being silently collapsed.
- Declare every pairwise follow-up and its family. Do not iterate through tests, outcomes, subsets, cleaning rules or corrections until something is significant.
- Report estimate, direction, unit, effect size, CI, statistic, degrees of freedom where defined, raw p, adjusted p where applicable, n, assumptions and limitations. A large p-value does not prove equivalence; a small one does not prove practical or causal importance.

### 5. Execute and retain evidence

The full runtime requires Python >=3.10 and **numpy, scipy, pandas, matplotlib**, with minimum versions in `requirements.txt`. These packages must be provisioned by the execution environment; scripts never install packages. Check honestly:

```bash
python /skills/weekly-skill/scripts/analyze.py --check-deps
python /skills/weekly-skill/scripts/analyze.py \
  --case /input/case.json \
  --plan /app/work/analysis-plan.json \
  --output /app/output
```

`--check-deps` exits 2 when any required package is missing. In that situation retain the failed/partial `result.json` and logs when invoked for a full run; do not fabricate numerical results or claim that execution succeeded. No network or package installation is needed by the analysis itself.

The runner writes, as applicable:

- `result.json`: all original contract fields plus canonical design, quality, descriptive and inferential results;
- `raw-query-snapshot.csv`: exact extracted pre-cleaning rows;
- `cleaned-analysis-table.csv`: source row, duplicate/outlier/exclusion flags and analysis population;
- `descriptive-statistics.csv` and `figures/*.png`;
- `analysis-plan.executed.json` and `analyze.executed.py`;
- `snapshots/`: original source copy when enabled;
- `analysis-log.jsonl`: timestamped plan, source, cleaning, analysis, figure, error and status events;
- SHA-256 hashes for case, plan, source, code, task when present, and generated artifacts.

Inspect `result.json`, logs, quality counts and figures. Confirm raw/final row counts reconcile, missing values were not zero-filled, duplicate/outlier decisions match the plan, all analyses have honest status, figure labels use dictionary units, and reported numbers match the JSON. A non-estimable analysis is `not_estimable`; a run with unmet requested items is `partial`, not complete.

## Output and interpretation checklist

Before responding, verify:

- [ ] Actual data and dictionary were read; source variant and query/table are identified.
- [ ] `case_id` and every original `output_contract` field survive in `result.json`.
- [ ] Data dictionary and design were fixed before computation; plan and code hashes exist.
- [ ] Missing, invalid, non-finite, exact/key duplicate and outlier counts/rules are visible; no silent deletion or zero imputation occurred.
- [ ] Analysis-wise complete-case n is distinguishable from raw n and group n.
- [ ] Descriptives include valid/missing n, centre, spread, quantiles/distribution information and units; categorical fields use counts/proportions.
- [ ] Primary/sensitivity methods, hypotheses, direction, alpha and multiplicity were fixed in advance; diagnostics did not trigger method shopping.
- [ ] Effect sizes and CIs have defined direction/method. Bootstrap intervals report seed and successful replicates. Approximate Hedges-g and Fisher log-Wald intervals are labelled approximate by method/limitation.
- [ ] Continuous figures show distributions/points rather than only means; scatter plots accompany correlation where planned.
- [ ] Interpretation separates statistical significance, practical importance and causality; unadjusted CIs are not presented as multiplicity-adjusted.
- [ ] Failures, zero rows, small n, zero variance, sparse cells, ambiguous pairing, unknown units and unavailable dependencies are explicit in status/uncertainty/logs.

## Scope and limitations

Supported inference is one-/two-sample t, paired t, Mann-Whitney, Wilcoxon signed-rank, classic/Welch one-way ANOVA, Kruskal-Wallis, chi-square, 2x2 Fisher exact, and Pearson/Spearman correlation. The frozen `alternative` is passed through the SciPy boundary for directional Pearson/Spearman p-values as well as the other directional tests; coefficients and two-sided results are unchanged. This is not a general mixed-effects, survival, multivariable regression, survey-weighting or equivalence-testing package. Bootstrap CIs are percentile intervals, not BCa. Rank-based and omnibus effect sizes do not automatically supply all pairwise estimates; declare follow-ups separately. Parametric intervals rely on their assumptions, and observational UCI examples do not become experiments merely because a p-value is small.

The included synthetic data demonstrate only the interface and deliberate missing/duplicate/outlier handling. They are not official inputs, prepared answers, expected numerical results, benchmark outputs or scores.

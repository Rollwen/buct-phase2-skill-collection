# Plan guide: auditable CSV/SQLite visualization

`viz_engine.py` executes an explicit JSON plan. It does **not** guess units, infer a scientific question, invent predictions, impute missing values, remove outliers, or silently keep only the most frequent groups. The analyst/Agent must read the supplied task, data dictionary, and actual source first.

## 1. Commands and runtime

No installation step is needed when Python, NumPy, Matplotlib, and Pillow are already available. The engine uses the noninteractive Matplotlib Agg backend and SQLite from the Python standard library.

```bash
# Save the original contract with an honest partial before analysis.
python /skills/weekly-skill/viz_engine.py init-result \
  --case /input/case.json --output /app/output

# Read-only discovery of CSV headers and SQLite table schemas.
python /skills/weekly-skill/viz_engine.py inspect \
  --input-dir /input --output /app/work/inspection.json

# Execute a hand-reviewed, case-specific plan.
python /skills/weekly-skill/viz_engine.py run \
  --case /input/case.json --task /input/task.md \
  --plan /app/work/plan.json --output /app/output

# Independently recompute all manifest and per-figure SHA-256 hashes.
python /skills/weekly-skill/viz_engine.py verify --output /app/output
```

Exit codes: `0` complete (all requested figures generated and automatically preflighted), `2` fatal input/source/plan failure, `3` partial (at least one figure succeeded and at least one failed), `4` hash verification mismatch. A `complete` execution is **not** human visual or scientific approval.

The synthetic example can be run from its directory with the same `run` command; see `examples/README.md`.

## 2. Source contract

CSV:

```json
"source": {
  "kind": "csv",
  "path": "${case_dir}/data.csv",
  "csv": {"encoding": "utf-8-sig", "delimiter": ","}
}
```

SQLite, with a reviewed read-only query:

```json
"source": {
  "kind": "sqlite",
  "path": "${case_dir}/research.sqlite",
  "query": "SELECT sample_id, age_day, strength_mpa FROM concrete"
}
```

A simple `table` name can replace `query`. SQLite is opened with `mode=ro`; only one `SELECT`/`WITH` statement is accepted and a SQLite authorizer denies operations other than read/select/function. Query text and source-database hash are retained. Do not use SQL aggregation merely to hide row-level exclusions: return the rows needed for auditing unless the task explicitly requests SQL summaries.

Paths may be absolute or relative to the plan. `${plan_dir}`, `${case_dir}`, and `${output_dir}` are supported. CSV headers must be nonempty and unique; malformed row widths fail rather than being padded. The original CSV/database is hashed, and the unmodified extracted rows are saved as `source_snapshot.csv`.

## 3. Explicit fields and units

Every plotted source column needs an entry under `fields`; names are case-sensitive exact source/query names:

```json
"fields": {
  "age_day": {"role": "continuous", "label": "Age", "unit": "day"},
  "strength_mpa": {"role": "continuous", "label": "Compressive strength", "unit": "MPa"},
  "species": {
    "role": "categorical", "label": "Species", "unit": "unitless",
    "category_order": ["Iris-setosa", "Iris-versicolor", "Iris-virginica"]
  },
  "sample_id": {"role": "identifier", "label": "Sample", "unit": "unitless"},
  "measured_at": {"role": "datetime", "label": "Measurement time", "unit": "ISO 8601 timestamp"}
}
```

Roles are `continuous`, `integer`, `categorical`, `datetime`, or `identifier`. `unit` is mandatory; use `unitless` only when that is known, not when the dictionary is missing. Datetimes must be ISO 8601. `category_order`, when present, must exactly cover all observed categories after missing-category handling. It is required for categorical x in a line chart because unordered labels must not acquire an accidental order.

### Fixed-dataset suitability without assuming the official answer

- **UCI Concrete:** when confirmed by the supplied dictionary, mixture components are commonly in `kg/m^3`, age in `day`, and compressive strength in `MPa`. Use scatter/correlation for specimen-level relationships; use parity only if observed and predicted strength columns or a real prediction table are actually supplied. Do not draw lines through unrelated specimens merely because age is numeric.
- **UCI Iris (including the explicitly attributed bezdek variant):** use exact species labels from the source, not normalized guesses. Measurements are commonly in `cm`, but verify the provided dictionary. Scatter and grouped box/violin/histogram views are practical; species is categorical, not continuous.
- **UCI Wine:** cultivar/class is categorical. Chemical features have heterogeneous units and some are ratios or indices; copy units only from the supplied dictionary and otherwise report that units are unavailable rather than inventing them. Use correlation, scatter, box/violin, or histogram views; avoid putting incompatible raw units on one y-axis.

These are selection safeguards, not prepared official-case plans. The actual case text determines the requested comparison and outputs.

## 4. Required cleaning policy

```json
"cleaning": {
  "missing_tokens": ["", "NA", "N/A", "null", "None", "NaN"],
  "numeric_missing": "exclude_per_plot",
  "categorical_missing": "explicit_missing_category",
  "duplicates": {"action": "drop", "subset": []},
  "outliers": "flag_iqr"
}
```

- Missing tokens are trimmed and matched case-insensitively. Original values remain in `source_snapshot.csv`.
- Numeric missing, unparseable values, and nonfinite values are counted by field. Rows are excluded only when one of that plot's required numeric fields is unavailable. No mean/median/zero/model imputation exists.
- Categorical missing can instead be `exclude_per_plot`. `explicit_missing_category` displays `(missing)`; it is a label, not an inferred category.
- Duplicate `action` is mandatory: `error` stops, `keep` retains and reports, `drop` removes later duplicates and reports source rows. `subset: []` means all source columns; a nonempty list explicitly defines record identity. Deduplication occurs before typing/plotting.
- Outliers are `keep` or `flag_iqr`. IQR flags use `Q1 - 1.5*IQR` and `Q3 + 1.5*IQR`; neither policy deletes observations. Investigate scientifically before any manual exclusion, and record that separate decision.
- `quality.json`, per-figure `excluded_examples`, `data_clean.csv`, and `change_records` expose the consequences. Invalid parsing is not relabeled as a true zero.

## 5. Figure selection and encoding

Common figure keys: `id`, `type`, `title`, optional `x`, `y`, `group`, `x_scale`, `y_scale`, and per-figure export overrides. IDs must be unique filesystem-safe identifiers. Scales default to `linear`.

| Type | Required mapping | Appropriate use and implemented safeguards |
|---|---|---|
| `scatter` | numeric x,y; optional categorical group | Two continuous variables. Position encodes values; color is redundant with marker shape. No causal claim. |
| `line` | ordered numeric/datetime x, numeric y; optional group | Trends with a meaningful order. Repeated x within a series requires explicit `aggregate`. Categorical x requires explicit `category_order`. |
| `bar` | categorical x; numeric y + `aggregate`, or x alone for count | Category totals/counts/means with zero baseline. Log bars are rejected. Grouped bars use color + hatch; use box/violin when distribution matters. |
| `box` | categorical x, numeric y | Median/Q1/Q3 and spread. Whiskers are observations within 1.5*IQR; farther points remain visible. Category n is printed. |
| `violin` | categorical x, numeric y | Distribution shape for n≥2 and nonconstant values in every category. Median and Q1–Q3 are overlaid; density does not encode n. |
| `hist` | numeric x; optional categorical group | Distribution with common bin edges across groups. `bins` is `fd` or integer 5–100; optional `density`. Grouped histograms are outlined, not opaque stacked bars. |
| `parity` | numeric observed x, predicted y; optional group | Prediction diagnostics with equal limits/aspect and 1:1 line. Units and axis scales must match unless a deliberate unit mismatch override is documented. MAE/RMSE/bias/R2 are computed. |
| `correlation` | `fields`: at least two numeric fields | Pearson or Spearman matrix. Pairwise complete n, minimum n=3, fixed color range [-1,1]. Constant/insufficient pairs are undefined, never zero. Cell annotations switch between black and white from actual background luminance, targeting at least 4.5:1 contrast. |

`group` accepts only categorical/identifier fields. The default maximum is 8; exceeding `max_groups` fails instead of applying top-k. Use a new explicit plan/faceting workflow or narrow the scientific question. The Okabe–Ito palette is paired with shapes, line styles, or hatches for grayscale/color-vision redundancy. This engineering choice is not a substitute for a human color-vision simulation or print review.

### Aggregation and error definitions

`aggregate`: `mean`, `median`, `sum`, or `count`. `error`: `none`, `sd`, `se`, or `ci95_normal`.

- Sample SD: `sqrt(sum((x_i - mean)^2)/(n-1))`.
- SE of mean: `SD/sqrt(n)`.
- Normal-approximation 95% CI: `mean ± 1.96*SE`; it is **not** an exact small-sample Student-t interval.
- SD/SE/CI require mean aggregation and at least two observations in every displayed cell. Median/sum/count error bars are rejected rather than given an ambiguous meaning.
- Error bars describe spread/uncertainty of the displayed sample summary; they do not establish significance, independence, or repeated-measures structure. No significance stars are fabricated.

### Axis and transformation rules

- `x_scale`/`y_scale`: `linear` or `log`. Log axes require every otherwise plottable value on that field to be strictly positive; zero/negative values fail and are never clipped or silently dropped.
- Bars always have a linear value axis and zero baseline. Histogram y-log is rejected because empty bins make log counts undefined.
- Log histograms use equal-width bins in log10 space and record the actual edges.
- Parity uses common limits/aspect and the same scale on both axes. `R2 = 1 - SSE/sum((observed-mean(observed))^2)` can be negative and is undefined for constant observed values; `bias = mean(predicted-observed)`.
- Different raw units must not share an axis just because their ranges look similar. Standardization or conversion must be an explicit, auditable upstream analysis, not an undocumented plotting trick.

## 6. Export, captions, and evidence

Defaults: 3.5 × 2.8 inches, 300 dpi, 8.5 pt; minimum accepted values are 2.5 × 2.0 inches, 300 dpi, and 8 pt. Use 7.1 inches for a double-column figure or a matrix with long labels. `font` must be installed; glyph coverage is checked. SVG retains live text, so the same font is needed on the viewing system. Missing glyph coverage fails instead of emitting tofu.

Each successful figure produces:

- `figures/<id>.png` and `figures/<id>.svg`;
- `plot_data/<id>.csv` with source row locators and plotted values;
- applicable summary/bin/correlation CSVs under `statistics/`;
- an independent caption in `captions/<id>.txt` and `captions.md`;
- PNG integrity/dimensions/DPI checks, SVG root/drawing/live-text checks, and real SHA-256 hashes;
- mappings, scales, groups, row counts, exclusion reasons, statistical definitions, and uncertainty in `result.json`.

`source_evidence.json`, `source_snapshot.csv`, `quality.json`, `data_clean.csv`, `plan_resolved.json`, `logs/run.jsonl`, and `manifest.json` complete the audit trail. `result.json` retains original `case_id`, embeds the original `output_contract`, populates matching declared fields, and lists any unmapped contract fields under `provenance`. The Agent must review those unmapped fields and supply genuine case-specific content when required; `null` is not evidence of completion.

## 7. Limitations and honest partial results

- No official cases, answers, whiteboards, scores, credentials, or pretrained data are bundled. `examples/` contains only deterministic synthetic data.
- Automated preflight cannot verify aesthetics, overlap in every viewer, scientific validity, font appearance on another machine, or print grayscale quality. Human visual review is explicitly `not_performed` unless separately conducted and documented.
- The engine does not infer experimental design, fit models, impute, perform significance tests, correct multiple comparisons, or calculate exact t/bootstrap intervals.
- Faceting, continuous color scales, dual axes, geographic scale bars, huge-category plots, and exact journal-specific font embedding workflows are outside this minimal engine. SVG is the vector deliverable; PDF is not generated.
- Single-panel figures need no panel letters. Multi-panel compositions require a separate reviewed composition step and corresponding panel captions.
- If any requested figure fails, keep successful outputs and read `errors`/logs; status is `partial`. Do not relabel partial output as complete or substitute a fabricated placeholder.

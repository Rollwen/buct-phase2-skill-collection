---
name: research-data-visualization
description: Plan-driven, reproducible scientific visualization from CSV or SQLite. Use when a task asks to clean tabular research data, query SQLite, choose appropriate scatter/line/bar/box/violin/histogram/parity/correlation views, define units/groups/error bars, export publication-ready PNG and SVG, or preserve auditable source-to-figure evidence. Particularly suited to explicit UCI Concrete/Iris/Wine tables without guessing fields or units.
---

# Research Data Visualization

Produce real figures **and** a reproducible calculation trail. A polished picture without explicit mappings, units, row accounting, captions, and hashes is incomplete.

## Non-negotiable rules

1. Read the actual `/input/case.json`, `/input/task.md`, data dictionary, constraints, and source files. Do not infer contents from a dataset label, use bundled examples as official data, or fabricate missing values, predictions, units, software state, significance, scores, or reviews.
2. Preserve the original `case_id` and every original `output_contract` field in `/app/output/result.json`. Include honest `status`, sources, uncertainty, and change records. Review `provenance.unmapped_contract_fields`; fill required fields with genuine results rather than leaving a false success claim.
3. Work in `/app/work`; put final results and editable/re-runnable artifacts in `/app/output`. Do not modify `/input`.
4. Never silently impute, clip log values, deduplicate, remove outliers, truncate categories, relabel units, or treat correlation as causation. The engine deliberately rejects these shortcuts.
5. Automated export/preflight success is not visual or scientific approval. State `visual_review.status = not_performed` unless a real review was separately performed and documented. Partial output must identify exactly what failed.

## Resources

- `viz_engine.py`: executable inspection, early-partial initialization, plan runner, and independent hash verifier.
- `PLAN_GUIDE.md`: full plan schema, figure-selection rules, formulas, export contract, UCI-specific safeguards, and limitations. **Read it before writing a plan.**
- `examples/`: deterministic synthetic data, case-contract example, eight-figure plan, and reproduction instructions. These are interface examples only, never official answers.

Runtime dependencies already available in the target environment: Python 3, NumPy, Matplotlib, Pillow, and SQLite via Python stdlib. Do not install packages. Fonts must already exist; the engine checks glyph coverage and fails rather than knowingly emitting missing characters.

## Required workflow

### 1. Establish the contract and save an honest partial

Read case/task text and identify the requested scientific comparison, required outputs, and original output fields. Then create an early result:

```bash
python /skills/weekly-skill/viz_engine.py init-result \
  --case /input/case.json --output /app/output \
  --reason "Source and data-dictionary inspection in progress; no figures generated yet."
```

Discover available tables without changing them:

```bash
python /skills/weekly-skill/viz_engine.py inspect \
  --input-dir /input --output /app/work/inspection.json
```

Read `inspection.json` and the supplied documentation. For SQLite, inspect the relevant table/query and preserve the exact SQL. For CSV, verify exact headers, encoding/delimiter, and source variant. If materials or semantics are missing, distinguish that from a query failure or an uninterpretable result.

### 2. Write a case-specific plan

Create `/app/work/plan.json` following `PLAN_GUIDE.md` and the synthetic `examples/plan.json` structure. At minimum specify:

- one actual CSV or read-only SQLite source;
- every plotted field with exact source name, role, display label, and dictionary-backed unit (`unitless` only when appropriate);
- explicit missing tokens, per-plot missing policy, duplicate identity/action, and outlier keep/flag policy;
- only figures needed to answer the task, with meaningful ordered x and categorical groups;
- export dimensions, dpi ≥300, font ≥8 pt, and an installed font covering all text.

Choose the visual encoding from the data and question, not from a fixed gallery:

- numeric relationship: scatter; observed/predicted diagnostics: parity;
- meaningful ordered trend: line, with explicit handling of repeated x;
- category count/sum/mean: zero-baseline bar; category distribution: box or violin;
- numeric distribution: histogram with recorded common bins;
- multivariable numeric association: pairwise-n correlation matrix.

Use no line through unordered specimens, no log bar chart, no dual-axis shortcut for incompatible units, and no pie/area encoding for precise category comparison. Limit groups to the redundant color/marker/line/hatch capacity; do not silently top-k.

For Concrete/Iris/Wine, verify the provided source dictionary and variant. Do not invent a prediction column for parity, normalize species/class names by assumption, or assign Wine chemical units from memory. A line chart is inappropriate for unrelated Concrete specimens merely because age is numeric.

### 3. Execute and preserve evidence

```bash
python /skills/weekly-skill/viz_engine.py run \
  --case /input/case.json --task /input/task.md \
  --plan /app/work/plan.json --output /app/output
```

The runner writes successful outputs incrementally and continues after figure-specific failures. It returns `0` for complete, `3` for partial, and `2` for fatal failure. Do not hide a nonzero status. If a plan is wrong, correct only the evidence-backed mapping/selection and rerun with a documented reason; never bypass a log-axis, group-count, duplicate, missing-data, or unit safeguard just to obtain an image.

Review at least `result.json`, `quality.json`, per-figure row counts, statistics, captions, and failures. Confirm that reported values come from the corresponding plot-data/statistics CSVs. Keep `source_snapshot.csv`, `data_clean.csv`, `source_evidence.json`, `plan_resolved.json`, `logs/run.jsonl`, `captions.md`, and all figure files.

### 4. Verify real outputs

```bash
python /skills/weekly-skill/viz_engine.py verify --output /app/output
```

Require no hash mismatches. PNG preflight checks decoding, pixel dimensions, and DPI metadata; SVG checks XML/drawing content and live text. Every figure must have PNG + SVG, source-row plot data, an independent caption with units/error definitions/n, and actual SHA-256 values. `manifest.json` covers the final result and logs. Verify is exit `4` on mismatch.

Optionally open the PNGs for a genuine separate visual review; if this is not actually done, do not claim it. Even after viewing, distinguish a quick visual check from domain/statistical validation.

### 5. Return the structured result

Ensure `/app/output/result.json` contains:

- original `case_id` and embedded original `output_contract`, plus every declared output field;
- `status`: `complete`, `partial`, or `failed` as actually observed;
- main figure/analysis results and source/query locators;
- quality rules, per-plot exclusions, duplicate/outlier decisions, formulas, captions, and real hashes;
- errors, uncertainty, change records, runtime/dependency versions, and visual-review status.

A complete run means all **requested plan figures** passed automated execution/preflight only. If any required task output could not be produced, downgrade to partial and explain the missing item in the final response. Do not create placeholder figures or convert missing evidence into zero.

## Output map

```text
/app/output/
  result.json                 original contract + structured status/results
  manifest.json               final SHA-256 and byte counts
  source_evidence.json        source path, hash, SQL/CSV details
  source_snapshot.csv         unmodified extracted rows
  data_clean.csv              typed rows after declared duplicate handling
  quality.json                missing/invalid/duplicate/outlier accounting
  plan_resolved.json          executable plan and resolved source hash
  captions.md                 standalone generated captions
  captions/<figure>.txt
  figures/<figure>.png        ≥300 dpi raster
  figures/<figure>.svg        vector with live text
  plot_data/<figure>.csv      source-row-to-mark evidence
  statistics/<figure>_*.csv   summaries/bins/correlations when applicable
  logs/run.jsonl              execution and failure events
```

## Boundaries

This Skill does not fit models, infer experimental design, impute, perform significance tests, calculate exact Student-t/bootstrap intervals, or prove causal/scientific conclusions. It does not provide automatic faceting, continuous colorbars for scatter, dual axes, geographic scale bars, journal-specific PDF font embedding, or official-case answers. `ci95_normal` is explicitly a normal approximation. SVG is the vector output; no PDF is generated. Human readability at the final journal size still requires actual review.

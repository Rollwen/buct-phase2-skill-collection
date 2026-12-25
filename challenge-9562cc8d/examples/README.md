# Synthetic interface example (not an official case)

This example uses 60 deterministic synthetic observations, one deliberate blank response, and one deliberate exact duplicate. It is not UCI data and contains no official answer. `make_synthetic.py` uses NumPy's fixed-seed generator to recreate `synthetic.csv`; the CSV is included so generation is optional.

From the installed Skill directory:

```bash
python /skills/weekly-skill/viz_engine.py run \
  --plan /skills/weekly-skill/examples/plan.json \
  --case /skills/weekly-skill/examples/case.example.json \
  --output /app/work/synthetic-output

python /skills/weekly-skill/viz_engine.py verify \
  --output /app/work/synthetic-output
```

Expected execution behavior (an interface expectation, not a benchmark score): eight figures (`scatter`, `line`, `bar`, `box`, `violin`, `hist`, `parity`, `correlation`) succeed; 61 raw rows become 60 after the explicitly declared exact-duplicate drop. Scatter and other response-using plots report 59 plotted rows and one per-plot missing-response exclusion. The correlation matrix uses pairwise complete n, so dose/predicted pairs retain n=60 while response-involving pairs have n=59. Every successful figure has PNG, SVG, plot data, caption, and real hashes. `result.json` has `case_id = synthetic-public-interface-v1`, all fields declared by `case.example.json`, and `visual_review.status = not_performed`.

The plan's error bars demonstrate SE and a normal-approximation 95% CI. These formulas and the synthetic random values are not scientific evidence. No official input, whiteboard, score, or human visual approval is included.

# Minimal synthetic example

This example is **illustrative only**. It is not an organizer-provided case, a prepared answer, a benchmark result, or evidence that the Skill achieved a score.

## Example input

Suppose `/input` contains:

```text
case.json
task.md
paper.pdf
template.pptx
```

`case.json` contains `{"case_id":"synthetic-demo-001","output_contract":{"fields":["presentation","evidence_map","rendered_preview","status","sources","uncertainty"]}}`. `task.md` requests a two-slide journal-club deck for an interdisciplinary audience, using the supplied template and requiring PDF/PNG previews.

Run:

```bash
python3 /skills/weekly-skill/scripts/bootstrap.py --input /input --work /app/work --output /app/output
```

Read the actual paper and create a source ledger. If useful, run `python3 /skills/weekly-skill/scripts/source_extract.py --source /input/paper.pdf --pages 1 --out /app/work/source_pages --record /app/work/source_extract_record.json` and inspect the actual page PNG before selecting evidence. Copy `assets/slide_plan.example.json` to `/app/work/slide_plan.json`, replace its synthetic text with verified source claims, set `case_id` to `synthetic-demo-001`, and set `template_path` to `template.pptx`. Then run the validation, build, render, and final validation commands shown in `SKILL.md`. Rendering creates an unchecked hash-bound visual-review scaffold; inspect every real PNG and fill it honestly before requesting `complete`. Common null contract fields are populated from actual current artifacts, while custom fields remain the Agent's responsibility.

## Example plan fragment

```json
{
  "id": "S02",
  "title": "Synthetic example: one claim",
  "claim": "ILLUSTRATIVE TEXT — replace with a source-supported claim",
  "blocks": [
    {"type":"bullets","items":[{"text":"ILLUSTRATIVE TEXT — not a scientific result","level":0,"evidence_ids":["E01"]}]}
  ],
  "evidence": [
    {"id":"E01","source_path":"paper.pdf","pdf_page":1,"section":"Synthetic example only","object":"Not a real figure","quote":"","supports":"Demonstrates the interface only","source_role":"context","evidence_type":"quotation","uncertainty":"Synthetic placeholder; do not use in an actual deck"}
  ],
  "notes": {
    "purpose":"Show the required structure.",
    "talk_track":"Replace this synthetic sentence with interpretation of the actual evidence.",
    "transition":"Move to the next verified claim.",
    "emphasis":[],
    "qa":[]
  }
}
```

## Illustrative output structure

```text
/app/output/
  result.json
  presentation.pptx
  slide_plan.json
  slide_diff.json
  version_record.json
  evidence_map.json
  evidence_map.md
  speaker_notes.md
  build_record.json
  render_record.json
  run_record.json
  validation.json
  rendered/
    presentation.pdf
    slide-1.png
    slide-2.png
```

The structure illustrates the interface. `slide_diff.json` compares actual before/after slide objects; `version_record.json` binds the current hashes. A second illustrative build would archive `v1` under `versions/v1/`, but this example does not claim that such a run occurred. Real filenames must follow the case's `output_contract`; real status and uncertainty must describe the actual run. If rendering is unavailable, the PDF/PNG entries are absent and `result.json` reports `partial` with the renderer error rather than a fabricated preview.

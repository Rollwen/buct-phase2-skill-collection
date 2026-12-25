---
name: paper-to-academic-ppt
description: Convert research papers or scientific materials into editable, template-conformant academic slide decks with claim-led slide structure, page-level evidence mapping, distinct speaker notes, real rendered previews, per-slide diffs, and restorable version records. Use for paper-to-PPT, research-talk, journal-club, thesis-progress, conference-presentation, or adaptation of an existing scientific deck when source traceability and reviewable iteration matter. Do not use for general copywriting, paper writing or polishing, standalone scientific illustration, or decorative slide redesign without a research source.
---

# Paper to editable academic presentation

## Responsibility and non-goals

Turn the supplied research source into a presentation whose scientific claims can be checked page by page. Preserve the supplied template or starting deck, make text and layout objects editable, write notes that add explanation rather than repeat the slide, and inspect an actual export.

Do not invent a stronger paper conclusion, create new scientific results, beautify scientific figures as a substitute for evidence, or treat technical file validity as scientific correctness. The actual `/input/task.md`, `/input/case.json`, and original `output_contract` take precedence over every default here.

## Runtime contract

The evaluator places this Skill at `/skills/weekly-skill`. Inputs are under `/input`; scratch files go under `/app/work`; final artifacts go under `/app/output`. At runtime:

1. Read `/input/case.json` and `/input/task.md` before interpreting filenames or domain labels.
2. Copy `case_id` verbatim. Never synthesize it.
3. Enumerate actual inputs and read `environment/resources.yaml` where present. Do not assume that a resource named in general documentation exists.
4. Determine the explicit mode: `create` from a template, or `adapt` from a required starting deck. Extract audience, language, duration, exact/minimum/maximum slide count, source restrictions, required filenames, and uncertainty rules.
5. Preserve every original `output_contract` field in `/app/output/result.json`, in addition to `case_id`. Use its field names and types; do not replace them with this Skill's generic names.
6. Save an honest partial `result.json` early. Execution is limited to 64 model requests and 900 seconds; avoid repeated repository exploration and rebuild only what failed.
7. Runtime PPTX/PDF/PNG artifacts are expected and allowed. The submitted Skill itself must remain text-only.
8. Use the 900-second budget as phase gates, not as a reason to skip verification: bootstrap/select evidence pages by 120 s; source ledger and claim-led plan by 300 s; validated plan and first complete PPTX by 480 s; actual PDF/PNG rendering by 660 s; inspect every slide and make at most one focused repair pass by 780 s; final contract/status validation by 840 s, leaving 60 s for writing honest limitations. If behind, remove secondary visual/detail work rather than evidence, notes, template preservation, or final validation. Do not enter repeated renderer/dependency retry loops.

## Invoke the pipeline

Resolve paths from the loaded Skill directory, not the process working directory. In the official runtime `$SKILL_DIR` is `/skills/weekly-skill`.

```bash
python3 "$SKILL_DIR/scripts/bootstrap.py" \
  --input /input --work /app/work --output /app/output
```

Read the generated `work/case_brief.json`, `work/input_inventory.json`, `work/environment.json`, and `work/contract.json`. Inspect actual source and template files. Fill `work/result_values.json` as the case's contract requires. The final validator fills common null fields (`presentation`, `evidence_map`, previews, `sources`, `uncertainty`, and similar) only from actual current artifacts and their declared types; custom fields still require explicit values. Retain fields whose value is genuinely unknown and explain them in the final uncertainty/limitations.

Create `work/source_ledger.json` and `work/slide_plan.json` using `references/evidence-and-plan.md` and `assets/slide_plan.example.json`. Then run:

```bash
python3 "$SKILL_DIR/scripts/validate_plan.py" \
  --plan /app/work/slide_plan.json --input /input --work /app/work

python3 "$SKILL_DIR/scripts/build_deck.py" \
  --plan /app/work/slide_plan.json --input /input --work /app/work \
  --output /app/output/presentation.pptx

python3 "$SKILL_DIR/scripts/render_deck.py" \
  --pptx /app/output/presentation.pptx --out /app/output/rendered \
  --record /app/output/render_record.json \
  --review-template /app/work/visual_review.json

python3 "$SKILL_DIR/scripts/validate_output.py" \
  --input /input --work /app/work --output /app/output \
  --plan /app/work/slide_plan.json
```

`build_deck.py` requires `python-pptx` and Pillow only when building; inventory, plan validation, rendering orchestration, and contract checks use the Python standard library. Check the generated environment report before choosing another implementation. If the runtime provides a different documented Office tool, it may be used instead, but the same artifacts and checks remain mandatory. Do not install packages during a timed case unless the task explicitly permits it.

For a complex adaptation that the generic builder cannot represent, use the runtime's available Office library directly, retain the same plan/evidence files, and record the deviation. Never discard source traceability merely to make a layout easier.

## 1. Establish the scientific source ledger

Read the actual paper or materials, not a pre-extracted answer layer. Use available PDF text extraction first and page rendering for verification. For scanned or encrypted PDFs, record the failure and use the provided OCR tool if available; visually check OCR-dependent numbers, symbols, and units.

For the selected evidence pages, create hash-recorded full-page text/PNG inputs in one step (replace the page list with pages actually needed):

```bash
python3 "$SKILL_DIR/scripts/source_extract.py" \
  --source /input/paper.pdf --pages 1,4-6 --out /app/work/source_pages \
  --record /app/work/source_extract_record.json --dpi 150
```

`source_extract.py` uses available PyMuPDF or Poppler and does not install anything. Inspect the actual full-page PNGs before cropping figure/table regions into `/app/work/assets`; these source-page PNGs are not presentation render previews. Empty text on a scanned page is a warning, not a failed image extraction or an invitation to guess text. The record binds every extracted file to the source hash.

For every candidate claim, record in `source_ledger.json`:

- exact source file and SHA-256 from the inventory;
- PDF page and, when different, printed page;
- section, figure/table/equation number, caption or exact supporting sentence;
- whether it is the paper's own result, prior work, a method detail, a limitation, or a schematic;
- the supported claim and any condition, qualifier, or uncertainty.

Use PDF page numbers for machine locators and printed numbers as secondary labels. Do not silently equate them. Verify figure/table numbers against nearby captions and callouts. Distinguish experimental measurements, simulations, derived values, and conceptual schematics. Preserve signs, units, uncertainty intervals, sample sizes, baselines, and conditions. Never promote cited prior work into the paper's own contribution.

If a value is visible only in a figure, cite the figure and visually verify it; do not invent a precise value from pixels. If a claim is an inference, label it as an inference in the plan and notes.

`validate_plan.py` binds cited input files to bootstrap hashes, checks supplied verbatim quotes against cached page-specific UTF-8/PyMuPDF/Poppler text, and warns when consequential decimal/percent/unit, sample-size (`n=…`), or fold-change values are absent from cited text. Spacing around operators/units and `2-fold`/`2 fold` typography is normalized without making units case-insensitive. These checks assist review but do not prove scientific correctness: inspect figure-only values manually, review every warning, and explicitly label derived values/inferences. Extraction unavailability is reported rather than treated as a match.

## 2. Rebuild the narrative before laying out slides

Write a one-sentence central message from the paper's actual question, method, evidence, and limitations. Organize slides around claims, not around the paper's section order.

A typical sequence is title, research problem/gap, approach, two to five evidence slides, limitations/validity, and conclusion. Reorder evidence to answer the audience's questions. Include a dedicated limitations slide when the source reports consequential restrictions. Title and agenda slides still need source or task locators; purely administrative slides may cite the task.

Each slide must have:

- one claim or takeaway, expressed at the strength supported by the evidence;
- concise visible content with no paragraph dumping;
- one or more evidence IDs linking to exact source locators;
- a visual role for each included figure/table: support, explanation, comparison, or context;
- notes with purpose, talk track, emphasis, transition, and likely questions where useful;
- explicit uncertainty when the source is ambiguous or missing.

Fit the required slide count and time. Prefer deleting secondary detail over shrinking text. Keep backup material separate only if the case permits it. Do not add an arbitrary agenda, summary, or acknowledgments slide when it displaces required evidence.

## 3. Extract and reuse evidence visuals safely

Render relevant PDF pages before cropping. Retain the original figure/table and its identifying label; keep axis labels, units, legends, scale bars, and error bars visible. Store extracted images under `/app/work/assets`, not in the submitted Skill.

A source figure used as an image is acceptable evidence, but do not claim that its internal elements are editable. Added titles, annotations, captions, tables, and callouts must remain editable. Do not rasterize a whole slide. If recreating a chart or table, verify every transferred value against the source and record that it was recreated; otherwise crop the original visual.

For a schematic, say `Schematic` in the caption or evidence type. For prior work, identify the cited source. Do not crop away a qualifier that changes interpretation.

## 4. Preserve the template or starting deck

Inspect slide size, master/layout names, placeholder positions, theme fonts/colors, existing notes, footers, and slide numbers. Record the template/starting-deck hash. Use the actual file as the base presentation; never rebuild its theme from a blank deck.

For `create`, instantiate the supplied template and use its named layouts. Remove template example slides only after the base presentation has loaded the master/theme. For `adapt`, retain required existing slides and design elements, make the requested edits, and list kept, changed, added, and removed slides in the change record. Set `source_slide` on every adapted output slide: its 1-based original number preserves identity through reorder/insert/delete, while `0` means a new slide. Omitting it retains legacy positional behavior. `keep_shape_ids` preserves selected existing shapes, `clear_existing: false` retains the other slide shapes while new plan content is applied, and `keep_unchanged: true` preserves visual content. Notes are updated by default; set `update_notes: false` for a genuinely untouched slide (including its existing notes). `update_title: false` preserves a title; identical reused titles and inherited template styling are otherwise left alone unless explicitly overridden. New slides cannot use `keep_unchanged` or `update_notes: false`. The final validator independently recomputes template/master/layout/theme hashes, slide size, per-slide identity, and unchanged-slide diffs rather than trusting the build record.

Do not cover logos, footers, or slide numbers. Keep titles and body text inside placeholders where practical. Do not use automatic font shrinking as the main remedy for overflow. Split dense content, shorten wording, or select an appropriate existing layout. Missing placeholders or an insufficient layout is a recorded constraint, not permission to replace the master.

Every build writes a page-level before/after diff and a new version entry. Before overwriting an existing generated deck, the builder transactionally archives its hash-verified PPTX and plan, plus available records/previews, beneath `/app/output/versions/<version>/`. For rollback, copy the archived `slide_plan.json` to `/app/work/slide_plan.json` and run the builder again against the original inventoried base; this creates a fresh hash-consistent version. Do not copy an old PPTX/build record directly over canonical outputs. Rerender, visually review, and validate the rebuilt version. Never overwrite the original input deck. Do not describe rollback as available when the archived plan or its hash is missing.

## 5. Build editable slides and separate notes

The plan's `blocks` support editable text, bullets, tables, and sourced images. Keep visible text short and leave detailed conditions in the notes and evidence map. Use the source language required by the case.

Speaker notes must add at least one of: interpretation, emphasis, transition, caveat, or answer to a likely question. Avoid reading the bullets back verbatim. Link note claims to the same evidence IDs. Include a short source line on each content slide without exposing long filesystem paths.

The builder writes:

- `presentation.pptx` — editable presentation;
- `slide_plan.json` — reusable source plan;
- `slide_diff.json` — per-slide before/after text, shapes, notes, unified text diff, and added/modified/removed status;
- `version_record.json` and `versions/` — hash-bound version lineage, archived prior builds where applicable, and concrete rollback inputs;
- `evidence_map.json` and `evidence_map.md` — page-level claim/source mapping;
- `speaker_notes.md` — external review copy read back from actual embedded notes (including preserved adaptation notes);
- `build_record.json` — tool version, input/template hashes, changes, warnings, and status.

These canonical sidecar names are retained so the validator can bind them to the current plan and build. Honor case-specific presentation and contract paths in `result_values.json` and `result.json`; if a case requires alternate sidecar filenames, provide the required copies while retaining these canonical validation files.

## 6. Render and inspect the actual output

Use the provided Office renderer through `render_deck.py`. It invokes LibreOffice/PowerPoint-compatible conversion only when available and uses Poppler to create PNGs. A successful record must identify real commands, versions, return codes, output hashes, PDF page count, and PNG files.

Open or inspect every rendered slide, not only the first. Check:

- text clipping, overflow, tiny fonts, and unintended wrapping;
- figure/table cropping, axis labels, legends, units, and image distortion;
- overlapping objects, covered template elements, and slide-number visibility;
- font substitution, missing glyphs, equation rendering, and color contrast;
- slide order, title/claim alignment, and source-line correctness.

A PDF or PNG produced from another document is not a preview. If rendering fails, retain the editable PPTX and source plan, record the exact error, and finish as `partial` or `failed`; do not create placeholder images.

Successful rendering writes an **unchecked** `/app/work/visual_review.json` scaffold with current hashes and slide numbers. After actually inspecting every PNG, update that file (never auto-mark it reviewed):

```json
{
  "status": "reviewed",
  "source_pptx_sha256": "copy the actual current PPTX hash from render_record.json",
  "pdf_sha256": "copy the actual rendered PDF artifact hash from render_record.json",
  "slides": [
    {"slide_number": 1, "checked": true, "issues": []}
  ],
  "observations": "Record actual font, clipping, crop and template observations here."
}
```

Include one unique entry per slide, change every `checked` value to `true` only after inspection, retain the two hashes verbatim, set `status` to `reviewed`, and write nonempty actual `observations`. The hashes prevent review of a stale deck or preview. An unresolved rendering defect is an issue with `severity: "error"` and `resolved: false`; fixed defects may be recorded with `resolved: true`. Then run the final command:

```bash
python3 "$SKILL_DIR/scripts/validate_output.py" \
  --input /input --work /app/work --output /app/output \
  --plan /app/work/slide_plan.json --status complete \
  --visual-review /app/work/visual_review.json
```

The validator downgrades `complete` to `partial` when required evidence, artifacts, contract fields, or visual review are missing. A hash-valid review is also written back to `render_record.json` as `visual_inspection: reviewed`; otherwise that field is `incomplete`. Do not write a visual-review file without performing the inspection.

## 7. Validate and finalize honestly

Review warnings from `validate_plan.py` and `validate_output.py`. Technical checks do not replace visual inspection or scientific judgment.

Before status `complete`, verify:

- exact `case_id` and all original contract fields;
- slide count, audience, language, duration, and template constraints;
- each slide's evidence mapping and every factual number/unit/label;
- notes embedded on every content slide and external notes available;
- PPTX opens as a valid ZIP/Office package and retains editable objects;
- template master/theme retained, unless the task explicitly requires changing them;
- actual PDF and per-slide PNG previews exist and page counts match;
- `slide_diff.json` matches the current plan/base/PPTX and contains one checked entry per slide;
- `version_record.json` identifies the current hashes and every claimed rollback archive exists with its recorded hash;
- `run_record.json` includes runtime/tool versions, fonts or substitution observations, input hashes, changes, and uncertainty;
- no credential, token, unrelated personal path, prepared formal answer, or fabricated test claim.

Use `partial` when useful artifacts exist but evidence, editability, or preview verification is incomplete. Use `failed` when no usable presentation can be produced. Missing materials, unreadable sources, and runtime failures are different limitations; state which occurred.

## Failure handling

- **Missing or ambiguous case input:** record the missing field and ask only if interaction is available; otherwise produce a partial result without guessing.
- **Encrypted/corrupt/scanned PDF:** record the extractor error; use provided OCR/render tools if available; mark OCR-dependent evidence uncertain.
- **Figure cannot be extracted:** cite its page/figure number and render the containing region; if that fails, omit the visual and disclose the omission.
- **Formula is an image:** retain it as sourced image evidence; do not transcribe uncertain symbols silently.
- **Template/starting deck unreadable:** do not substitute a blank theme; produce a partial evidence plan and error record.
- **Insufficient placeholders/layouts:** choose another existing layout or reduce content; record the constraint.
- **Missing fonts:** use template-supported fallback fonts and record substitutions found in the render inspection.
- **Slide count exceeded:** remove secondary claims or combine closely related evidence without changing the source meaning; never solve it by unreadable scaling.
- **Renderer unavailable/fails:** save PPTX, evidence map, notes, plan, and exact failure; mark partial.
- **Time budget nearly exhausted:** stop adding features, preserve the latest valid PPTX and records, render if possible, and finalize the actual status. Source-text results (including deterministic extraction failures) are cached for resume; final plan/source validation has a 120-second guard, and malformed auxiliary JSON is reported in `validation.json` rather than crashing finalization.
- **Rerender fails or is interrupted:** old PDF/PNG previews are removed before each attempt, so they cannot masquerade as current. Re-run rendering and visual inspection after recovery; never reuse the old checked review.

## Minimal example and maintenance

See `references/minimal-example.md` for an explicitly synthetic, non-official example. It demonstrates the interface and expected files; it is not a formal case, benchmark answer, score, or run log.

Use `references/evidence-and-plan.md` for the plan fields and evidence rules. `assets/slide_plan.example.json` is a starting template, not scientific content. Maintain the Skill by testing both creation and adaptation, a scanned-PDF failure, a missing-renderer failure, and a nearby non-trigger such as ordinary essay polishing.

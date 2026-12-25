# Evidence ledger and slide plan

## Source ledger

`source_ledger.json` contains an `entries` array of records. Build it before writing slide copy. One record may support several slides; one slide may use several records. Use `scripts/source_extract.py --source /input/paper.pdf --pages 1,4-6 --out /app/work/source_pages --record /app/work/source_extract_record.json` to obtain hash-bound full-page text/PNG evidence with available PyMuPDF/Poppler. Inspect the PNG before cropping and retain figure/table labels, axes, units, and qualifiers; source-page PNGs are not presentation previews.

```json
{
  "schema_version": "source-ledger/v1",
  "entries": [
    {
      "id": "L01",
      "source_path": "paper.pdf",
      "sha256": "copy from input_inventory.json",
      "pdf_page": 4,
      "printed_page": "3",
      "section": "Results / Robustness",
      "object": "Figure 2b",
      "caption_or_quote": "verbatim supporting text or checked caption",
      "source_role": "own_result",
      "evidence_type": "experiment",
      "claim": "the limited statement actually supported",
      "conditions": "dataset, baseline, units, sample size, uncertainty",
      "uncertainty": null
    }
  ]
}
```

Allowed `source_role` values are `own_result`, `method`, `limitation`, `prior_work`, `context`, and `task_requirement`. Allowed `evidence_type` values are `experiment`, `simulation`, `derivation`, `table`, `schematic`, `quotation`, `metadata`, and `task`. Use the closest value; do not relabel a schematic as an experiment.

## Slide plan

The plan is the editable source of the presentation. The builder resolves `template_path`, `starting_deck_path`, image paths, and evidence paths only beneath the supplied input/work roots.

Top-level fields:

| Field | Meaning |
|---|---|
| `schema_version` | `academic-slide-plan/v1` |
| `case_id` | exact value from `case.json` |
| `mode` | `create` or `adapt` |
| `template_path` | required for creation; actual template PPTX |
| `starting_deck_path` | required for adaptation; actual starting PPTX |
| `title` | presentation title from the source/task |
| `audience`, `language`, `duration_minutes` | copy or derive only from explicit case requirements |
| `slide_count` | optional object with `exact`, `min`, or `max` |
| `typography` | optional `title_pt`, `body_pt`, `caption_pt`, `font_name`; defaults 28/18/10 |
| `slides` | ordered slide objects |
| `uncertainty` | run-level scientific/source limitations |
| `changes` | initial change records; builder appends actual operations |

Each slide contains:

| Field | Requirement |
|---|---|
| `id` | unique stable ID such as `S01` |
| `layout` | existing layout name or zero-based index; omit for automatic selection |
| `title` | concise slide title |
| `claim` | one page-level claim, including source qualifiers |
| `blocks` | ordered content blocks |
| `evidence` | non-empty evidence array, except purely administrative slides citing the task |
| `notes` | `purpose`, `talk_track`, `transition`, optional `emphasis`, `qa` |
| `keep_shape_ids` | adaptation only; existing shape IDs to preserve |
| `clear_existing` | adaptation only; defaults to true for reused slides; false retains existing shapes while applying new plan content |
| `source_slide` | adaptation identity: 1-based original slide number, or `0` for a new slide; positive values must be unique. Supports reorder, insertion, and deletion without positional collateral diffs |
| `keep_unchanged` | adaptation only; preserve the existing slide's visual content and update only evidence/notes; blocks may then be empty |
| `update_notes` | defaults to true; set false on a reused slide to preserve its existing embedded notes. The external notes copy is read back from the saved PPTX |
| `update_title` | defaults to true; false preserves the title object. Identical reused titles are not rewritten, and inherited title styling is preserved unless explicitly overridden |
| `update_core_properties` | top-level adapt option; defaults false so local edits do not rewrite document metadata |

Evidence entries use `id`, `source_path`, optional `sha256`, `pdf_page`, optional `printed_page`, `section`, `object`, `quote`, `supports`, `source_role`, `evidence_type`, and `uncertainty`. `quote` must be verbatim when present; otherwise leave it empty and use a precise locator. `supports` identifies the block or claim supported. An inference must say so in `claim` and `supports`.

Plan validation compares current input hashes with `input_inventory.json`, verifies supplied quotes against page-specific cached source text when extraction is available, and emits conservative warnings for decimal/percent/unit, sample-size (`n=…`), and fold-change values not found in cited text. A warning may reflect a legitimate derived value or different source formatting; inspect and explain it. Unavailable extraction is not verification. Figure-only numbers still require visual checking.

Block types:

- `text`: `text`, optional `emphasis`, `evidence_ids`.
- `bullets`: `items`, each a string or `{text, level, evidence_ids}`; level 0–2.
- `image`: `path`, `caption`, `alt_text`, optional `crop` (`left`, `right`, `top`, `bottom` fractions), `evidence_ids`.
- `table`: `columns`, `rows`, optional `caption`, `evidence_ids`. Values must be checked against the cited source.

Do not put raw credentials, absolute author-machine paths, or long input paths in visible slide content. Visible source lines use short forms such as `Source: paper, Fig. 2b, PDF p. 4`.

## Page diff and version review

The builder derives `slide_diff.json` independently from the actual base and saved output OOXML packages, not from intended edits or in-memory objects. Each planned slide has `slide_number`, `slide_id`, `source_slide_number`, `operation`, `before`, `after`, and `text_unified_diff`. `source_slide` preserves before/after identity across insertion, deletion, and reorder; every unselected original slide is listed as removed. Snapshots include editable/table/group text, notes, shape counts, and semantic fingerprints covering formatting, crops, relationship targets, related image/chart content, and inherited layout/master/theme. `operation` is `added` for a new slide, `unchanged` when visual content and notes are unchanged, `notes_only` when only notes change, and `modified` otherwise. Removed starting slides are listed separately. Template example slides removed in `create` mode are counted as template examples, not represented as removed research content. The validator recomputes the complete diff from both PPTX files and rejects stale or incomplete snapshots.

`version_record.json` binds each version to the base, plan, PPTX, and slide-diff hashes. On a subsequent build, the preceding hash-matching generated deck and plan are transactionally archived under `versions/<version>/`; available records/previews are copied as recovery aids. The validator requires both archived PPTX and plan to match their recorded hashes. For rebuild-based rollback, use the archived plan as the work plan and run the builder again so it creates a fresh consistent version; do not directly replace the current PPTX/build record with old files. Then render, inspect, and validate again. A version record without a valid PPTX+plan archive is not evidence that an older version can be restored.

Review the diff against the requested change: an intended local edit must not silently alter other slides, notes, template parts, or evidence IDs. The diff is a technical comparison; it does not certify that the new wording is scientifically supported.

## Claim-to-evidence review

Before building, check every slide in both directions:

1. **Claim to evidence:** every number, named method, comparison, conclusion, and limitation has an evidence ID and an exact locator.
2. **Evidence to claim:** the cited object really supports the wording, including population, conditions, direction, magnitude, units, and uncertainty.
3. **Attribution:** own results and prior work are distinguished; illustrations are not presented as measurements.
4. **Coverage:** the central message has enough direct evidence; required limitations and negative results are not omitted.
5. **Notes:** interpretive statements in notes use the same evidence IDs and do not exceed the source.

A technically valid plan can still be scientifically wrong. The Agent must perform this review against the actual source and record unresolved issues in `uncertainty`.

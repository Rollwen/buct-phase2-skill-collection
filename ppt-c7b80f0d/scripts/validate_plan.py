#!/usr/bin/env python3
"""Validate slide structure and evidence references without external packages."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re
from typing import Any
import zipfile

from source_audit import SourceAuditor, block_text, normalized as normalized_source_text, numeric_token_present, numeric_tokens


ALLOWED_ROLES = {"own_result", "method", "limitation", "prior_work", "context", "task_requirement"}
ALLOWED_TYPES = {"experiment", "simulation", "derivation", "table", "schematic", "quotation", "metadata", "task"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_allowed(raw: str, roots: list[Path]) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        matches = [root / candidate for root in roots]
        candidate = next((path for path in matches if path.exists()), matches[0])
    resolved = candidate.resolve()
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise ValueError(f"path escapes input/work roots: {raw}")
    return resolved


def pptx_slide_count(path: Path) -> int:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("ppt/presentation.xml").decode("utf-8")
    return len(re.findall(r"<p:sldId\b", xml))


def visible_text(slide: dict[str, Any]) -> str:
    chunks = [str(slide.get("title", "")), str(slide.get("claim", ""))]
    blocks = slide.get("blocks", [])
    if not isinstance(blocks, list):
        return " ".join(chunks)
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if "text" in block:
            chunks.append(str(block["text"]))
        items = block.get("items", [])
        if isinstance(items, list):
            for item in items:
                chunks.append(str(item.get("text", "")) if isinstance(item, dict) else str(item))
        columns = block.get("columns", [])
        if isinstance(columns, list):
            chunks.extend(str(column) for column in columns)
        rows = block.get("rows", [])
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, list):
                    chunks.extend(str(cell) for cell in row)
        if block.get("caption"):
            chunks.append(str(block["caption"]))
    return " ".join(chunks)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    roots = [args.input.resolve(), args.work.resolve()]
    report_path = args.report or (args.work / "plan_validation.json")
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def error(code: str, message: str, slide: str | None = None) -> None:
        item = {"severity": "error", "code": code, "message": message}
        if slide:
            item["slide_id"] = slide
        errors.append(item)

    def warning(code: str, message: str, slide: str | None = None) -> None:
        item = {"severity": "warning", "code": code, "message": message}
        if slide:
            item["slide_id"] = slide
        warnings.append(item)

    auditor = SourceAuditor(args.work.resolve())
    try:
        inventory = load(args.work.resolve() / "input_inventory.json")
        inventory_files = inventory.get("files", []) if isinstance(inventory, dict) else []
    except (OSError, json.JSONDecodeError):
        inventory_files = []
    inventory_by_path = {
        item.get("path"): item.get("sha256") for item in inventory_files
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }

    try:
        plan = load(args.plan)
    except (OSError, json.JSONDecodeError) as exc:
        report = {"status": "invalid", "checked_at": now(), "errors": [{"code": "plan_unreadable", "message": str(exc)}], "warnings": []}
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2

    if not isinstance(plan, dict):
        error("plan_type", "plan root must be an object")
        plan = {}
    slides = plan.get("slides", [])
    if plan.get("schema_version") != "academic-slide-plan/v1":
        error("schema_version", "expected academic-slide-plan/v1")
    if plan.get("case_id") in (None, ""):
        error("case_id", "case_id is required")
    if plan.get("mode") not in ("create", "adapt"):
        error("mode", "mode must be create or adapt")
    if "update_core_properties" in plan and not isinstance(plan["update_core_properties"], bool):
        error("boolean_flag", "update_core_properties must be true or false")
    deck_field = "template_path" if plan.get("mode") == "create" else "starting_deck_path"
    if not plan.get(deck_field):
        error("base_deck", f"{deck_field} is required for {plan.get('mode')}")
    elif not Path(str(plan[deck_field])).suffix.lower() == ".pptx":
        error("base_deck_type", f"{deck_field} must name a .pptx file")
    base_slide_count: int | None = None
    if plan.get(deck_field):
        try:
            base_path = resolve_allowed(str(plan[deck_field]), roots)
            if not base_path.is_file():
                error("base_deck_missing", f"base presentation does not exist: {plan[deck_field]}")
            else:
                base_slide_count = pptx_slide_count(base_path)
        except (ValueError, OSError, zipfile.BadZipFile, KeyError) as exc:
            error("base_deck_unreadable", str(exc))
    if not isinstance(slides, list) or not slides:
        error("slides", "slides must be a non-empty array")
        slides = []

    constraints = plan.get("slide_count")
    constraints = {} if constraints is None else constraints
    if not isinstance(constraints, dict):
        error("slide_count_schema", "slide_count must be an object with exact/min/max")
        constraints = {}
    typography = plan.get("typography")
    typography = {} if typography is None else typography
    if not isinstance(typography, dict):
        error("typography_schema", "typography must be an object")
        typography = {}
    for key in ("title_pt", "body_pt", "caption_pt"):
        if key in typography and (not isinstance(typography[key], (int, float)) or isinstance(typography[key], bool) or not 6 <= typography[key] <= 96):
            error("typography", f"{key} must be a number between 6 and 96")
    count = len(slides)
    for key in ("exact", "min", "max"):
        if key in constraints and (not isinstance(constraints[key], int) or isinstance(constraints[key], bool) or constraints[key] < 0):
            error("slide_count_schema", f"slide_count.{key} must be a non-negative integer")
            constraints.pop(key)
    if constraints.get("exact") is not None and count != constraints["exact"]:
        error("slide_count_exact", f"expected exactly {constraints['exact']} slides, found {count}")
    if constraints.get("min") is not None and count < constraints["min"]:
        error("slide_count_min", f"expected at least {constraints['min']} slides, found {count}")
    if constraints.get("max") is not None and count > constraints["max"]:
        error("slide_count_max", f"expected at most {constraints['max']} slides, found {count}")

    seen_slides: set[str] = set()
    seen_evidence: set[str] = set()
    used_source_slides: set[int] = set()
    source_cache: dict[str, dict[str, Any]] = {}
    source_text_by_evidence: dict[str, dict[str, Any]] = {}
    for slide_index, slide in enumerate(slides, 1):
        if not isinstance(slide, dict):
            error("slide_type", f"slide {slide_index} must be an object")
            continue
        slide_id = str(slide.get("id") or f"index-{slide_index}")
        for flag in ("keep_unchanged", "clear_existing", "update_notes", "update_title", "title_bold", "allow_layout_change"):
            if flag in slide and not isinstance(slide[flag], bool):
                error("boolean_flag", f"{flag} must be true or false", slide_id)
        source_slide = slide.get("source_slide", slide_index if plan.get("mode") == "adapt" and slide_index <= (base_slide_count or 0) else 0)
        if plan.get("mode") == "create" and "source_slide" in slide:
            error("source_slide_mode", "source_slide is valid only in adapt mode", slide_id)
        if plan.get("mode") == "adapt":
            if not isinstance(source_slide, int) or isinstance(source_slide, bool) or source_slide < 0:
                error("source_slide", "source_slide must be 0 for a new slide or a positive original slide number", slide_id)
                source_slide = 0
            else:
                if source_slide and source_slide in used_source_slides:
                    error("source_slide_duplicate", f"original slide {source_slide} is selected more than once", slide_id)
                if source_slide:
                    used_source_slides.add(source_slide)
                if base_slide_count is not None and source_slide > base_slide_count:
                    error("source_slide_range", f"original slide {source_slide} exceeds base count {base_slide_count}", slide_id)
        if slide.get("keep_unchanged") and (plan.get("mode") != "adapt" or not source_slide):
            error("keep_unchanged_mode", "keep_unchanged requires an existing adapt-mode source_slide", slide_id)
        if slide.get("update_notes") is False and (plan.get("mode") != "adapt" or not source_slide):
            error("preserve_notes_mode", "update_notes=false requires an existing adapt-mode source_slide", slide_id)
        if slide_id in seen_slides:
            error("duplicate_slide_id", slide_id, slide_id)
        seen_slides.add(slide_id)
        for key in ("title", "claim"):
            if not isinstance(slide.get(key), str) or not slide[key].strip():
                error("missing_slide_field", f"{key} is required", slide_id)
        if len(str(slide.get("title", ""))) > 110:
            warning("long_title", "title exceeds 110 characters; check wrapping", slide_id)
        if not isinstance(slide.get("layout"), (str, int, type(None))):
            error("layout_type", "layout must be a name, index, or null", slide_id)
        blocks = slide.get("blocks")
        if not isinstance(blocks, list) or (not blocks and not slide.get("keep_unchanged")):
            error("blocks", "at least one content block is required unless keep_unchanged is true", slide_id)
            blocks = []
        evidence = slide.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            error("evidence_coverage", "each slide needs source/task evidence", slide_id)
            evidence = []
        local_ids: set[str] = set()
        evidence_items_by_id: dict[str, dict[str, Any]] = {}
        resolved_sources_by_id: dict[str, Path] = {}
        for item in evidence:
            if not isinstance(item, dict):
                error("evidence_type", "evidence entry must be an object", slide_id)
                continue
            evidence_id = str(item.get("id") or "")
            if not evidence_id:
                error("evidence_id", "evidence ID is required", slide_id)
                continue
            if evidence_id in seen_evidence:
                error("duplicate_evidence_id", evidence_id, slide_id)
            seen_evidence.add(evidence_id)
            local_ids.add(evidence_id)
            evidence_items_by_id[evidence_id] = item
            if item.get("source_role") not in ALLOWED_ROLES:
                error("source_role", f"invalid source_role on {evidence_id}", slide_id)
            if item.get("evidence_type") not in ALLOWED_TYPES:
                error("evidence_type", f"invalid evidence_type on {evidence_id}", slide_id)
            raw_source = item.get("source_path")
            if not raw_source:
                error("source_path", f"source_path missing on {evidence_id}", slide_id)
                continue
            try:
                source_path = resolve_allowed(str(raw_source), roots)
                if not source_path.is_file():
                    error("source_missing", f"source does not exist: {raw_source}", slide_id)
                else:
                    resolved_sources_by_id[evidence_id] = source_path
                    if source_path.suffix.lower() == ".pdf":
                        page = item.get("pdf_page")
                        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
                            error("pdf_page", f"positive integer pdf_page required on {evidence_id}", slide_id)
                    actual = source_cache.get(str(source_path), {}).get("sha256")
                    if actual is None:
                        actual = sha256(source_path)
                        source_cache[str(source_path)] = {"sha256": actual}
                    if item.get("sha256") and actual != item["sha256"]:
                        error("source_hash", f"SHA-256 mismatch on {evidence_id}", slide_id)
                    try:
                        relative_source = source_path.relative_to(roots[0]).as_posix()
                    except ValueError:
                        relative_source = None
                    if relative_source is not None and relative_source in inventory_by_path and inventory_by_path[relative_source] != actual:
                        error("source_inventory_hash", f"{evidence_id} source differs from bootstrap inventory: {relative_source}", slide_id)
                    if item.get("quote"):
                        source_text_by_evidence[evidence_id] = auditor.text_for(source_path, item.get("pdf_page"))
            except (ValueError, OSError) as exc:
                error("source_path", str(exc), slide_id)
            if evidence_id in source_text_by_evidence:
                extracted = source_text_by_evidence[evidence_id]
                if extracted.get("status") == "invalid_page":
                    error("pdf_page_range", f"{evidence_id}: {extracted.get('error')}", slide_id)
                elif extracted.get("status") != "ok":
                    warning("source_text_unverified", f"{evidence_id}: {extracted.get('error')}", slide_id)
                elif not auditor.quote_matches(item.get("quote"), extracted.get("text", "")):
                    error("quote_mismatch", f"verbatim quote on {evidence_id} was not found on the cited source page", slide_id)
                auditor.checks += 1
            if not any(item.get(key) for key in ("section", "object", "quote", "printed_page")):
                warning("broad_locator", f"{evidence_id} has only a page/source locator", slide_id)
            if not str(item.get("supports", "")).strip():
                error("supports", f"supports is required on {evidence_id}", slide_id)
            if item.get("evidence_type") == "schematic" and item.get("source_role") == "own_result":
                warning("schematic_attribution", "verify that a schematic is not presented as experimental evidence", slide_id)

        for block_index, block in enumerate(blocks):
            if not isinstance(block, dict) or block.get("type") not in {"text", "bullets", "image", "table"}:
                error("block_type", f"invalid block {block_index + 1}", slide_id)
                continue
            raw_ids = block.get("evidence_ids")
            raw_ids = [] if raw_ids is None else raw_ids
            if not isinstance(raw_ids, list) or not all(isinstance(item, str) for item in raw_ids):
                error("block_evidence_schema", "block evidence_ids must be an array of strings", slide_id)
                raw_ids = []
            ids = set(raw_ids)
            unknown = ids - local_ids
            if unknown:
                error("block_evidence", f"unknown evidence IDs: {sorted(unknown)}", slide_id)
            if block["type"] == "text" and not str(block.get("text", "")).strip():
                error("empty_text", "text block is empty", slide_id)
            if block["type"] == "bullets":
                items = block.get("items")
                if not isinstance(items, list) or not items:
                    error("empty_bullets", "bullets block needs items", slide_id)
                if not isinstance(items, list):
                    items = []
                for entry in items:
                    text = entry.get("text", "") if isinstance(entry, dict) else str(entry)
                    if len(text) > 240:
                        warning("long_bullet", "bullet exceeds 240 characters", slide_id)
                    if isinstance(entry, dict):
                        level = entry.get("level", 0)
                        if not isinstance(level, int) or isinstance(level, bool) or not 0 <= level <= 2:
                            error("bullet_level", "bullet level must be 0, 1, or 2", slide_id)
                        entry_ids = entry.get("evidence_ids")
                        entry_ids = [] if entry_ids is None else entry_ids
                        if not isinstance(entry_ids, list) or not all(isinstance(item, str) for item in entry_ids):
                            error("bullet_evidence_schema", "bullet evidence_ids must be an array of strings", slide_id)
                            entry_ids = []
                        entry_unknown = set(entry_ids) - local_ids
                        if entry_unknown:
                            error("bullet_evidence", f"unknown evidence IDs: {sorted(entry_unknown)}", slide_id)
            if block["type"] == "image":
                try:
                    image_path = resolve_allowed(str(block.get("path", "")), roots)
                    if not image_path.is_file():
                        error("image_missing", f"image does not exist: {block.get('path')}", slide_id)
                except (ValueError, OSError) as exc:
                    error("image_path", str(exc), slide_id)
                if not ids:
                    error("image_evidence", "image block requires evidence_ids", slide_id)
                crop = block.get("crop")
                crop = {} if crop is None else crop
                if not isinstance(crop, dict):
                    error("crop_schema", "crop must be an object", slide_id)
                    crop = {}
                for key, value in crop.items():
                    if key not in {"left", "right", "top", "bottom"} or not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value < 1:
                        error("crop", "crop values must be left/right/top/bottom fractions in [0,1)", slide_id)
                crop_values = [crop.get(key, 0) for key in ("left", "right", "top", "bottom")]
                if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in crop_values):
                    if float(crop.get("left", 0)) + float(crop.get("right", 0)) >= 1 or float(crop.get("top", 0)) + float(crop.get("bottom", 0)) >= 1:
                        error("crop_empty", "combined crop would remove the entire image", slide_id)
            if block["type"] == "table":
                columns = block.get("columns")
                rows = block.get("rows")
                if not isinstance(columns, list) or not columns or not isinstance(rows, list):
                    error("table_shape", "table requires columns and rows", slide_id)
                elif any(not isinstance(row, list) or len(row) != len(columns) for row in rows):
                    error("table_rows", "every table row must match the column count", slide_id)
                if not ids:
                    error("table_evidence", "table block requires evidence_ids", slide_id)

        # Check consequential decimal/percent/unit, sample-size, and fold-change
        # values against the cited page. This is deliberately a warning:
        # legitimate derived values still require
        # human review, and the source may express the same value in another form.
        inference_slide = "inference" in str(slide.get("claim", "")).lower()
        audit_blocks = [("title/claim", {"text": f"{slide.get('title', '')} {slide.get('claim', '')}", "evidence_ids": sorted(local_ids)})]
        note_data = slide.get("notes", {}) if isinstance(slide.get("notes", {}), dict) else {}
        note_claims = [str(note_data.get("talk_track", "")), *map(str, note_data.get("emphasis", []) if isinstance(note_data.get("emphasis", []), list) else [])]
        for qa in note_data.get("qa", []) if isinstance(note_data.get("qa", []), list) else []:
            if isinstance(qa, dict):
                note_claims.append(str(qa.get("answer", "")))
        audit_blocks.append(("notes", {"text": " ".join(note_claims), "evidence_ids": sorted(local_ids)}))
        audit_blocks.extend((f"block {index}", block) for index, block in enumerate(blocks, 1))
        for block_label, block in audit_blocks:
            if not isinstance(block, dict):
                continue
            tokens = numeric_tokens(block_text(block))
            raw_ids = block.get("evidence_ids", [])
            if not tokens or not isinstance(raw_ids, list) or not raw_ids:
                if tokens and not raw_ids:
                    warning("number_without_block_evidence", f"{block_label} contains {', '.join(tokens)} but no evidence_ids", slide_id)
                continue
            if inference_slide:
                continue
            supporting_text: list[str] = []
            unavailable: list[str] = []
            for evidence_id in raw_ids:
                if not isinstance(evidence_id, str) or evidence_id not in resolved_sources_by_id:
                    continue
                extracted = source_text_by_evidence.get(evidence_id)
                if extracted is None:
                    item = evidence_items_by_id[evidence_id]
                    extracted = auditor.text_for(resolved_sources_by_id[evidence_id], item.get("pdf_page"))
                    source_text_by_evidence[evidence_id] = extracted
                if extracted.get("status") == "ok":
                    supporting_text.append(str(extracted.get("text", "")))
                else:
                    unavailable.append(evidence_id)
            if supporting_text:
                haystack = normalized_source_text(" ".join(supporting_text))
                missing = [token for token in tokens if not numeric_token_present(token, haystack)]
                if missing:
                    warning("number_not_in_cited_source", f"{block_label} values not found verbatim in cited source text: {', '.join(missing)}; verify conditions, units, and any derived-value label", slide_id)
                auditor.checks += 1
            elif unavailable:
                warning("number_source_unverified", f"{block_label} numbers could not be checked with available extractors for {', '.join(unavailable)}", slide_id)

        notes = slide.get("notes")
        if not isinstance(notes, dict):
            error("notes", "notes object is required", slide_id)
        else:
            for key in ("purpose", "talk_track", "transition"):
                if not str(notes.get(key, "")).strip():
                    error("notes_field", f"notes.{key} is required", slide_id)
            talk = str(notes.get("talk_track", ""))
            visible = visible_text(slide)
            if len(talk) >= 40 and len(visible) >= 40:
                ratio = SequenceMatcher(None, talk.lower(), visible.lower()).ratio()
                if ratio > 0.82:
                    warning("notes_duplicate", f"notes are highly similar to visible text ({ratio:.2f})", slide_id)
        all_text = json.dumps(slide, ensure_ascii=False)
        if re.search(r"ILLUSTRATIVE|SYNTHETIC INTERFACE EXAMPLE", all_text, re.I) and not str(plan.get("case_id", "")).startswith("synthetic-"):
            error("synthetic_placeholder", "illustrative example text remains in a non-synthetic plan", slide_id)

    auditor.finish()
    report = {
        "schema_version": "plan-validation/v1",
        "status": "invalid" if errors else "valid_with_warnings" if warnings else "valid",
        "checked_at": now(), "case_id": plan.get("case_id"), "slide_count": len(slides),
        "plan_sha256": sha256(args.plan),
        "errors": errors, "warnings": warnings,
        "source_text_checks": {"performed": auditor.checks, "extractor_unavailable": auditor.unavailable, "cache": auditor.cache_path.name},
        "scientific_review": "Quote/page checks and conservative number warnings assist but do not certify scientific correctness",
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

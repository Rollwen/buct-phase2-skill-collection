#!/usr/bin/env python3
"""Build an editable PPTX from a validated academic slide plan.

Requires python-pptx and Pillow. The script deliberately does not install them.
It saves after each slide so an interrupted run can retain an honest partial deck.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import re
import shutil
import tempfile
import traceback
from typing import Any

from ooxml_review import make_slide_diff, snapshots_for_presentation, template_part_hashes
from run_state import invalidate_completion


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def dump_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_part_hashes(path: Path) -> dict[str, str]:
    return template_part_hashes(path)


def resolve_allowed(raw: str, roots: list[Path]) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        choices = [root / candidate for root in roots]
        candidate = next((item for item in choices if item.exists()), choices[0])
    resolved = candidate.resolve()
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise ValueError(f"path escapes allowed roots: {raw}")
    return resolved


def normalized(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def adapt_source_mapping(plan: dict[str, Any], original_count: int) -> list[int]:
    """Map output positions to 1-based original slides; 0 means a new slide."""
    mapping: list[int] = []
    used: set[int] = set()
    slides = plan.get("slides", [])
    if not isinstance(slides, list):
        raise ValueError("slides must be an array")
    for index, slide in enumerate(slides):
        if not isinstance(slide, dict):
            raise ValueError(f"slide {index + 1} must be an object")
        source = slide.get("source_slide", index + 1 if index < original_count else 0)
        if not isinstance(source, int) or isinstance(source, bool) or not 0 <= source <= original_count:
            raise ValueError(f"slide {index + 1} source_slide must be 0 or an original slide number in 1..{original_count}")
        if source in used:
            raise ValueError(f"original slide {source} is selected more than once")
        if source:
            used.add(source)
        if slide.get("keep_unchanged") and not source:
            raise ValueError(f"slide {index + 1} cannot keep_unchanged because it is new")
        if slide.get("update_notes") is False and not source:
            raise ValueError(f"slide {index + 1} cannot preserve notes because it is new")
        mapping.append(source)
    return mapping


def markdown_outputs(plan: dict[str, Any], embedded_notes: list[str] | None = None) -> tuple[str, str]:
    evidence_lines = ["# Page-level evidence map", "", f"Case: `{plan.get('case_id')}`", ""]
    notes_lines = ["# Speaker notes", "", f"Case: `{plan.get('case_id')}`", ""]
    for number, slide in enumerate(plan.get("slides", []), 1):
        evidence_lines.extend([
            f"## {number}. {slide.get('title', '')}", "",
            f"**Slide ID:** {slide.get('id')}  ", f"**Claim:** {slide.get('claim', '')}", "",
        ])
        for item in slide.get("evidence", []):
            locator = [str(item.get("source_path", ""))]
            if item.get("pdf_page"):
                locator.append(f"PDF p. {item['pdf_page']}")
            if item.get("printed_page"):
                locator.append(f"printed p. {item['printed_page']}")
            if item.get("section"):
                locator.append(str(item["section"]))
            if item.get("object"):
                locator.append(str(item["object"]))
            evidence_lines.extend([
                f"### {item.get('id')} — {'; '.join(locator)}", "",
                f"- Supports: {item.get('supports', '')}",
                f"- Role/type: {item.get('source_role', '')} / {item.get('evidence_type', '')}",
            ])
            if item.get("quote"):
                evidence_lines.append(f"- Verbatim source: “{item['quote']}”")
            if item.get("uncertainty"):
                evidence_lines.append(f"- Uncertainty: {item['uncertainty']}")
            evidence_lines.append("")
        notes = slide.get("notes", {})
        notes_lines.extend([f"## {number}. {slide.get('title', '')}", ""])
        if embedded_notes is not None:
            actual = embedded_notes[number - 1] if number <= len(embedded_notes) else ""
            notes_lines.extend(["Actual embedded notes:", "", actual or "[No embedded speaker notes]", ""])
            continue
        notes_lines.extend([
            f"**Purpose:** {notes.get('purpose', '')}", "",
            f"**Talk track:** {notes.get('talk_track', '')}", "",
        ])
        if notes.get("emphasis"):
            notes_lines.append("**Emphasis:** " + "; ".join(map(str, notes["emphasis"])) + "\n")
        notes_lines.append(f"**Transition:** {notes.get('transition', '')}\n")
        for qa in notes.get("qa", []):
            if isinstance(qa, dict):
                notes_lines.append(f"**Q:** {qa.get('question', '')}  \n**A:** {qa.get('answer', '')}\n")
        if slide.get("uncertainty"):
            notes_lines.append(f"**Uncertainty:** {slide['uncertainty']}\n")
    return "\n".join(evidence_lines), "\n".join(notes_lines)


def source_label(item: dict[str, Any]) -> str:
    name = Path(str(item.get("source_path", "source"))).name
    object_name = str(item.get("object") or item.get("section") or "").strip()
    page = f", PDF p. {item['pdf_page']}" if item.get("pdf_page") else ""
    return f"{name}{', ' + object_name if object_name else ''}{page}"


def notes_text(slide: dict[str, Any]) -> str:
    notes = slide.get("notes", {})
    lines = [
        f"Slide ID: {slide.get('id', '')}",
        f"Purpose: {notes.get('purpose', '')}",
        f"Talk track: {notes.get('talk_track', '')}",
    ]
    if notes.get("emphasis"):
        lines.append("Emphasis: " + "; ".join(map(str, notes["emphasis"])))
    lines.append(f"Transition: {notes.get('transition', '')}")
    evidence = slide.get("evidence", [])
    if evidence:
        lines.append("Evidence: " + "; ".join(
            f"{item.get('id')}: {source_label(item)}" for item in evidence
        ))
    for qa in notes.get("qa", []):
        if isinstance(qa, dict):
            lines.append(f"Q&A — {qa.get('question', '')}: {qa.get('answer', '')}")
    if slide.get("uncertainty"):
        lines.append(f"Uncertainty: {slide['uncertainty']}")
    return "\n".join(lines)


def archive_prior_build(output: Path, previous: dict[str, Any] | None) -> dict[str, Any] | None:
    if not output.is_file():
        return None
    versions_root = output.parent / "versions"
    versions_root.mkdir(parents=True, exist_ok=True)
    expected_output = str(previous.get("output_sha256")) if previous else None
    expected_plan = str(previous.get("plan_sha256")) if previous else None
    presentation_name = str(previous.get("presentation") or output.name) if previous else output.name
    if previous:
        version = str(previous.get("version") or "")
        if not re.fullmatch(r"v\d+", version):
            raise ValueError(f"invalid previous version identifier: {version}")
        final_dir = versions_root / version
        archived_pptx = final_dir / presentation_name
        archived_plan = final_dir / "slide_plan.json"
        if archived_pptx.is_file() and archived_plan.is_file() and file_hash(archived_pptx) == expected_output and file_hash(archived_plan) == expected_plan:
            return {"path": final_dir.relative_to(output.parent).as_posix(), "output_sha256": expected_output, "plan_sha256": expected_plan}
        if file_hash(output) != expected_output:
            raise RuntimeError(f"current PPTX does not match {version} and no valid archive exists; refusing to overwrite it")
        source_plan = output.parent / "slide_plan.json"
        if not source_plan.is_file() or file_hash(source_plan) != expected_plan:
            raise RuntimeError(f"current slide plan does not match {version}; cannot create a restorable archive")
    else:
        version = "untracked-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        final_dir = versions_root / version
    temporary = Path(tempfile.mkdtemp(prefix="." + version + "-", dir=versions_root))
    try:
        shutil.copy2(output, temporary / presentation_name)
        source_plan = output.parent / "slide_plan.json"
        if source_plan.is_file():
            shutil.copy2(source_plan, temporary / "slide_plan.json")
        for name in ("slide_diff.json", "build_record.json", "render_record.json", "evidence_map.json", "evidence_map.md", "speaker_notes.md"):
            source = output.parent / name
            if source.is_file():
                shutil.copy2(source, temporary / name)
        rendered = output.parent / "rendered"
        if rendered.is_dir():
            shutil.copytree(rendered, temporary / "rendered")
        actual_output = file_hash(temporary / presentation_name)
        actual_plan = file_hash(temporary / "slide_plan.json") if (temporary / "slide_plan.json").is_file() else None
        if previous and (actual_output != expected_output or actual_plan != expected_plan):
            raise RuntimeError("transactional archive verification failed")
        if final_dir.exists():
            raise FileExistsError(f"archive target already exists but is not valid: {final_dir}")
        temporary.rename(final_dir)
        return {"path": final_dir.relative_to(output.parent).as_posix(), "output_sha256": actual_output, "plan_sha256": actual_plan}
    except Exception:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    record_path = output.parent / "build_record.json"
    roots = [args.input.resolve(), args.work.resolve()]
    plan = load_json(args.plan)
    operations: list[dict[str, Any]] = []
    warnings: list[str] = []
    base_path: Path | None = None
    before_parts: dict[str, str] = {}
    record: dict[str, Any] = {
        "schema_version": "presentation-build-record/v1",
        "case_id": plan.get("case_id"), "started_at": utc_now(), "status": "partial",
        "plan": str(args.plan), "plan_sha256": file_hash(args.plan), "output": str(output), "operations": operations,
        "warnings": warnings, "uncertainty": plan.get("uncertainty", []),
    }

    invalidate_completion(output.parent, output, "build_started")
    try:
        from pptx import Presentation
        from pptx.enum.shapes import PP_PLACEHOLDER
        from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
        from pptx.util import Inches, Pt
        from PIL import Image
    except ImportError as error:
        record.update({
            "status": "failed", "finished_at": utc_now(), "error": str(error),
            "remedy": "Use the runtime-provided python-pptx/Pillow or another documented Office tool; no dependency was installed automatically.",
        })
        dump_json(record_path, record)
        invalidate_completion(output.parent, output, "build_failed", str(error))
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 2

    def remove_slide(prs: Any, index: int) -> None:
        slide_id = prs.slides._sldIdLst[index]
        rel_id = slide_id.rId
        prs.part.drop_rel(rel_id)
        del prs.slides._sldIdLst[index]

    def choose_layout(prs: Any, requested: Any, slide_index: int) -> Any:
        layouts = list(prs.slide_layouts)
        if isinstance(requested, int) and not isinstance(requested, bool):
            if not 0 <= requested < len(layouts):
                raise ValueError(f"layout index {requested} outside 0..{len(layouts) - 1}")
            return layouts[requested]
        if isinstance(requested, str) and requested.strip():
            for layout in layouts:
                if layout.name.casefold() == requested.casefold():
                    return layout
            raise ValueError(f"layout not found: {requested}")
        candidates = []
        for index, layout in enumerate(layouts):
            name = layout.name.casefold()
            types = [p.placeholder_format.type for p in layout.placeholders]
            has_title = any(t in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE) for t in types)
            has_body = any(t in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE) for t in types)
            score = (10 if has_title else 0) + (5 if has_body else 0)
            if slide_index == 0 and "title" in name:
                score += 8
            if slide_index > 0 and any(x in name for x in ("content", "text", "two")):
                score += 5
            if "blank" in name:
                score -= 8
            candidates.append((score, -index, layout))
        if not candidates:
            raise ValueError("presentation has no slide layouts")
        return max(candidates, key=lambda item: (item[0], item[1]))[2]

    def clear_slide(slide: Any, keep_ids: set[int]) -> None:
        for shape in list(slide.shapes):
            if int(shape.shape_id) in keep_ids:
                continue
            if shape.is_placeholder and shape.placeholder_format.type in (
                PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE
            ):
                continue
            element = shape._element
            element.getparent().remove(element)

    def set_notes(slide: Any, text: str) -> None:
        frame = slide.notes_slide.notes_text_frame
        if frame is None:
            raise RuntimeError("the notes master has no body placeholder; cannot embed speaker notes with this runtime")
        frame.text = text

    def set_run_font(run: Any, size: float, font_name: str | None, bold: bool = False) -> None:
        run.font.size = Pt(size)
        if font_name:
            run.font.name = font_name
        run.font.bold = bold

    def format_frame(frame: Any, font_name: str | None = None) -> None:
        frame.word_wrap = True
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.margin_left = Inches(0.05)
        frame.margin_right = Inches(0.05)
        frame.margin_top = Inches(0.03)
        frame.margin_bottom = Inches(0.03)
        frame.vertical_anchor = MSO_ANCHOR.TOP

    def add_text_box(slide: Any, text: str, box: tuple[int, int, int, int], size: float,
                     font_name: str | None, bold: bool = False, align: Any = None) -> Any:
        left, top, width, height = box
        shape = slide.shapes.add_textbox(left, top, width, height)
        frame = shape.text_frame
        format_frame(frame, font_name)
        frame.clear()
        paragraph = frame.paragraphs[0]
        paragraph.text = str(text)
        if align is not None:
            paragraph.alignment = align
        for run in paragraph.runs:
            set_run_font(run, size, font_name, bold)
        return shape

    def add_bullets(slide: Any, items: list[Any], box: tuple[int, int, int, int], size: float,
                    font_name: str | None) -> Any:
        left, top, width, height = box
        shape = slide.shapes.add_textbox(left, top, width, height)
        frame = shape.text_frame
        format_frame(frame, font_name)
        frame.clear()
        for index, entry in enumerate(items):
            if isinstance(entry, dict):
                text = str(entry.get("text", ""))
                level = int(entry.get("level", 0))
            else:
                text, level = str(entry), 0
            paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            prefix = "• " if level == 0 else "– " if level == 1 else "· "
            paragraph.text = ("    " * level) + prefix + text
            paragraph.space_after = Pt(max(4, size * 0.35))
            paragraph.line_spacing = 1.08
            for run in paragraph.runs:
                set_run_font(run, size - level, font_name)
        return shape

    def add_picture(slide: Any, block: dict[str, Any], box: tuple[int, int, int, int]) -> Any:
        path = resolve_allowed(str(block.get("path", "")), roots)
        left, top, width, height = box
        crop = block.get("crop") or {}
        with Image.open(path) as image:
            original_width, original_height = image.size
        visible_width = max(1e-6, 1 - float(crop.get("left", 0)) - float(crop.get("right", 0)))
        visible_height = max(1e-6, 1 - float(crop.get("top", 0)) - float(crop.get("bottom", 0)))
        image_ratio = original_width * visible_width / (original_height * visible_height)
        box_ratio = width / height
        if image_ratio >= box_ratio:
            picture_width = width
            picture_height = int(width / image_ratio)
        else:
            picture_height = height
            picture_width = int(height * image_ratio)
        picture_left = int(left + (width - picture_width) / 2)
        picture_top = int(top + (height - picture_height) / 2)
        picture = slide.shapes.add_picture(
            str(path), picture_left, picture_top, width=picture_width, height=picture_height
        )
        for side in ("left", "right", "top", "bottom"):
            if side in crop:
                setattr(picture, "crop_" + side, float(crop[side]))
        return picture

    def add_table(slide: Any, block: dict[str, Any], box: tuple[int, int, int, int],
                  font_name: str | None, caption_size: float) -> Any:
        columns = block.get("columns", [])
        rows = block.get("rows", [])
        left, top, width, height = box
        graphic = slide.shapes.add_table(len(rows) + 1, len(columns), left, top, width, height)
        table = graphic.table
        for row_index, row in enumerate([columns, *rows]):
            for column_index, value in enumerate(row):
                cell = table.cell(row_index, column_index)
                cell.text = str(value)
                for paragraph in cell.text_frame.paragraphs:
                    for run in paragraph.runs:
                        set_run_font(run, caption_size + 1, font_name, row_index == 0)
        return graphic

    try:
        base_field = "template_path" if plan.get("mode") == "create" else "starting_deck_path"
        base_path = resolve_allowed(str(plan.get(base_field, "")), roots)
        if output == base_path or (output.exists() and base_path.exists() and output.samefile(base_path)):
            raise ValueError("output presentation must not be the input template/starting deck or a hard link to it")
        if not base_path.is_file():
            raise FileNotFoundError(f"base presentation not found: {base_path}")
        before_parts = package_part_hashes(base_path)
        prs = Presentation(str(base_path))
        original_snapshots = snapshots_for_presentation(base_path)
        version_record_path = output.parent / "version_record.json"
        version_history = load_json(version_record_path) if version_record_path.exists() else {
            "schema_version": "presentation-version-record/v1", "case_id": plan.get("case_id"),
            "versions": [], "current": None,
        }
        if version_history.get("case_id") != plan.get("case_id") or not isinstance(version_history.get("versions"), list) or not all(isinstance(item, dict) for item in version_history.get("versions", [])):
            raise ValueError("existing version record belongs to another case or has an invalid versions array")
        previous_version = version_history.get("current")
        archive = archive_prior_build(output, previous_version if isinstance(previous_version, dict) else None)
        if archive and isinstance(previous_version, dict):
            previous_version["archive"] = archive
            for item in version_history["versions"]:
                if item.get("version") == previous_version.get("version"):
                    item["archive"] = archive
        elif archive:
            warnings.append("An untracked existing presentation was archived under versions/untracked before rebuilding.")
        next_version = f"v{len(version_history['versions']) + 1}"
        if plan.get("mode") == "create" or plan.get("update_core_properties"):
            prs.core_properties.title = str(plan.get("title", ""))
            prs.core_properties.subject = "Source-mapped academic presentation"
            prs.core_properties.comments = f"Generated from slide plan for case {plan.get('case_id')}"
        record.update({
            "base_path": str(base_path), "base_field": base_field, "base_sha256": file_hash(base_path),
            "slide_width": prs.slide_width, "slide_height": prs.slide_height,
            "python_pptx_version": importlib.metadata.version("python-pptx"),
        })
        original_slide_count = len(prs.slides)
        original_slides = list(prs.slides)
        source_mapping = [0] * len(plan.get("slides", []))
        built_slides: list[Any] = []
        if plan.get("mode") == "create":
            for index in range(len(prs.slides) - 1, -1, -1):
                remove_slide(prs, index)
            operations.append({"action": "removed_template_example_slides", "count": original_slide_count})
        else:
            source_mapping = adapt_source_mapping(plan, original_slide_count)
        record["adapt_source_mapping"] = source_mapping

        typography = plan.get("typography") or {}
        title_size = float(typography.get("title_pt", 28))
        body_size = float(typography.get("body_pt", 18))
        caption_size = float(typography.get("caption_pt", 10))
        font_name = typography.get("font_name") or None

        for slide_index, slide_plan in enumerate(plan.get("slides", [])):
            source_number = source_mapping[slide_index] if plan.get("mode") == "adapt" else 0
            reused = plan.get("mode") == "adapt" and source_number > 0
            keep_ids = {int(x) for x in slide_plan.get("keep_shape_ids", [])}
            update_notes = slide_plan.get("update_notes", True)
            if reused:
                slide = original_slides[source_number - 1]
                built_slides.append(slide)
                if slide_plan.get("keep_unchanged"):
                    if update_notes:
                        set_notes(slide, notes_text(slide_plan))
                    prs.save(str(output))
                    operations.append({"action": "kept_starting_slide_unchanged", "slide_id": slide_plan.get("id"), "slide_number": slide_index + 1, "source_slide": source_number, "notes_updated": bool(update_notes)})
                    continue
                if slide_plan.get("clear_existing", True):
                    clear_slide(slide, keep_ids)
                operations.append({"action": "reused_starting_slide", "slide_id": slide_plan.get("id"), "slide_number": slide_index + 1, "source_slide": source_number, "clear_existing": slide_plan.get("clear_existing", True)})
            else:
                layout = choose_layout(prs, slide_plan.get("layout"), slide_index)
                slide = prs.slides.add_slide(layout)
                built_slides.append(slide)
                operations.append({"action": "added_slide", "slide_id": slide_plan.get("id"), "slide_number": slide_index + 1, "source_slide": 0, "layout": layout.name})

            title = str(slide_plan.get("title", ""))
            title_shape = slide.shapes.title
            update_title = slide_plan.get("update_title", True)
            title_changed = title_shape is not None and normalized(title_shape.text) != normalized(title)
            if title_shape is not None and int(title_shape.shape_id) not in keep_ids and update_title and (not reused or title_changed or "title_pt" in typography or font_name):
                title_shape.text = title
                for paragraph in title_shape.text_frame.paragraphs:
                    for run in paragraph.runs:
                        # Preserve inherited template styling unless the plan
                        # explicitly overrides a property.
                        if "title_pt" in typography:
                            run.font.size = Pt(title_size)
                        if font_name:
                            run.font.name = font_name
                        if "title_bold" in slide_plan:
                            run.font.bold = bool(slide_plan["title_bold"])
            elif title_shape is None and update_title:
                add_text_box(slide, title, (Inches(0.6), Inches(0.25), prs.slide_width - Inches(1.2), Inches(0.65)), title_size, font_name, True)

            content_left = Inches(0.65)
            content_top = Inches(1.25)
            content_width = prs.slide_width - Inches(1.3)
            content_height = prs.slide_height - Inches(1.95)
            for placeholder in list(slide.placeholders):
                ptype = placeholder.placeholder_format.type
                if ptype in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT):
                    content_left, content_top = placeholder.left, placeholder.top
                    content_width, content_height = placeholder.width, placeholder.height
                    break
            claim = str(slide_plan.get("claim", ""))
            if normalized(claim) != normalized(title):
                add_text_box(slide, claim, (content_left, content_top, content_width, Inches(0.52)), max(14, body_size - 2), font_name, True)
                content_top += Inches(0.58)
                content_height -= Inches(0.58)
            for placeholder in list(slide.placeholders):
                if reused and not slide_plan.get("clear_existing", True):
                    continue
                if int(placeholder.shape_id) in keep_ids:
                    continue
                if placeholder.placeholder_format.type in (PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE):
                    element = placeholder._element
                    element.getparent().remove(element)

            blocks = slide_plan.get("blocks", [])
            images = [block for block in blocks if block.get("type") == "image"]
            non_images = [block for block in blocks if block.get("type") != "image"]
            has_table = any(block.get("type") == "table" for block in non_images)
            source_height = Inches(0.3)
            usable_height = content_height - source_height

            def place_non_image(block: dict[str, Any], box: tuple[int, int, int, int]) -> None:
                left, top, width, height = box
                caption_height = Inches(0.25) if block.get("caption") else 0
                content_box = (left, top, width, max(Inches(0.2), height - caption_height))
                if block["type"] == "text":
                    add_text_box(slide, str(block.get("text", "")), content_box, body_size, font_name)
                elif block["type"] == "bullets":
                    add_bullets(slide, block.get("items", []), content_box, body_size, font_name)
                elif block["type"] == "table":
                    add_table(slide, block, content_box, font_name, caption_size)
                if caption_height:
                    add_text_box(slide, str(block["caption"]), (left, top + height - caption_height, width, caption_height), caption_size, font_name)

            def place_image(block: dict[str, Any], box: tuple[int, int, int, int]) -> None:
                left, top, width, height = box
                caption_height = Inches(0.35) if block.get("caption") else 0
                add_picture(slide, block, (left, top, width, height - caption_height))
                if block.get("caption"):
                    add_text_box(slide, str(block["caption"]), (left, top + height - caption_height, width, caption_height), caption_size, font_name)

            if images and non_images and not has_table:
                gap = Inches(0.25)
                left_width = int(content_width * 0.45)
                right_left = content_left + left_width + gap
                right_width = content_width - left_width - gap
                cursor = content_top
                for block in non_images:
                    text_length = len(json.dumps(block, ensure_ascii=False))
                    lines = max(1, math.ceil(text_length / 90))
                    block_height = min(Inches(0.5) + Inches(0.28) * lines, content_top + usable_height - cursor)
                    if block_height <= 0:
                        warnings.append(f"{slide_plan.get('id')}: content exceeds vertical area")
                        break
                    place_non_image(block, (content_left, cursor, left_width, int(block_height)))
                    cursor += int(block_height) + Inches(0.12)
                image_height = int(usable_height / max(1, len(images)))
                for image_index, block in enumerate(images):
                    place_image(block, (right_left, content_top + image_index * image_height, right_width, image_height - Inches(0.1)))
            else:
                ordered = blocks
                weights = []
                for block in ordered:
                    if block.get("type") == "image":
                        weights.append(3.0)
                    elif block.get("type") == "table":
                        weights.append(max(1.2, 0.65 * (len(block.get("rows", [])) + 1)))
                    else:
                        weights.append(max(0.8, len(json.dumps(block, ensure_ascii=False)) / 110))
                total_weight = sum(weights) or 1
                cursor = content_top
                for index, (block, weight) in enumerate(zip(ordered, weights)):
                    remaining = len(ordered) - index - 1
                    block_height = int((usable_height - (cursor - content_top)) * weight / (sum(weights[index:]) or 1))
                    block_height -= int(Inches(0.1) * remaining / max(1, len(ordered)))
                    if block_height < Inches(0.35):
                        warnings.append(f"{slide_plan.get('id')}: dense block requires visual review")
                        block_height = Inches(0.35)
                    box = (content_left, cursor, content_width, block_height)
                    if block.get("type") == "image":
                        place_image(block, box)
                    else:
                        place_non_image(block, box)
                    cursor += block_height + Inches(0.1)
                if cursor > content_top + usable_height:
                    warnings.append(f"{slide_plan.get('id')}: planned content extends beyond intended content area")

            evidence = slide_plan.get("evidence", [])
            labels = [f"{item.get('id')}: {source_label(item)}" for item in evidence]
            source_text = "Sources: " + "; ".join(labels)
            if len(source_text) > 500:
                source_text = source_text[:497] + "..."
                warnings.append(f"{slide_plan.get('id')}: visible source line truncated; full mapping remains in evidence_map")
            add_text_box(slide, source_text, (content_left, prs.slide_height - Inches(0.42), content_width, Inches(0.28)), caption_size - 0.5, font_name)
            if update_notes:
                set_notes(slide, notes_text(slide_plan))
            prs.save(str(output))
            operations.append({"action": "saved_increment", "slide_id": slide_plan.get("id"), "slide_number": slide_index + 1, "source_slide": source_number, "notes_updated": bool(update_notes), "at": utc_now()})

        if plan.get("mode") == "adapt":
            selected = {source for source in source_mapping if source}
            for original_index in range(original_slide_count, 0, -1):
                if original_index not in selected:
                    remove_slide(prs, original_index - 1)
                    operations.append({"action": "removed_starting_slide", "source_slide": original_index})
            # Added slides are appended by python-pptx. Reorder relationship IDs
            # only after all edits so inserted/reused slides match the plan order.
            elements_by_part = {
                prs.part.rels[element.rId].target_part: element
                for element in list(prs.slides._sldIdLst)
            }
            for slide in built_slides:
                prs.slides._sldIdLst.append(elements_by_part[slide.part])
            prs.save(str(output))

        after_parts = package_part_hashes(output)
        original_template_parts_preserved = all(name in after_parts and after_parts[name] == digest for name, digest in before_parts.items())
        added_template_parts = sorted(set(after_parts) - set(before_parts))
        after_snapshots = snapshots_for_presentation(output)
        output_sha256 = file_hash(output)
        plan_sha256 = file_hash(args.plan)
        slide_diff = make_slide_diff(plan, original_snapshots, after_snapshots, file_hash(base_path), output_sha256, plan_sha256)
        dump_json(output.parent / "slide_diff.json", slide_diff)
        evidence_map = {
            "schema_version": "page-evidence-map/v1", "case_id": plan.get("case_id"),
            "presentation": output.name,
            "slides": [{"slide_number": i, **slide} for i, slide in enumerate(plan.get("slides", []), 1)],
            "uncertainty": plan.get("uncertainty", []),
        }
        shutil.copy2(args.plan, output.parent / "slide_plan.json")
        dump_json(output.parent / "evidence_map.json", evidence_map)
        evidence_md, notes_md = markdown_outputs(plan, [slide.get("notes", "") for slide in after_snapshots])
        (output.parent / "evidence_map.md").write_text(evidence_md, encoding="utf-8")
        (output.parent / "speaker_notes.md").write_text(notes_md, encoding="utf-8")
        current_version = {
            "version": next_version,
            "parent_version": previous_version.get("version") if isinstance(previous_version, dict) else None,
            "created_at": utc_now(), "presentation": output.name, "output_sha256": output_sha256,
            "plan": "slide_plan.json", "plan_sha256": plan_sha256,
            "slide_diff": "slide_diff.json", "slide_diff_sha256": file_hash(output.parent / "slide_diff.json"),
            "build_record": record_path.name, "base_field": base_field, "base_name": base_path.name,
            "base_sha256": file_hash(base_path), "slide_count": len(prs.slides),
        }
        version_history["versions"].append(current_version)
        version_history["current"] = current_version
        version_history["rollback"] = {
            "latest": "Rebuild from the inventoried base presentation and the canonical slide_plan.json, then render and validate again.",
            "archived": "For rebuild-based rollback, copy the archived slide_plan.json to the work plan and run build_deck.py again. The builder creates a fresh hash-consistent version; do not copy an old PPTX/build record directly over canonical outputs.",
            "constraint": "Never overwrite the original input template or starting deck during rollback; rerender, visually review, and validate the rebuilt version before delivery.",
        }
        dump_json(version_record_path, version_history)
        record.update({
            "status": "built_pending_validation", "finished_at": utc_now(),
            "slide_count": len(prs.slides), "output_sha256": output_sha256,
            "template_parts_before": before_parts, "template_parts_after": after_parts,
            "template_parts_preserved": original_template_parts_preserved,
            "template_parts_added": added_template_parts,
            "version": next_version, "slide_diff": "slide_diff.json", "version_record": version_record_path.name,
            "sidecar_sha256": {
                name: file_hash(output.parent / name)
                for name in ("slide_plan.json", "slide_diff.json", "version_record.json", "evidence_map.json", "evidence_map.md", "speaker_notes.md")
            },
            "changes": list(plan.get("changes", [])) + operations,
            "note": "Built status is not final validation or scientific certification.",
        })
        if not original_template_parts_preserved:
            warnings.append("An original template master/layout/theme was removed or semantically changed; inspect the unintended template edit.")
        elif added_template_parts:
            warnings.append("Supporting master/layout/theme parts were added while all original parts were preserved; inspect automatic notes-master/theme support additions.")
        dump_json(record_path, record)
        invalidate_completion(output.parent, output, "build_completed_pending_validation")
        run_record_path = output.parent / "run_record.json"
        try:
            run_record = load_json(run_record_path) if run_record_path.exists() else {"schema_version": "presentation-run-record/v1", "case_id": plan.get("case_id"), "events": []}
            if not isinstance(run_record, dict):
                raise ValueError("run record root is not an object")
        except (OSError, json.JSONDecodeError, ValueError) as error:
            run_record = {"schema_version": "presentation-run-record/v1", "case_id": plan.get("case_id"), "events": [], "recovery_warning": f"Previous run record was unreadable: {error}"}
        prior_events = run_record.get("events", []) if isinstance(run_record.get("events", []), list) else []
        run_record["events"] = [*prior_events, {"at": utc_now(), "action": "build", "status": record["status"], "slide_count": len(prs.slides)}]
        run_record["build_record"] = record_path.name
        run_record["version"] = next_version
        run_record["slide_diff"] = "slide_diff.json"
        run_record["version_record"] = version_record_path.name
        run_record["status"] = "partial"
        dump_json(run_record_path, run_record)
        print(json.dumps({"status": record["status"], "output": str(output), "slides": len(prs.slides), "warnings": warnings}, ensure_ascii=False, indent=2))
        return 0
    except Exception as error:
        record.update({
            "status": "failed", "finished_at": utc_now(), "error": str(error),
            "traceback": traceback.format_exc(), "changes": list(plan.get("changes", [])) + operations,
        })
        if output.exists():
            record["partial_output"] = str(output)
            record["partial_output_sha256"] = file_hash(output)
        dump_json(record_path, record)
        invalidate_completion(output.parent, output, "build_failed", str(error))
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

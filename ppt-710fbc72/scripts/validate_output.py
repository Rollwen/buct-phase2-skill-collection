#!/usr/bin/env python3
"""Finalize result.json and validate contract, current PPTX, evidence, and previews."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import posixpath
import re
import subprocess
import sys
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from ooxml_review import make_slide_diff, snapshots_for_presentation


NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
}
SECRET_PATTERNS = [
    re.compile(r"asp_[A-Za-z0-9]{20,}"),
    re.compile(r"PLAYGROUND_TOKEN\s*=", re.I),
    re.compile(r"BOHR_ACCESS_KEY\s*=", re.I),
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def dump(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_part(base_part: str, target: str) -> str:
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_part), target))


def relationships(archive: zipfile.ZipFile, part: str) -> dict[str, dict[str, str]]:
    rels_name = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
    if rels_name not in archive.namelist():
        return {}
    root = ET.fromstring(archive.read(rels_name))
    return {
        rel.attrib["Id"]: rel.attrib
        for rel in root.findall("pr:Relationship", NS)
        if "Id" in rel.attrib
    }


def ordered_slides(archive: zipfile.ZipFile) -> list[str]:
    presentation_part = "ppt/presentation.xml"
    presentation = ET.fromstring(archive.read(presentation_part))
    rels = relationships(archive, presentation_part)
    slides = []
    for slide_id in presentation.findall("p:sldIdLst/p:sldId", NS):
        rel_id = slide_id.attrib.get("{" + NS["r"] + "}id")
        if rel_id not in rels:
            raise KeyError(f"slide relationship missing: {rel_id}")
        slides.append(resolve_part(presentation_part, rels[rel_id]["Target"]))
    return slides


def notes_part_for_slide(archive: zipfile.ZipFile, slide_part: str) -> str | None:
    for rel in relationships(archive, slide_part).values():
        if rel.get("Type", "").endswith("/notesSlide"):
            return resolve_part(slide_part, rel["Target"])
    return None


def notes_body_text(archive: zipfile.ZipFile, notes_part: str | None) -> tuple[str, bool]:
    if not notes_part or notes_part not in archive.namelist():
        return "", False
    root = ET.fromstring(archive.read(notes_part))
    body_found = False
    chunks: list[str] = []
    for shape in root.findall(".//p:sp", NS):
        placeholder = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
        if placeholder is not None and placeholder.attrib.get("type", "body") == "body":
            body_found = True
            chunks.extend(node.text or "" for node in shape.findall(".//a:t", NS))
    return " ".join(chunks).strip(), body_found


def shape_transform(shape: ET.Element) -> ET.Element | None:
    for path in ("p:spPr/a:xfrm", "p:xfrm"):
        found = shape.find(path, NS)
        if found is not None:
            return found
    return None


def inspect_pptx(path: Path, expected_slides: int) -> dict[str, Any]:
    report: dict[str, Any] = {"path": path.name, "errors": [], "warnings": [], "slides": []}
    if not path.is_file():
        report["errors"].append({"code": "pptx_missing", "message": "editable presentation is missing"})
        return report
    report["sha256"] = sha256(path)
    try:
        with zipfile.ZipFile(path) as archive:
            bad = archive.testzip()
            if bad:
                report["errors"].append({"code": "zip_crc", "message": f"CRC failure in {bad}"})
            names = set(archive.namelist())
            for required in ("[Content_Types].xml", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"):
                if required not in names:
                    report["errors"].append({"code": "package_part", "message": f"missing {required}"})
            slide_names = ordered_slides(archive)
            report["slide_parts"] = slide_names
            report["slide_count"] = len(slide_names)
            if len(slide_names) != expected_slides:
                report["errors"].append({"code": "slide_count", "message": f"PPTX has {len(slide_names)} slides; plan has {expected_slides}"})
            presentation = ET.fromstring(archive.read("ppt/presentation.xml"))
            size = presentation.find("p:sldSz", NS)
            slide_width = int(size.attrib["cx"]) if size is not None else None
            slide_height = int(size.attrib["cy"]) if size is not None else None
            report["slide_size_emu"] = [slide_width, slide_height]
            editable_total = 0
            for index, name in enumerate(slide_names, 1):
                root = ET.fromstring(archive.read(name))
                texts = [node.text or "" for node in root.findall(".//a:t", NS)]
                shapes = root.findall(".//p:sp", NS)
                pictures = root.findall(".//p:pic", NS)
                editable_total += len(shapes)
                slide_info: dict[str, Any] = {
                    "slide_number": index, "part": name,
                    "text_characters": sum(map(len, texts)),
                    "editable_shape_count": len(shapes), "picture_count": len(pictures),
                }
                if not "".join(texts).strip():
                    report["warnings"].append({"code": "empty_slide_text", "slide_number": index, "message": "no editable slide text found"})
                if slide_width and slide_height:
                    for shape in root.findall(".//p:sp", NS) + root.findall(".//p:pic", NS) + root.findall(".//p:graphicFrame", NS):
                        transform = shape_transform(shape)
                        if transform is None:
                            continue
                        off, ext = transform.find("a:off", NS), transform.find("a:ext", NS)
                        if off is None or ext is None:
                            continue
                        x, y = int(off.attrib.get("x", 0)), int(off.attrib.get("y", 0))
                        cx, cy = int(ext.attrib.get("cx", 0)), int(ext.attrib.get("cy", 0))
                        overflow = max(0, -x, -y, x + cx - slide_width, y + cy - slide_height)
                        if overflow > 0:
                            severity = "errors" if overflow > max(slide_width, slide_height) * 0.03 else "warnings"
                            report[severity].append({"code": "shape_out_of_bounds", "slide_number": index, "overflow_emu": overflow})
                small_sizes = []
                for properties in root.findall(".//a:rPr", NS) + root.findall(".//a:defRPr", NS):
                    if "sz" in properties.attrib and int(properties.attrib["sz"]) < 1000:
                        small_sizes.append(int(properties.attrib["sz"]) / 100)
                if small_sizes:
                    slide_info["fonts_below_10pt"] = small_sizes
                    report["warnings"].append({"code": "small_text", "slide_number": index, "message": f"font sizes below 10 pt: {small_sizes}"})
                notes_part = notes_part_for_slide(archive, name)
                note_text, body_found = notes_body_text(archive, notes_part)
                slide_info["notes_part"] = notes_part
                slide_info["notes_characters"] = len(note_text)
                if notes_part and not body_found:
                    report["warnings"].append({"code": "notes_body_placeholder", "slide_number": index, "message": "notes part has no body placeholder"})
                if len(note_text) < 30:
                    report["errors"].append({"code": "notes_missing", "slide_number": index, "message": "embedded notes body is absent or too short"})
                report["slides"].append(slide_info)
            report["editable_shape_count"] = editable_total
            if editable_total == 0:
                report["errors"].append({"code": "not_editable", "message": "no editable PowerPoint shapes found"})
    except (OSError, zipfile.BadZipFile, KeyError, ET.ParseError, ValueError) as error:
        report["errors"].append({"code": "pptx_unreadable", "message": str(error)})
    return report


def visual_review_report(path: Path | None, slide_count: int, pptx_hash: str | None, pdf_hash: str | None) -> tuple[Any, list[dict[str, Any]]]:
    if path is None:
        return None, [{"code": "visual_review_missing", "message": "complete status requires --visual-review"}]
    try:
        review = load(path)
    except (OSError, json.JSONDecodeError) as error:
        return None, [{"code": "visual_review_unreadable", "message": str(error)}]
    errors: list[dict[str, Any]] = []
    if not isinstance(review, dict) or review.get("status") != "reviewed":
        return review, [{"code": "visual_review_status", "message": "visual review status must be reviewed after actual inspection"}]
    if review.get("source_pptx_sha256") != pptx_hash:
        errors.append({"code": "visual_review_pptx_hash", "message": "visual review is not bound to the current PPTX hash"})
    if review.get("pdf_sha256") != pdf_hash:
        errors.append({"code": "visual_review_pdf_hash", "message": "visual review is not bound to the current PDF hash"})
    slides = review.get("slides")
    if not isinstance(slides, list):
        return review, [{"code": "visual_review_slides", "message": "visual review must contain a slides array"}]
    by_number = {item.get("slide_number"): item for item in slides if isinstance(item, dict)}
    for number in range(1, slide_count + 1):
        item = by_number.get(number)
        if not item or item.get("checked") is not True:
            errors.append({"code": "visual_review_slide", "message": f"slide {number} was not marked checked"})
        for issue in (item or {}).get("issues", []):
            if isinstance(issue, dict) and issue.get("severity") == "error" and not issue.get("resolved"):
                errors.append({"code": "visual_review_issue", "message": f"slide {number} has an unresolved rendering issue"})
    return review, errors


def contains_secret(value: Any) -> bool:
    if isinstance(value, dict):
        return any(contains_secret(k) or contains_secret(v) for k, v in value.items())
    if isinstance(value, list):
        return any(contains_secret(x) for x in value)
    if isinstance(value, str):
        return any(pattern.search(value) for pattern in SECRET_PATTERNS)
    return False


def exact_case_id(case: Any) -> Any:
    if isinstance(case, dict):
        if case.get("case_id") not in (None, ""):
            return case["case_id"]
        for key in ("case", "input", "metadata"):
            found = exact_case_id(case.get(key))
            if found not in (None, ""):
                return found
    return None


def field_schema(raw_contract: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw_contract, dict):
        return {}
    if isinstance(raw_contract.get("properties"), dict):
        schema = raw_contract["properties"].get(field)
        return schema if isinstance(schema, dict) else {}
    fields = raw_contract.get("fields")
    if isinstance(fields, dict) and isinstance(fields.get(field), dict):
        return fields[field]
    if isinstance(fields, list):
        for item in fields:
            if isinstance(item, dict) and item.get("name", item.get("key")) == field:
                return item
    schema = raw_contract.get(field)
    return schema if isinstance(schema, dict) else {}


def value_matches_type(value: Any, expected: str) -> bool:
    checks = {
        "object": lambda x: isinstance(x, dict), "array": lambda x: isinstance(x, list),
        "string": lambda x: isinstance(x, str), "boolean": lambda x: isinstance(x, bool),
        "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
        "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
        "null": lambda x: x is None,
    }
    return checks.get(expected, lambda x: True)(value)


def contract_errors(raw_contract: Any, declared: list[str], result: dict[str, Any], complete: bool) -> list[dict[str, Any]]:
    errors = []
    for field in declared:
        value = result.get(field)
        if value is None:
            if complete:
                errors.append({"code": "contract_field_unresolved", "message": f"output_contract field is null: {field}"})
            continue
        schema = field_schema(raw_contract, field)
        expected = schema.get("type")
        if isinstance(expected, str) and not value_matches_type(value, expected):
            errors.append({"code": "contract_field_type", "message": f"field {field} does not match declared type {expected}"})
        if isinstance(expected, list) and not any(value_matches_type(value, item) for item in expected):
            errors.append({"code": "contract_field_type", "message": f"field {field} does not match declared types {expected}"})
        if "enum" in schema and value not in schema["enum"]:
            errors.append({"code": "contract_field_enum", "message": f"field {field} is outside the declared enum"})
        if expected == "array" and isinstance(value, list) and isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
            errors.append({"code": "contract_field_min_items", "message": f"field {field} has too few items"})
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--status", choices=("complete", "partial", "failed"), default="partial")
    parser.add_argument("--visual-review", type=Path)
    args = parser.parse_args()
    input_root, work, output = args.input.resolve(), args.work.resolve(), args.output.resolve()
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    limitations: list[str] = []

    plan_validation_path = work / "plan_validation.json"
    validator = Path(__file__).with_name("validate_plan.py")
    checked = subprocess.run([
        sys.executable, str(validator), "--plan", str(args.plan), "--input", str(input_root),
        "--work", str(work), "--report", str(plan_validation_path),
    ], capture_output=True, text=True, check=False)
    plan_validation = load(plan_validation_path, {})
    if checked.returncode != 0 or plan_validation.get("errors"):
        errors.append({"code": "plan_invalid", "message": "current slide plan failed structural/evidence validation"})
    try:
        plan = load(args.plan)
        if not isinstance(plan, dict):
            raise ValueError("plan root is not an object")
    except (OSError, json.JSONDecodeError, ValueError) as error:
        plan = {"slides": [], "case_id": None}
        errors.append({"code": "plan_unreadable", "message": str(error)})
    plan_hash = sha256(args.plan) if args.plan.is_file() else None
    case = load(input_root / "case.json", {})
    case_id = exact_case_id(case)
    if case_id in (None, ""):
        errors.append({"code": "case_id_missing", "message": "case.json has no case_id"})
    if plan.get("case_id") != case_id:
        errors.append({"code": "case_id_plan", "message": "plan case_id does not match current case.json"})

    contract = load(work / "contract.json", {"declared_fields": [], "raw": None})
    declared = list(contract.get("declared_fields", []))
    declared_set = set(declared)
    values = load(work / "result_values.json", {})
    previous = load(output / "result.json", {})
    build = load(output / "build_record.json", {})
    render = load(output / "render_record.json", {})
    result = {field: previous[field] for field in declared if isinstance(previous, dict) and field in previous}
    if isinstance(values, dict):
        result.update(values)
    for field in declared:
        result.setdefault(field, None)
    result["case_id"] = case_id
    result["status"] = args.status

    presentation = output / "presentation.pptx"
    if build.get("output"):
        candidate = Path(str(build["output"])).resolve()
        if candidate.parent == output and candidate.suffix.lower() == ".pptx":
            presentation = candidate
    deck = inspect_pptx(presentation, len(plan.get("slides", [])))
    errors.extend(deck["errors"])
    warnings.extend(deck["warnings"])
    current_pptx_hash = deck.get("sha256")
    if build.get("status") != "built_pending_validation":
        errors.append({"code": "build_status", "message": f"build status is {build.get('status', 'missing')}"})
    if build.get("output") and Path(str(build["output"])).resolve() != presentation:
        errors.append({"code": "build_output_path", "message": "build record points to a different presentation"})
    if current_pptx_hash and build.get("output_sha256") != current_pptx_hash:
        errors.append({"code": "build_output_hash", "message": "current PPTX differs from the build-record hash"})
    if build.get("plan_sha256") != plan_hash:
        errors.append({"code": "build_plan_hash", "message": "build record is not bound to the current plan"})
    if build.get("template_parts_preserved") is False:
        errors.append({"code": "template_parts_changed", "message": "master/layout/theme hashes differ from the base presentation"})

    base_field = "template_path" if plan.get("mode") == "create" else "starting_deck_path"
    base_raw = plan.get(base_field)
    base_path = None
    actual_base_hash = None
    if base_raw:
        base_path = Path(str(base_raw))
        if not base_path.is_absolute():
            base_path = input_root / base_path
        base_path = base_path.resolve()
        if not base_path.is_file():
            errors.append({"code": "base_input_missing", "message": "base template/starting deck is missing"})
        else:
            actual_base_hash = sha256(base_path)
        inventory = load(work / "input_inventory.json", {})
        try:
            relative = base_path.relative_to(input_root).as_posix()
            match = next((item for item in inventory.get("files", []) if item.get("path") == relative), None)
            if not match or match.get("sha256") != actual_base_hash or actual_base_hash != build.get("base_sha256"):
                errors.append({"code": "base_input_hash", "message": "current base template/starting deck, inventory, and build-record hashes do not match"})
        except ValueError:
            errors.append({"code": "base_input_path", "message": "base presentation must come from the actual input inventory"})

    for name in ("slide_plan.json", "slide_diff.json", "version_record.json", "evidence_map.json", "evidence_map.md", "speaker_notes.md"):
        if not (output / name).is_file():
            errors.append({"code": "sidecar_missing", "message": f"missing {name}"})
    for name, expected_hash in (build.get("sidecar_sha256") or {}).items():
        sidecar = output / name
        if sidecar.is_file() and sha256(sidecar) != expected_hash:
            errors.append({"code": "sidecar_hash", "message": f"sidecar changed since the current build: {name}"})
    if load(output / "slide_plan.json", None) != plan:
        errors.append({"code": "sidecar_plan_stale", "message": "output slide_plan.json differs from the current plan"})
    evidence_map = load(output / "evidence_map.json", {})
    expected_map_slides = [{"slide_number": i, **slide} for i, slide in enumerate(plan.get("slides", []), 1)]
    if evidence_map.get("case_id") != case_id or evidence_map.get("slides") != expected_map_slides:
        errors.append({"code": "evidence_map_stale", "message": "evidence map does not match the current case and plan"})

    slide_diff = load(output / "slide_diff.json", {})
    if not isinstance(slide_diff, dict):
        slide_diff = {}
    diff_hash = sha256(output / "slide_diff.json") if (output / "slide_diff.json").is_file() else None
    diff_slides = slide_diff.get("slides")
    if base_path and base_path.is_file() and actual_base_hash and current_pptx_hash and plan_hash:
        try:
            expected_diff = make_slide_diff(
                plan, snapshots_for_presentation(base_path), snapshots_for_presentation(presentation),
                actual_base_hash, current_pptx_hash, plan_hash,
            )
            if slide_diff != expected_diff:
                errors.append({"code": "slide_diff_content", "message": "slide diff does not match independently recomputed base/output OOXML snapshots, operations, and text diffs"})
        except (OSError, zipfile.BadZipFile, KeyError, ET.ParseError, ValueError, IndexError) as error:
            errors.append({"code": "slide_diff_recompute", "message": f"cannot independently recompute slide diff: {error}"})
    if not isinstance(diff_slides, list) or len(diff_slides) != len(plan.get("slides", [])):
        errors.append({"code": "slide_diff_pages", "message": "slide diff must contain one entry per planned slide"})

    version_history = load(output / "version_record.json", {})
    current_version = version_history.get("current") if isinstance(version_history, dict) else None
    if not isinstance(current_version, dict):
        errors.append({"code": "version_current", "message": "version record has no current version object"})
    else:
        version_expected = {
            "output_sha256": current_pptx_hash, "plan_sha256": plan_hash,
            "slide_diff_sha256": diff_hash, "base_sha256": actual_base_hash,
            "slide_count": len(plan.get("slides", [])), "version": build.get("version"),
        }
        for key, expected in version_expected.items():
            if current_version.get(key) != expected:
                errors.append({"code": "version_stale", "message": f"current version field {key} does not match the current build"})
    versions = version_history.get("versions", []) if isinstance(version_history, dict) else []
    if isinstance(versions, list):
        for entry in versions:
            if not isinstance(entry, dict) or not isinstance(entry.get("archive"), dict):
                continue
            archive = entry["archive"]
            archive_path = (output / str(archive.get("path", ""))).resolve()
            archived_pptx = archive_path / str(entry.get("presentation", ""))
            archived_plan = archive_path / "slide_plan.json"
            try:
                archive_path.relative_to((output / "versions").resolve())
            except ValueError:
                errors.append({"code": "version_archive_path", "message": f"archive for {entry.get('version')} escapes output/versions"})
                continue
            if not archived_pptx.is_file() or sha256(archived_pptx) != archive.get("output_sha256") or archive.get("output_sha256") != entry.get("output_sha256"):
                errors.append({"code": "version_archive_hash", "message": f"archived presentation for {entry.get('version')} is missing or does not match its recorded hash"})
            if not archived_plan.is_file() or sha256(archived_plan) != archive.get("plan_sha256") or archive.get("plan_sha256") != entry.get("plan_sha256"):
                errors.append({"code": "version_archive_plan", "message": f"archived plan for {entry.get('version')} is missing or does not match its recorded hash"})

    rendered_dir = output / "rendered"
    pdf_files = sorted(rendered_dir.glob("*.pdf")) if rendered_dir.is_dir() else []
    png_files = sorted(rendered_dir.glob("slide-*.png")) if rendered_dir.is_dir() else []
    if render.get("status") != "rendered_pending_visual_review":
        errors.append({"code": "render_status", "message": f"render status is {render.get('status', 'missing')}"})
    if render.get("source_pptx") and Path(str(render["source_pptx"])).resolve() != presentation:
        errors.append({"code": "render_source_path", "message": "render record points to a different PPTX"})
    if current_pptx_hash and render.get("source_sha256") != current_pptx_hash:
        errors.append({"code": "render_source_hash", "message": "rendered preview was not produced from the current PPTX"})
    if not pdf_files or not png_files:
        errors.append({"code": "preview_missing", "message": "real PDF and per-slide PNG previews are required"})
    if render.get("pptx_slide_count") != len(plan.get("slides", [])) or render.get("pdf_page_count") != len(plan.get("slides", [])):
        errors.append({"code": "render_page_count", "message": "PPTX/PDF page counts do not match the plan"})
    if render.get("png_count") != len(plan.get("slides", [])):
        errors.append({"code": "render_png_count", "message": "render record PNG count differs from plan"})
    current_pdf_hash = None
    current_pdf_path = None
    validated_png_paths: list[Path] = []
    render_artifacts = render.get("artifacts", [])
    if not isinstance(render_artifacts, list):
        errors.append({"code": "render_artifacts_schema", "message": "render record artifacts must be an array"})
        render_artifacts = []
    recorded_pdf_names = {Path(str(item.get("path", ""))).name for item in render_artifacts if isinstance(item, dict) and str(item.get("path", "")).lower().endswith(".pdf")}
    recorded_png_names = {Path(str(item.get("path", ""))).name for item in render_artifacts if isinstance(item, dict) and str(item.get("path", "")).lower().endswith(".png")}
    for artifact in render_artifacts:
        if not isinstance(artifact, dict):
            errors.append({"code": "render_artifact_schema", "message": "render artifact entry is not an object"})
            continue
        path = (rendered_dir / str(artifact.get("path", ""))).resolve()
        try:
            path.relative_to(rendered_dir.resolve())
        except ValueError:
            errors.append({"code": "render_artifact_path", "message": "render artifact escapes the rendered directory"})
            continue
        if not path.is_file() or path.stat().st_size == 0:
            errors.append({"code": "render_artifact", "message": f"missing/empty rendered artifact {path.name}"})
            continue
        artifact_valid = True
        actual_hash = sha256(path)
        if path.stat().st_size != artifact.get("size_bytes") or actual_hash != artifact.get("sha256"):
            errors.append({"code": "render_artifact_hash", "message": f"rendered artifact changed since rendering: {path.name}"})
            artifact_valid = False
        if path.suffix.lower() == ".pdf":
            if path.stem != presentation.stem:
                errors.append({"code": "render_pdf_stem", "message": f"rendered PDF does not match current presentation name: {path.name}"})
                artifact_valid = False
            if path.read_bytes()[:5] != b"%PDF-":
                errors.append({"code": "pdf_signature", "message": f"invalid PDF signature: {path.name}"})
                artifact_valid = False
            if artifact_valid:
                current_pdf_hash = actual_hash
                current_pdf_path = path
        if path.suffix.lower() == ".png":
            if path.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
                errors.append({"code": "png_signature", "message": f"invalid PNG signature: {path.name}"})
                artifact_valid = False
            if artifact_valid:
                validated_png_paths.append(path)
    if {path.name for path in pdf_files} != recorded_pdf_names or {path.name for path in png_files} != recorded_png_names:
        errors.append({"code": "render_artifact_set", "message": "on-disk PDF/PNG set differs from the current render record"})
    if current_pdf_path is None or len(validated_png_paths) != len(plan.get("slides", [])):
        errors.append({"code": "render_validated_artifacts", "message": "a hash-valid current PDF and one hash-valid PNG per slide are required"})

    visual_review, review_errors = visual_review_report(args.visual_review, len(plan.get("slides", [])), current_pptx_hash, current_pdf_hash)
    if args.status == "complete":
        errors.extend(review_errors)
    elif review_errors:
        limitations.append("Visual review is incomplete: " + "; ".join(item["code"] for item in review_errors))

    unresolved_fields = [field for field in declared if result.get(field) is None]
    if unresolved_fields and args.status != "complete":
        limitations.append("Unresolved output_contract fields: " + ", ".join(unresolved_fields))

    default_artifacts = {
        "presentation": presentation.name if presentation.exists() else None,
        "slide_plan": "slide_plan.json" if (output / "slide_plan.json").exists() else None,
        "slide_diff": "slide_diff.json" if (output / "slide_diff.json").exists() else None,
        "version_record": "version_record.json" if (output / "version_record.json").exists() else None,
        "evidence_map": "evidence_map.json" if (output / "evidence_map.json").exists() else None,
        "speaker_notes": "speaker_notes.md" if (output / "speaker_notes.md").exists() else None,
        "rendered_pdf": f"rendered/{current_pdf_path.name}" if current_pdf_path else None,
        "rendered_previews": [f"rendered/{path.name}" for path in sorted(validated_png_paths, key=lambda item: item.name)],
        "build_record": "build_record.json" if (output / "build_record.json").exists() else None,
        "render_record": "render_record.json" if (output / "render_record.json").exists() else None,
    }
    if "artifacts" not in declared_set:
        result["artifacts"] = default_artifacts
    if "sources" not in declared_set:
        result["sources"] = [
            {key: item.get(key) for key in ("id", "source_path", "pdf_page", "printed_page", "section", "object", "source_role", "evidence_type", "uncertainty")}
            for slide in plan.get("slides", []) for item in slide.get("evidence", [])
        ]
    generic_uncertainty = list(dict.fromkeys([
        *map(str, plan.get("uncertainty", [])), *limitations,
        *(map(str, values.get("uncertainty", [])) if isinstance(values, dict) and "uncertainty" not in declared_set and isinstance(values.get("uncertainty"), list) else []),
    ]))
    if "uncertainty" not in declared_set:
        result["uncertainty"] = generic_uncertainty
    if "limitations" not in declared_set:
        result["limitations"] = list(dict.fromkeys([
            *(values.get("limitations", []) if isinstance(values, dict) and isinstance(values.get("limitations"), list) else []),
            *limitations, *[item["message"] for item in errors],
        ]))
    if "changes" not in declared_set:
        result["changes"] = list(build.get("changes", []))
    if contains_secret(result):
        errors.append({"code": "credential_detected", "message": "credential-like content detected; token value intentionally not reported"})
    errors.extend(contract_errors(contract.get("raw"), declared, result, args.status == "complete"))

    fatal_deck_codes = {"pptx_missing", "pptx_unreadable", "zip_crc", "not_editable"}
    usable = presentation.exists() and not any(item.get("code") in fatal_deck_codes for item in deck["errors"])
    effective_status = args.status
    if not usable and effective_status != "failed":
        effective_status = "failed"
    elif errors and args.status == "complete":
        effective_status = "partial"
    result["status"] = effective_status
    validation_event = {
        "at": now(), "action": "validation", "requested_status": args.status,
        "result_status": effective_status, "error_count": len(errors), "warning_count": len(warnings),
    }
    if "changes" not in declared_set:
        result["changes"] = list(result.get("changes", [])) + [validation_event]
    validation = {
        "schema_version": "presentation-output-validation/v1", "checked_at": now(),
        "case_id": case_id, "requested_status": args.status, "effective_status": effective_status,
        "status": "failed" if errors else "passed_with_warnings" if warnings else "passed",
        "errors": errors, "warnings": warnings, "plan_validation": plan_validation,
        "pptx": deck, "visual_review": visual_review, "version": current_version,
        "slide_diff_summary": [
            {"slide_number": item.get("slide_number"), "slide_id": item.get("slide_id"), "operation": item.get("operation")}
            for item in diff_slides if isinstance(item, dict)
        ] if isinstance(diff_slides, list) else [],
        "scientific_quality_note": "File and rendering checks do not certify scientific correctness; claims require source review.",
    }
    dump(output / "validation.json", validation)
    dump(output / "result.json", result)
    run = load(output / "run_record.json", {"schema_version": "presentation-run-record/v1", "case_id": case_id, "events": []})
    run.update({
        "case_id": case_id, "status": effective_status, "finished_at": now(),
        "validation": "validation.json", "uncertainty": generic_uncertainty,
        "visual_review": args.visual_review.name if args.visual_review else None,
        "validation_event": validation_event,
    })
    run.setdefault("events", []).append({"at": now(), "action": "finalize", "status": effective_status, "errors": len(errors), "warnings": len(warnings)})
    dump(output / "run_record.json", run)
    print(json.dumps({
        "status": validation["status"], "requested_status": args.status,
        "effective_status": effective_status, "errors": errors, "warnings": warnings,
        "result": str(output / "result.json"),
    }, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

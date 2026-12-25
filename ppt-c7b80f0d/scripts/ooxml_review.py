#!/usr/bin/env python3
"""Standard-library OOXML snapshots, semantic template hashes, and slide diffs."""

from __future__ import annotations

import difflib
from functools import lru_cache
import hashlib
from pathlib import Path
import posixpath
from typing import Any
import xml.etree.ElementTree as ET
import zipfile


NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
}
RELATIONSHIP_ATTRIBUTES = {
    "{" + NS["r"] + "}id", "{" + NS["r"] + "}embed", "{" + NS["r"] + "}link",
}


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


def related_part(archive: zipfile.ZipFile, part: str, suffix: str) -> str | None:
    for rel in relationships(archive, part).values():
        if rel.get("TargetMode") != "External" and rel.get("Type", "").endswith("/" + suffix):
            return resolve_part(part, rel["Target"])
    return None


def _strip_serialization_whitespace(element: ET.Element) -> None:
    if len(element) and element.text is not None and not element.text.strip():
        element.text = None
    if element.tail is not None and not element.tail.strip():
        element.tail = None
    for child in element:
        _strip_serialization_whitespace(child)


@lru_cache(maxsize=4096)
def semantic_part_hash(archive: zipfile.ZipFile, part: str,
                       exclude_relationships: frozenset[str] = frozenset(),
                       seen: frozenset[str] = frozenset()) -> str:
    """Hash a part and its relationships, reusing repeated layout/theme work.

    ZipFile objects are hashable by identity. Cache entries therefore cannot
    confuse two packages, and repeated slides no longer rehash the same master,
    layout, theme, and media subgraphs.
    """
    data = archive.read(part)
    if not part.endswith((".xml", ".rels")):
        return hashlib.sha256(data).hexdigest()
    root = ET.fromstring(data)
    _strip_serialization_whitespace(root)
    rels = relationships(archive, part) if not part.endswith(".rels") else {}
    for element in root.iter():
        for attribute in list(element.attrib):
            if attribute not in RELATIONSHIP_ATTRIBUTES:
                continue
            rel = rels.get(element.attrib[attribute])
            if rel is None:
                continue
            kind = rel.get("Type", "").rsplit("/", 1)[-1]
            if kind in exclude_relationships:
                replacement = "excluded:" + kind
            elif rel.get("TargetMode") == "External":
                replacement = "external:" + rel.get("Target", "")
            else:
                target = resolve_part(part, rel["Target"])
                if target in seen:
                    replacement = "part:" + target
                else:
                    replacement = "sha256:" + semantic_part_hash(
                        archive, target, exclude_relationships, seen | {part, target}
                    )
            element.attrib[attribute] = replacement
    relationship_digests = []
    for rel in rels.values():
        kind = rel.get("Type", "").rsplit("/", 1)[-1]
        if kind in exclude_relationships:
            continue
        if rel.get("TargetMode") == "External":
            target_digest = "external:" + rel.get("Target", "")
        else:
            target = resolve_part(part, rel["Target"])
            target_digest = "part:" + target if target in seen else "sha256:" + semantic_part_hash(
                archive, target, exclude_relationships, seen | {part, target}
            )
        relationship_digests.append(rel.get("Type", "") + "=" + target_digest)
    canonical = ET.canonicalize(ET.tostring(root, encoding="unicode"), with_comments=False)
    canonical += "\n" + "\n".join(sorted(relationship_digests))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def notes_body(archive: zipfile.ZipFile, slide_part: str) -> str:
    notes_part = related_part(archive, slide_part, "notesSlide")
    if not notes_part or notes_part not in archive.namelist():
        return ""
    root = ET.fromstring(archive.read(notes_part))
    chunks: list[str] = []
    for shape in root.findall(".//p:sp", NS):
        placeholder = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
        if placeholder is not None and placeholder.attrib.get("type", "body") == "body":
            chunks.extend(node.text or "" for node in shape.findall(".//a:t", NS))
    return "\n".join(chunks).strip()


def snapshots_for_presentation(path: Path) -> list[dict[str, Any]]:
    with zipfile.ZipFile(path) as archive:
        snapshots = []
        for number, slide_part in enumerate(ordered_slides(archive), 1):
            root = ET.fromstring(archive.read(slide_part))
            text = "\n".join(node.text or "" for node in root.findall(".//a:t", NS)).strip()
            notes = notes_body(archive, slide_part)
            content_hash = semantic_part_hash(
                archive, slide_part, frozenset({"notesSlide", "slideLayout"})
            )
            layout_part = related_part(archive, slide_part, "slideLayout")
            layout_hash = semantic_part_hash(
                archive, layout_part, frozenset({"slideMaster"})
            ) if layout_part else None
            master_part = related_part(archive, layout_part, "slideMaster") if layout_part else None
            master_hash = semantic_part_hash(
                archive, master_part, frozenset({"slideLayout"})
            ) if master_part else None
            theme_hashes = []
            if master_part:
                for rel in relationships(archive, master_part).values():
                    if rel.get("TargetMode") != "External" and rel.get("Type", "").endswith("/theme"):
                        theme_hashes.append(semantic_part_hash(archive, resolve_part(master_part, rel["Target"])))
            visual_material = "\n".join([
                content_hash, layout_part or "", layout_hash or "", master_part or "", master_hash or "", *sorted(theme_hashes),
            ])
            shape_count = sum(len(root.findall(".//p:" + tag, NS)) for tag in ("sp", "pic", "graphicFrame", "grpSp", "cxnSp"))
            snapshots.append({
                "slide_number": number, "part": slide_part, "shape_count": shape_count,
                "text": text, "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "notes": notes, "notes_sha256": hashlib.sha256(notes.encode("utf-8")).hexdigest(),
                "content_sha256": content_hash, "layout_sha256": layout_hash,
                "master_sha256": master_hash, "theme_sha256": sorted(theme_hashes),
                "visual_sha256": hashlib.sha256(visual_material.encode("utf-8")).hexdigest(),
            })
        return snapshots


def template_part_hashes(path: Path) -> dict[str, str]:
    prefixes = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
    with zipfile.ZipFile(path) as archive:
        result = {}
        for name in sorted(archive.namelist()):
            if not name.startswith(prefixes) or not name.endswith(".xml"):
                continue
            excluded = frozenset({"slideLayout"}) if name.startswith("ppt/slideMasters/") else frozenset({"slideMaster"}) if name.startswith("ppt/slideLayouts/") else frozenset()
            result[name] = semantic_part_hash(archive, name, excluded)
        return result


def make_slide_diff(plan: dict[str, Any], before: list[dict[str, Any]], after: list[dict[str, Any]],
                    base_hash: str, output_hash: str, plan_hash: str) -> dict[str, Any]:
    adapting = plan.get("mode") == "adapt"
    plan_slides = plan.get("slides", []) if isinstance(plan.get("slides", []), list) else []
    rows = []
    used_before: set[int] = set()
    for index, current in enumerate(after):
        plan_slide = plan_slides[index] if index < len(plan_slides) and isinstance(plan_slides[index], dict) else {}
        source_number: int | None = None
        original = None
        if adapting:
            raw_source = plan_slide.get("source_slide", index + 1 if index < len(before) else 0)
            if isinstance(raw_source, int) and not isinstance(raw_source, bool) and 1 <= raw_source <= len(before):
                source_number = raw_source
                original = before[source_number - 1]
                used_before.add(source_number - 1)
        if original is None:
            operation = "added"
            text_diff: list[str] = []
        else:
            visuals_same = original["visual_sha256"] == current["visual_sha256"] and original["text_sha256"] == current["text_sha256"]
            notes_same = original["notes_sha256"] == current["notes_sha256"]
            operation = "unchanged" if visuals_same and notes_same else "notes_only" if visuals_same else "modified"
            text_diff = list(difflib.unified_diff(
                original["text"].splitlines(), current["text"].splitlines(),
                fromfile=f"before/slide-{source_number}", tofile=f"after/slide-{index + 1}", lineterm="",
            ))
        rows.append({
            "slide_number": index + 1, "slide_id": plan_slide.get("id"),
            "source_slide_number": source_number, "operation": operation,
            "before": original, "after": current, "text_unified_diff": text_diff,
        })
    removed = [slide for index, slide in enumerate(before) if adapting and index not in used_before]
    return {
        "schema_version": "slide-diff/v1", "case_id": plan.get("case_id"), "mode": plan.get("mode"),
        "base_sha256": base_hash, "output_sha256": output_hash, "plan_sha256": plan_hash,
        "base_slide_count": len(before), "output_slide_count": len(after),
        "slides": rows, "removed_starting_slides": removed,
        "note": "Semantic OOXML fingerprints cover text, formatting, groups, crops, related media/charts and inherited layout/theme; source_slide preserves identity through reorder/insert/delete; visual defects still require rendered-slide inspection.",
    }

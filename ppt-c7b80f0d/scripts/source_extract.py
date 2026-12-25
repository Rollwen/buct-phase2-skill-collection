#!/usr/bin/env python3
"""Extract selected PDF pages to reviewable text and full-page PNG evidence.

Uses an available PyMuPDF or Poppler installation; never installs dependencies.
The output is source material for inspection/cropping, not a slide preview or a
claim that text extraction succeeded on a scanned page.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def dump(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def parse_pages(specification: str) -> list[int]:
    """Parse a comma-separated set of 1-based pages and inclusive ranges."""
    pages: set[int] = set()
    for raw_part in specification.split(","):
        part = raw_part.strip()
        match = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", part)
        if not match:
            raise ValueError(f"invalid page specification: {raw_part!r}")
        first = int(match.group(1))
        last = int(match.group(2) or first)
        if first < 1 or last < first:
            raise ValueError(f"invalid page range: {raw_part!r}")
        if last - first > 199:
            raise ValueError("one range may contain at most 200 pages")
        pages.update(range(first, last + 1))
    if not pages:
        raise ValueError("at least one page is required")
    if len(pages) > 200:
        raise ValueError("at most 200 distinct pages may be extracted in one invocation")
    return sorted(pages)


def execute(command: list[str], timeout: int) -> dict[str, Any]:
    record: dict[str, Any] = {"command": command, "started_at": now()}
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        record.update({
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stdout_tail": completed.stdout[-8000:],
            "stderr_tail": completed.stderr[-4000:],
        })
    except (OSError, subprocess.TimeoutExpired) as error:
        record.update({"returncode": None, "error": str(error)})
    record["finished_at"] = now()
    return record


def pdf_page_count(path: Path, pdfinfo: str | None, timeout: int) -> tuple[int | None, dict[str, Any] | None]:
    if not pdfinfo:
        return None, None
    record = execute([pdfinfo, str(path)], timeout)
    match = re.search(r"^Pages:\s+(\d+)", record.get("stdout_tail", ""), re.M)
    return (int(match.group(1)) if record.get("returncode") == 0 and match else None), record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--pages", required=True, help="for example: 1,4-6,9")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--dpi", type=int, default=150)
    parser.add_argument("--timeout", type=int, default=60, help="per external command, seconds")
    args = parser.parse_args()
    if not 72 <= args.dpi <= 300:
        parser.error("--dpi must be between 72 and 300")
    if not 1 <= args.timeout <= 240:
        parser.error("--timeout must be between 1 and 240")
    try:
        pages = parse_pages(args.pages)
    except ValueError as error:
        parser.error(str(error))

    source = args.source.resolve()
    out = args.out.resolve()
    record_path = args.record.resolve()
    out.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "schema_version": "source-page-extraction/v1",
        "started_at": now(), "source": str(source),
        "source_sha256": sha256(source) if source.is_file() else None,
        "requested_pages": pages, "dpi": args.dpi, "status": "failed",
        "commands": [], "artifacts": [], "warnings": [],
        "note": "Full-page source images support evidence review and cropping; they are not PPT render previews.",
    }

    def finish(code: int) -> int:
        record["finished_at"] = now()
        dump(record_path, record)
        print(json.dumps({key: value for key, value in record.items() if key != "commands"}, ensure_ascii=False, indent=2))
        return code

    if not source.is_file() or source.suffix.lower() != ".pdf":
        record["error"] = "source must be an existing PDF file"
        return finish(2)

    pdftotext = shutil.which("pdftotext")
    pdftoppm = shutil.which("pdftoppm")
    pdfinfo = shutil.which("pdfinfo")
    use_fitz = importlib.util.find_spec("fitz") is not None
    record["tool_paths"] = {"PyMuPDF": use_fitz, "pdftotext": pdftotext, "pdftoppm": pdftoppm, "pdfinfo": pdfinfo}

    # A failed refresh must not reuse an older page image/text as current evidence.
    for page in pages:
        for suffix in (".png", ".txt"):
            target = out / f"page-{page:04d}{suffix}"
            if target.is_file() and not target.is_symlink():
                target.unlink()

    if not use_fitz and not pdftoppm:
        record["error"] = "PNG extraction requires PyMuPDF or pdftoppm; no source image was fabricated"
        return finish(2)

    page_count: int | None = None
    if not use_fitz:
        page_count, info = pdf_page_count(source, pdfinfo, args.timeout)
        if info:
            record["commands"].append(info)
    if page_count is not None:
        record["pdf_page_count"] = page_count
        outside = [page for page in pages if page > page_count]
        if outside:
            record["error"] = f"requested pages outside 1..{page_count}: {outside}"
            return finish(2)

    successful_pngs: set[int] = set()
    successful_text: set[int] = set()

    def add_artifact(path: Path, page: int, kind: str) -> None:
        record["artifacts"].append({
            "page": page, "kind": kind, "path": path.name,
            "size_bytes": path.stat().st_size, "sha256": sha256(path),
        })

    def save_text(page: int, text: str, extractor: str) -> None:
        target = out / f"page-{page:04d}.txt"
        target.write_text(text, encoding="utf-8")
        add_artifact(target, page, "text")
        if text.strip():
            successful_text.add(page)
        else:
            record["warnings"].append(f"page {page}: {extractor} returned no text; inspect the PNG/OCR if available")

    def check_png(page: int, target: Path) -> None:
        if not target.is_file() or target.stat().st_size < 8 or target.read_bytes()[:8] != PNG_SIGNATURE:
            record["warnings"].append(f"page {page}: renderer did not produce a valid PNG")
            return
        successful_pngs.add(page)
        add_artifact(target, page, "png")

    if use_fitz:
        try:
            import fitz  # type: ignore
            with fitz.open(source) as document:
                page_count = document.page_count
                record["pdf_page_count"] = page_count
                outside = [page for page in pages if page > page_count]
                if outside:
                    record["error"] = f"requested pages outside 1..{page_count}: {outside}"
                    return finish(2)
                for page in pages:
                    document_page = document[page - 1]
                    save_text(page, document_page.get_text("text"), "PyMuPDF")
                    target = out / f"page-{page:04d}.png"
                    document_page.get_pixmap(matrix=fitz.Matrix(args.dpi / 72, args.dpi / 72)).save(target)
                    check_png(page, target)
                record["commands"].append({"command": "PyMuPDF selected-page text and raster extraction", "returncode": 0, "pages": pages, "dpi": args.dpi})
        except Exception as error:
            record["error"] = f"PyMuPDF extraction failed: {error}"
            return finish(1)
    else:
        for page in pages:
            if pdftotext:
                extracted = execute([pdftotext, "-f", str(page), "-l", str(page), "-layout", str(source), "-"], args.timeout)
                full_text = extracted.pop("stdout", "")
                record["commands"].append(extracted)
                if extracted.get("returncode") == 0:
                    save_text(page, full_text, "pdftotext")
                else:
                    record["warnings"].append(f"page {page}: text extraction failed: {extracted.get('error') or extracted.get('stderr_tail') or 'unknown error'}")
            else:
                record["warnings"].append(f"page {page}: pdftotext unavailable; text was not extracted")
            target = out / f"page-{page:04d}.png"
            prefix = out / f"page-{page:04d}"
            raster = execute([pdftoppm, "-f", str(page), "-l", str(page), "-singlefile", "-png", "-r", str(args.dpi), str(source), str(prefix)], args.timeout) if pdftoppm else {"returncode": None, "error": "pdftoppm unavailable"}
            record["commands"].append(raster)
            if raster.get("returncode") == 0:
                check_png(page, target)
            else:
                record["warnings"].append(f"page {page}: PNG extraction failed: {raster.get('error') or raster.get('stderr_tail') or 'unknown error'}")

    record["extracted_png_pages"] = sorted(successful_pngs)
    record["pages_with_text"] = sorted(successful_text)
    if successful_pngs == set(pages):
        record["status"] = "extracted_with_warnings" if record["warnings"] else "extracted"
        code = 0
    elif successful_pngs:
        record["status"] = "partial"
        record["error"] = "only some requested pages produced valid PNGs"
        code = 1
    else:
        record["status"] = "failed"
        record["error"] = "no requested page produced a valid PNG"
        code = 1
    return finish(code)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Render a PPTX to a real PDF and per-slide PNGs, recording actual execution."""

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
import tempfile
from typing import Any
import zipfile

from run_state import invalidate_completion


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def dump(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pptx_slide_count(path: Path) -> int:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("ppt/presentation.xml").decode("utf-8")
    return len(re.findall(r"<p:sldId\b", xml))


def execute(command: list[str], timeout: int = 240) -> dict[str, Any]:
    record: dict[str, Any] = {"command": command, "started_at": now()}
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        record.update({
            "returncode": completed.returncode,
            "stdout_tail": completed.stdout[-4000:],
            "stderr_tail": completed.stderr[-4000:],
        })
    except (OSError, subprocess.TimeoutExpired) as error:
        record.update({"returncode": None, "error": str(error)})
    record["finished_at"] = now()
    return record


def version(executable: str, args: list[str] = ["--version"]) -> str:
    if not executable:
        return ""
    result = execute([executable, *args], timeout=15)
    output = (result.get("stdout_tail") or result.get("stderr_tail") or "").splitlines()
    return output[0][:500] if output else result.get("error", "")


def pdf_pages(path: Path, pdfinfo: str | None) -> tuple[int | None, dict[str, Any] | None]:
    if pdfinfo:
        record = execute([pdfinfo, str(path)], timeout=30)
        match = re.search(r"^Pages:\s+(\d+)", record.get("stdout_tail", ""), re.M)
        if record.get("returncode") == 0 and match:
            return int(match.group(1)), record
    if importlib.util.find_spec("fitz"):
        import fitz  # type: ignore
        with fitz.open(path) as document:
            return document.page_count, None
    return None, None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pptx", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--renderer", help="explicit soffice/libreoffice executable")
    parser.add_argument("--review-template", type=Path, help="write an unchecked, hash-bound visual-review scaffold after real rendering")
    parser.add_argument("--dpi", type=int, default=120)
    parser.add_argument("--timeout", type=int, default=240)
    args = parser.parse_args()
    if not 36 <= args.dpi <= 300:
        parser.error("--dpi must be between 36 and 300")
    if not 1 <= args.timeout <= 600:
        parser.error("--timeout must be between 1 and 600 seconds")
    pptx = args.pptx.resolve()
    out = args.out.resolve()
    record_path = args.record.resolve()
    out.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "schema_version": "presentation-render-record/v1", "started_at": now(),
        "status": "failed", "source_pptx": str(pptx),
        "source_sha256": sha256(pptx) if pptx.is_file() else None,
        "visual_inspection": "pending_agent_review", "commands": [], "artifacts": [],
    }

    invalidate_completion(record_path.parent, pptx, "render_started")
    def finish(code: int) -> int:
        record["finished_at"] = now()
        dump(record_path, record)
        if record["status"] != "rendered_pending_visual_review":
            invalidate_completion(record_path.parent, pptx, "render_failed", str(record.get("error") or "unknown rendering failure"))
        run_path = record_path.parent / "run_record.json"
        if run_path.exists():
            try:
                run = json.loads(run_path.read_text(encoding="utf-8-sig"))
                if not isinstance(run, dict):
                    raise ValueError("run record root is not an object")
            except (OSError, json.JSONDecodeError, ValueError) as error:
                run = {"schema_version": "presentation-run-record/v1", "events": [], "recovery_warning": f"Previous run record was unreadable: {error}"}
            events = run.get("events", []) if isinstance(run.get("events", []), list) else []
            run["events"] = [*events, {"at": now(), "action": "render", "status": record["status"], "error": record.get("error")}]
            run["render_record"] = record_path.name
            if record.get("pdffonts_output"):
                run["font_observations"] = [{"source": "pdffonts", "output": record["pdffonts_output"]}]
            dump(run_path, run)
        print(json.dumps({key: value for key, value in record.items() if key not in {"commands", "pdffonts_output"}}, ensure_ascii=False, indent=2))
        return code
    if not pptx.is_file() or pptx.suffix.lower() != ".pptx":
        record["error"] = "source PPTX is missing or has the wrong extension"
        return finish(2)
    try:
        expected = pptx_slide_count(pptx)
        record["pptx_slide_count"] = expected
    except (OSError, zipfile.BadZipFile, KeyError) as error:
        record["error"] = f"cannot inspect PPTX: {error}"
        return finish(2)

    renderer = args.renderer or shutil.which("soffice") or shutil.which("libreoffice")
    pdftoppm = shutil.which("pdftoppm")
    pdfinfo = shutil.which("pdfinfo")
    pdffonts = shutil.which("pdffonts")
    record["tool_paths"] = {"renderer": renderer, "pdftoppm": pdftoppm, "pdfinfo": pdfinfo, "pdffonts": pdffonts}
    record["versions"] = {
        "renderer": version(renderer) if renderer else "missing",
        "pdftoppm": version(pdftoppm, ["-v"]) if pdftoppm else "missing",
    }
    # Invalidate old previews before every render attempt, including a missing
    # renderer, so a failed refresh cannot leave apparently current stale files.
    pdf_path = out / (pptx.stem + ".pdf")
    for old in out.glob("*.pdf"):
        if old.is_file() and not old.is_symlink():
            old.unlink()
    for old in out.glob("slide-*.png"):
        if old.is_file() and not old.is_symlink():
            old.unlink()
    if not renderer:
        record["error"] = "LibreOffice-compatible renderer not found; no preview was generated"
        return finish(2)

    with tempfile.TemporaryDirectory(prefix="presentation-render-") as profile:
        profile_uri = Path(profile).resolve().as_uri()
        conversion = execute([
            renderer, f"-env:UserInstallation={profile_uri}", "--headless",
            "--convert-to", "pdf", "--outdir", str(out), str(pptx),
        ], timeout=args.timeout)
    record["commands"].append(conversion)
    if conversion.get("returncode") != 0 or not pdf_path.is_file() or pdf_path.stat().st_size < 5:
        record["error"] = "Office-to-PDF conversion failed or produced no PDF"
        return finish(1)
    if pdf_path.read_bytes()[:5] != b"%PDF-":
        record["error"] = "renderer output is not a PDF"
        return finish(1)

    try:
        pages, info_record = pdf_pages(pdf_path, pdfinfo)
    except Exception as error:
        record["error"] = f"PDF page inspection failed: {error}"
        return finish(1)
    if info_record:
        record["commands"].append(info_record)
    record["pdf_page_count"] = pages
    if pdffonts:
        fonts_record = execute([pdffonts, str(pdf_path)], timeout=30)
        record["commands"].append(fonts_record)
        record["pdffonts_output"] = fonts_record.get("stdout_tail", "")

    png_records: list[Path] = []
    if pdftoppm:
        prefix = out / "slide"
        raster = execute([pdftoppm, "-png", "-r", str(args.dpi), str(pdf_path), str(prefix)], timeout=args.timeout)
        record["commands"].append(raster)
        if raster.get("returncode") != 0:
            record["error"] = "PDF-to-PNG rendering failed"
            return finish(1)
        png_records = sorted(out.glob("slide-*.png"), key=lambda p: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", p.name)])
    elif importlib.util.find_spec("fitz"):
        try:
            import fitz  # type: ignore
            with fitz.open(pdf_path) as document:
                for index, page in enumerate(document, 1):
                    target = out / f"slide-{index}.png"
                    page.get_pixmap(matrix=fitz.Matrix(args.dpi / 72, args.dpi / 72)).save(target)
                    png_records.append(target)
            record["commands"].append({"command": "PyMuPDF rasterization", "returncode": 0, "dpi": args.dpi})
        except Exception as error:
            record["error"] = f"PyMuPDF rasterization failed: {error}"
            return finish(1)
    else:
        record["error"] = "PDF exists but no pdftoppm or PyMuPDF is available for PNG previews"
        return finish(2)

    for path in [pdf_path, *png_records]:
        if path.suffix.lower() == ".png" and path.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            record["error"] = f"invalid PNG: {path.name}"
            return finish(1)
        record["artifacts"].append({"path": path.name, "size_bytes": path.stat().st_size, "sha256": sha256(path)})
    record["png_count"] = len(png_records)
    record["pdf_sha256"] = sha256(pdf_path)
    if pages is None:
        record["error"] = "PDF page count could not be determined; rendering is not certified"
    elif pages != expected:
        record["error"] = f"PDF pages ({pages}) do not match PPTX slides ({expected})"
    elif len(png_records) != expected:
        record["error"] = f"PNG count ({len(png_records)}) does not match PPTX slides ({expected})"
    else:
        record["status"] = "rendered_pending_visual_review"
    if record["status"] == "rendered_pending_visual_review" and args.review_template:
        review_path = args.review_template.resolve()
        dump(review_path, {
            "status": "pending_actual_visual_inspection",
            "source_pptx_sha256": record["source_sha256"],
            "pdf_sha256": record["pdf_sha256"],
            "slides": [{"slide_number": number, "checked": False, "issues": []} for number in range(1, expected + 1)],
            "observations": "",
            "instruction": "Inspect every actual PNG; only then set status=reviewed, checked=true, and record real observations. Do not mark this scaffold reviewed automatically.",
        })
        record["visual_review_template"] = str(review_path)
    return finish(0 if record["status"] == "rendered_pending_visual_review" else 1)


if __name__ == "__main__":
    raise SystemExit(main())

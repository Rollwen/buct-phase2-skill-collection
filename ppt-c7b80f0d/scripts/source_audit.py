#!/usr/bin/env python3
"""Cached source-text extraction and conservative quote/number checks.

No package installation or network access is performed. PDF extraction uses an
available PyMuPDF or Poppler; unavailable extraction is reported, never guessed.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import unicodedata
from typing import Any


TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".xml", ".yaml", ".yml", ".toml"}
NUMBER_PATTERN = re.compile(
    r"(?<![\w.])[-+]?(?:"
    r"[nN]\s*=\s*\d+"
    r"|\d+(?:\.\d+)?(?:\s|-)?(?:[fF]old|[tT]imes)\b"
    r"|\d+\.\d+(?:[eE][-+]?\d+)?%?"
    r"|\d+(?:[eE][-+]?\d+)%?"
    r"|\d+%"
    r"|\d[\d,]*\s?(?:ms|min|s|h|cm|mm|µm|μm|nm|kg|mg|g|kPa|MPa|GPa|Pa|kHz|MHz|GHz|Hz|mV|V|mA|A|kW|W|kJ|J|mol|mM|µM|μM|nM|µL|μL|mL|L|K|°C|m)"
    r")(?![\w.])"
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalized(text: Any) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = value.translate(str.maketrans({"−": "-", "–": "-", "—": "-", "\u00ad": ""}))
    return re.sub(r"\s+", " ", value).strip()


def numeric_tokens(text: Any) -> list[str]:
    return list(dict.fromkeys(match.group(0).strip() for match in NUMBER_PATTERN.finditer(normalized(text))))


def numeric_token_present(token: Any, source_text: Any) -> bool:
    # Spacing around operators and before units/fold is typographic, not a new value.
    normalized_token = normalized(token)
    value = re.escape(normalized_token).replace(r"\ ", r"\s*")
    if re.search(r"(?:fold|times)$", normalized_token, re.I):
        value = value.replace(r"\-", r"[-\s]")
    return re.search(r"(?<![\w.])" + value + r"(?!(?:\w|\.\d))", normalized(source_text)) is not None


def block_text(block: dict[str, Any]) -> str:
    chunks: list[str] = []
    for key in ("text", "caption"):
        if block.get(key):
            chunks.append(str(block[key]))
    items = block.get("items", [])
    if isinstance(items, list):
        chunks.extend(str(item.get("text", "")) if isinstance(item, dict) else str(item) for item in items)
    for key in ("columns",):
        values = block.get(key, [])
        if isinstance(values, list):
            chunks.extend(str(value) for value in values)
    rows = block.get("rows", [])
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, list):
                chunks.extend(str(value) for value in row)
    return " ".join(chunks)


class SourceAuditor:
    def __init__(self, work: Path) -> None:
        self.cache_path = work / "source_text_cache.json"
        try:
            loaded = json.loads(self.cache_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            loaded = {}
        self.cache: dict[str, Any] = loaded.get("entries", {}) if isinstance(loaded, dict) and isinstance(loaded.get("entries", {}), dict) else {}
        self.hashes: dict[str, str] = {}
        self.failures: dict[str, dict[str, Any]] = {}
        self.dirty = False
        self.checks = 0
        self.unavailable = 0

    def source_hash(self, path: Path) -> str:
        key = str(path)
        if key not in self.hashes:
            self.hashes[key] = sha256(path)
        return self.hashes[key]

    def text_for(self, path: Path, pdf_page: Any = None) -> dict[str, Any]:
        """Return {status,text,extractor,error}; never fabricate source text."""
        if path.suffix.lower() in TEXT_SUFFIXES:
            try:
                if path.stat().st_size > 20 * 1024 * 1024:
                    return {"status": "unavailable", "text": "", "error": "text source exceeds 20MB audit limit"}
                return {"status": "ok", "text": path.read_text(encoding="utf-8-sig"), "extractor": "utf8"}
            except (OSError, UnicodeError) as error:
                return {"status": "unavailable", "text": "", "error": str(error)}
        if path.suffix.lower() != ".pdf":
            return {"status": "unavailable", "text": "", "error": "source audit supports UTF-8 text and PDF files"}
        if not isinstance(pdf_page, int) or isinstance(pdf_page, bool) or pdf_page < 1:
            return {"status": "unavailable", "text": "", "error": "a positive PDF page is required for text audit"}
        digest = self.source_hash(path)
        key = f"{digest}:page:{pdf_page}"
        cached = self.cache.get(key)
        if isinstance(cached, dict) and cached.get("status") in {"ok", "unavailable", "invalid_page"} and isinstance(cached.get("text", ""), str):
            return cached
        if key in self.failures:
            return self.failures[key]
        result = self._extract_pdf(path, pdf_page)
        # Cache negative extraction results too: repeated final validation must
        # not spend another 20 seconds on the same unreadable/scanned page.
        if not result.get("retryable"):
            self.cache[key] = result
            self.dirty = True
        if result.get("status") != "ok":
            self.failures[key] = result
            self.unavailable += 1
        return result

    def _extract_pdf(self, path: Path, page: int) -> dict[str, Any]:
        fitz_error = "PyMuPDF not installed"
        try:
            import fitz  # type: ignore
            with fitz.open(path) as document:
                if page > document.page_count:
                    return {"status": "invalid_page", "text": "", "error": f"PDF has {document.page_count} pages; requested {page}"}
                text = document[page - 1].get_text("text")
                if text.strip():
                    return {"status": "ok", "text": text, "extractor": "PyMuPDF"}
                fitz_error = "PyMuPDF extracted no page text (possible scanned PDF)"
        except ImportError:
            pass
        except Exception as error:
            fitz_error = str(error)
        executable = shutil.which("pdftotext")
        if executable:
            try:
                completed = subprocess.run(
                    [executable, "-f", str(page), "-l", str(page), "-layout", str(path), "-"],
                    capture_output=True, text=True, encoding="utf-8", timeout=20, check=False,
                )
                if completed.returncode == 0 and completed.stdout.strip():
                    return {"status": "ok", "text": completed.stdout, "extractor": "pdftotext"}
                if completed.returncode == 0:
                    error = "pdftotext extracted no page text (possible scanned PDF)"
                else:
                    error = (completed.stderr or completed.stdout or "pdftotext failed")[-500:]
            except subprocess.TimeoutExpired as error:
                return {"status": "unavailable", "text": "", "error": str(error), "retryable": True}
            except (OSError, UnicodeError) as error:
                return {"status": "unavailable", "text": "", "error": str(error), "retryable": True}
            return {"status": "unavailable", "text": "", "error": error}
        return {"status": "unavailable", "text": "", "error": f"PDF text extraction unavailable: {fitz_error}; pdftotext not found"}

    def quote_matches(self, quote: Any, source_text: Any) -> bool:
        expected = normalized(quote)
        return bool(expected) and expected in normalized(source_text)

    def finish(self) -> None:
        if not self.dirty:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        value = {"schema_version": "source-text-cache/v1", "entries": self.cache}
        temporary = self.cache_path.with_name(self.cache_path.name + ".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(self.cache_path)

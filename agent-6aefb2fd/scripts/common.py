#!/usr/bin/env python3
"""Shared, standard-library utilities for the auditable stage pipeline."""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from datetime import datetime, timezone
from typing import Any, Iterable

SCHEMA_VERSION = "1.0"
SKILL_VERSION = "1.0.0"
STAGES = ("import_profile", "clean", "statistics", "visualize", "report")


class PipelineError(ValueError):
    """An expected, explicitly reported pipeline or plan error."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def json_safe(value: Any) -> Any:
    """Convert values to strict JSON; non-finite numbers are never emitted."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if hasattr(value, "item"):
        try:
            return json_safe(value.item())
        except (TypeError, ValueError):
            pass
    return str(value)


def json_text(value: Any) -> str:
    return json.dumps(json_safe(value), ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def atomic_write_bytes(path: str | Path, data: bytes) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_write_text(path: str | Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def write_json(path: str | Path, value: Any) -> None:
    atomic_write_text(path, json_text(value))


def write_jsonl(path: str | Path, rows: Iterable[dict[str, Any]]) -> None:
    text = "".join(json.dumps(json_safe(row), ensure_ascii=False, allow_nan=False) + "\n" for row in rows)
    atomic_write_text(path, text)


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if line.strip():
                item = json.loads(line)
                if not isinstance(item, dict):
                    raise PipelineError(f"Expected an object at {path}:{line_number}")
                rows.append(item)
    return rows


def csv_text(columns: list[str], rows: Iterable[dict[str, Any]]) -> str:
    """Serialize CSV deterministically without pandas or locale dependence."""
    from io import StringIO

    buffer = StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([csv_value(row.get(column)) for column in columns])
    return buffer.getvalue()


def csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(json_safe(value), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return value


def read_csv_rows(path: str | Path) -> tuple[list[str], list[dict[str, str]]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise PipelineError(f"CSV has no header: {path}")
        columns = list(reader.fieldnames)
        rows = list(reader)
    return columns, rows


def resolve_path(raw: str | Path, base: str | Path) -> Path:
    path = Path(raw).expanduser()
    return path.resolve() if path.is_absolute() else (Path(base) / path).resolve()


def relative_path(path: str | Path, root: str | Path) -> str:
    return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()


def contract_field_names(contract: Any) -> list[str]:
    """Extract top-level fields from common output-contract encodings."""
    if contract is None:
        return []
    if isinstance(contract, str):
        return [contract]
    if isinstance(contract, list):
        names: list[str] = []
        for item in contract:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                name = item.get("name", item.get("field", item.get("key")))
                if isinstance(name, str):
                    names.append(name)
        return list(dict.fromkeys(names))
    if not isinstance(contract, dict):
        return []
    for key in ("properties", "fields"):
        fields = contract.get(key)
        if isinstance(fields, dict):
            return list(fields.keys())
        if isinstance(fields, list):
            return contract_field_names(fields)
    required = contract.get("required")
    if isinstance(required, list) and all(isinstance(item, str) for item in required):
        return list(required)
    metadata = {"description", "title", "version", "type", "additionalProperties", "$schema"}
    return [key for key in contract if key not in metadata]


DEFAULT_CONTRACT_MAP = {
    "case_id": "/case_id", "id": "/case_id", "status": "/status", "run_status": "/status",
    "summary": "/summary", "result": "/analysis_results", "results": "/analysis_results",
    "analysis_result": "/analysis_results", "analysis_results": "/analysis_results",
    "main_results": "/analysis_results", "statistics": "/statistics",
    "descriptive_statistics": "/descriptive_statistics", "evidence": "/sources",
    "source": "/sources", "sources": "/sources", "provenance": "/hashes", "hash": "/hashes",
    "hashes": "/hashes", "log": "/logs", "logs": "/logs", "uncertainty": "/uncertainty",
    "uncertainties": "/uncertainty", "limitations": "/uncertainty", "artifacts": "/artifacts",
    "outputs": "/artifacts", "quality": "/quality", "quality_checks": "/quality",
    "cleaning": "/cleaning", "change_records": "/change_records", "warnings": "/warnings",
    "figures": "/figures", "runtime": "/runtime", "profile": "/profile", "stages": "/stages",
    "checkpoints": "/checkpoints", "errors": "/errors", "failure": "/failure",
    "data_dictionary": "/data_dictionary", "design": "/design", "report": "/report",
}


def pointer_get(document: Any, pointer: str) -> Any:
    if pointer == "":
        return document
    if not pointer.startswith("/"):
        raise PipelineError(f"Contract mapping must be an RFC 6901 JSON pointer: {pointer!r}")
    current = document
    for raw_part in pointer[1:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise PipelineError(f"Contract mapping target does not exist: {pointer}")
    return current


def contract_mapping(plan: dict[str, Any], field: str) -> str | None:
    configured = plan.get("output_contract_mapping", {})
    if not isinstance(configured, dict):
        return None
    value = configured.get(field)
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("pointer"), str):
        return value["pointer"]
    return DEFAULT_CONTRACT_MAP.get(field)


def apply_contract_mapping(
    canonical: dict[str, Any], plan: dict[str, Any], case: dict[str, Any], allow_unmapped: bool = False,
) -> dict[str, Any]:
    result = copy.deepcopy(canonical)
    result["case_id"] = case.get("case_id", case.get("id"))
    unmapped: list[str] = []
    for field in contract_field_names(case.get("output_contract")):
        pointer = contract_mapping(plan, field)
        if pointer is None:
            unmapped.append(field)
            continue
        try:
            result[field] = copy.deepcopy(pointer_get(result, pointer))
        except PipelineError:
            if not allow_unmapped:
                raise
            unmapped.append(field)
    if unmapped:
        if not allow_unmapped:
            raise PipelineError("Unmapped or unavailable output_contract fields: " + ", ".join(unmapped))
        for field in unmapped:
            result[field] = {
                "status": "not_completed",
                "reason": "No valid mapped value was available; see failure, errors and logs.",
            }
    if case.get("output_contract") is not None:
        result["output_contract"] = copy.deepcopy(case["output_contract"])
    return result


def validate_query(query: str) -> None:
    """Fail closed on anything except one read-only SELECT/WITH statement."""
    stripped = query.strip()
    if not re.match(r"^(SELECT|WITH)\b", stripped, re.IGNORECASE):
        raise PipelineError("SQLite query must begin with SELECT or WITH.")
    body = stripped.rstrip(";")
    if ";" in body:
        raise PipelineError("SQLite query must contain exactly one statement.")
    forbidden = r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX)\b"
    if re.search(forbidden, body, re.IGNORECASE):
        raise PipelineError("SQLite query contains a forbidden non-read-only keyword.")
    if re.search(r"\b(load_extension|writefile|readfile)\s*\(", body, re.IGNORECASE):
        raise PipelineError("SQLite query contains a forbidden file/extension function.")


class EventLogger:
    """Append-only JSONL event log; one event per line, strict JSON."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def event(self, event: str, **details: Any) -> None:
        record = {"timestamp_utc": utc_now(), "event": event, **json_safe(details)}
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")

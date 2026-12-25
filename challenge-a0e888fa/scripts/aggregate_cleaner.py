#!/usr/bin/env python3
"""Deterministic, workorder-driven cleaning for published aggregate tables.

Python standard library only. Source files are never opened for writing.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import unicodedata
from collections import Counter, OrderedDict
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1.0"
ENGINE_VERSION = "1.0.0"
AUDIT_FIELDS = [
    "sequence", "table", "source_row", "field", "source_column", "raw_value",
    "output_value", "action", "rule", "reason",
]
ROW_AUDIT_FIELDS = [
    "table", "source_row", "source_locator", "normalized_key", "action",
    "reason", "duplicate_of",
]
DUP_FIELDS = [
    "table", "normalized_key", "source_rows", "survivor_row", "conflict", "action",
]
MAP_FIELDS = [
    "table", "source_row", "field", "mapping_type", "raw_value", "output_value",
    "rule", "reversibility",
]


class CleanError(Exception):
    """An expected input, configuration, or cleaning failure."""


def load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            return json.load(handle, object_pairs_hook=OrderedDict)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CleanError(f"Cannot read JSON {path}: {exc}") from exc


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_value(row.get(key, "")) for key in fields})


def csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def relative_posix(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def resolve_source(raw_path: str, config_path: Path, case_path: Path) -> Path:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        paths = [candidate]
    else:
        paths = [config_path.parent / candidate, case_path.parent / candidate]
        if Path("/input").is_dir():
            paths.append(Path("/input") / candidate)
    for path in paths:
        if path.is_file():
            return path.resolve()
    raise CleanError(f"Configured source does not exist or is not a file: {raw_path}")


def safe_output(output: Path, sources: list[Path]) -> None:
    output = output.resolve()
    input_root = Path("/input")
    if (output == Path(output.anchor) or str(output) in {"/app", "/input", "/app/work"}
            or output == input_root or input_root in output.parents):
        raise CleanError(f"Unsafe output directory: {output}")
    for source in sources:
        source = source.resolve()
        if output == source or output in source.parents:
            raise CleanError(f"Output may not contain or replace a source: {output} / {source}")


def prepare_staging(work: Path, output: Path, overwrite: bool) -> Path:
    if output.exists() and any(output.iterdir()) and not overwrite:
        raise CleanError(f"Output is non-empty; choose an empty directory or explicitly use --overwrite: {output}")
    if output.exists() and not output.is_dir():
        raise CleanError(f"Output exists and is not a directory: {output}")
    work.mkdir(parents=True, exist_ok=True)
    staging = work / f"aggregate-cleaner-staging-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    return staging


def promote(staging: Path, output: Path, overwrite: bool) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        if any(output.iterdir()) and not overwrite:
            raise CleanError(f"Refusing to replace non-empty output: {output}")
        shutil.rmtree(output)
    os.replace(str(staging), str(output))


def decimal_text(value: Decimal) -> str:
    if not value.is_finite():
        raise CleanError("NaN and Infinity are not valid decimal measurements")
    if value == 0:
        return "0"
    return format(value, "f")


def parse_decimal(value: str, separator: str = ".") -> Decimal:
    if separator not in {".", ","}:
        raise CleanError("decimal_separator must be '.' or ','")
    candidate = value.replace(separator, ".") if separator == "," else value
    if "," in candidate and separator == ".":
        raise CleanError(f"Thousands separators are not implicitly removed: {value!r}")
    try:
        parsed = Decimal(candidate)
    except InvalidOperation as exc:
        raise CleanError(f"Not a decimal: {value!r}") from exc
    if not parsed.is_finite():
        raise CleanError(f"Non-finite decimal is not accepted: {value!r}")
    return parsed


def exact_scaled(value: Decimal, factor: Decimal, offset: Decimal) -> Decimal:
    # Finite decimal multiplication/addition is exact with this derived precision.
    digits = len(value.as_tuple().digits) + len(factor.as_tuple().digits)
    places = max(0, -value.as_tuple().exponent) + max(0, -factor.as_tuple().exponent)
    integer_digits = max(1, value.adjusted() + factor.adjusted() + 2)
    addition_places = max(places, max(0, -offset.as_tuple().exponent))
    addition_integer = max(integer_digits, 1 if offset == 0 else offset.adjusted() + 1)
    precision = max(80, digits + 4, addition_integer + addition_places + 4)
    with localcontext() as context:
        context.prec = precision
        result = value * factor + offset
    return result


def normalize_key_text(value: str, operations: list[str]) -> str:
    result = value
    for operation in operations:
        if operation == "trim":
            result = result.strip()
        elif operation == "casefold":
            result = result.casefold()
        elif operation in {"NFC", "NFKC", "NFD", "NFKD"}:
            result = unicodedata.normalize(operation, result)
        else:
            raise CleanError(f"Unsupported duplicate-key normalization: {operation}")
    return result


def validate_config(config: dict[str, Any], case: dict[str, Any]) -> None:
    if config.get("schema_version") != SCHEMA_VERSION:
        raise CleanError(f"config schema_version must be {SCHEMA_VERSION!r}")
    tables = config.get("tables")
    if not isinstance(tables, list) or not tables:
        raise CleanError("config must contain at least one table")
    expected_case = config.get("expected_case_id")
    actual_case = case.get("case_id", case.get("id"))
    if expected_case is not None and expected_case != actual_case:
        raise CleanError(f"Case ID mismatch: expected {expected_case!r}, got {actual_case!r}")
    table_ids = set()
    for table in tables:
        tid = table.get("id")
        if not isinstance(tid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", tid):
            raise CleanError("Every table needs an id containing only letters, digits, '_' or '-'")
        if tid in table_ids:
            raise CleanError(f"Duplicate table id: {tid}")
        table_ids.add(tid)
        if table.get("format", "csv") not in {"csv", "sqlite"}:
            raise CleanError(f"Unsupported format for {tid}; use csv or sqlite")
        fields = table.get("fields")
        if not isinstance(fields, dict) or not fields:
            raise CleanError(f"Table {tid} needs a non-empty fields object")
        names = list(fields)
        if len(names) != len(set(names)):
            raise CleanError(f"Canonical field names must be unique in {tid}")
        for name, rule in fields.items():
            if not name or name.startswith("__") or "__status" in name or "__reason" in name or "__unit" in name:
                raise CleanError(f"Unsafe canonical field name: {name!r}")
            if not isinstance(rule, dict) or not isinstance(rule.get("source"), str):
                raise CleanError(f"Field {tid}.{name} needs a source column")
            if rule.get("type", "text") not in {"text", "decimal", "integer", "date"}:
                raise CleanError(f"Unsupported type for {tid}.{name}")
            if rule.get("invalid_action", "fail") not in {"fail", "null", "quarantine", "flag"}:
                raise CleanError(f"Unsupported invalid_action for {tid}.{name}")
            if rule.get("unknown_metric_action", "fail") not in {"fail", "null", "quarantine", "flag"}:
                raise CleanError(f"Unsupported unknown_metric_action for {tid}.{name}")
            if not isinstance(rule.get("missing_tokens", {}), dict):
                raise CleanError(f"missing_tokens must be an object for {tid}.{name}")
            for repair in rule.get("text_repairs", []):
                if not isinstance(repair, dict) or "from" not in repair or "to" not in repair:
                    raise CleanError(f"Invalid text repair for {tid}.{name}")
                if repair.get("mode", "exact") not in {"exact", "substring"}:
                    raise CleanError(f"Invalid text repair mode for {tid}.{name}")

            def validate_value_rule(value_rule: dict[str, Any], label: str) -> None:
                if value_rule.get("invalid_action", "fail") not in {"fail", "null", "quarantine", "flag"}:
                    raise CleanError(f"Unsupported invalid_action for {label}")
                if not isinstance(value_rule.get("missing_tokens", {}), dict):
                    raise CleanError(f"missing_tokens must be an object for {label}")
                units = value_rule.get("units")
                if units:
                    source_field = units.get("source_field")
                    if source_field and source_field not in fields:
                        raise CleanError(f"Unknown unit source field {tid}.{source_field}")
                    conversions = units.get("conversions")
                    if not isinstance(conversions, dict) or not conversions:
                        raise CleanError(f"Units for {label} need explicit conversions")
                    if not units.get("canonical"):
                        raise CleanError(f"Units for {label} need a canonical unit")
                    for unit, conversion in conversions.items():
                        factor = parse_decimal(str(conversion.get("factor", "1")))
                        if factor == 0:
                            raise CleanError(f"Zero unit factor is not reversible: {label} {unit}")
                        parse_decimal(str(conversion.get("offset", "0")))
                qc = value_rule.get("qc", {})
                if qc.get("minimum") is not None:
                    parse_decimal(str(qc["minimum"]))
                if qc.get("maximum") is not None:
                    parse_decimal(str(qc["maximum"]))

            validate_value_rule(rule, f"{tid}.{name}")
            by_metric = rule.get("by_metric", {})
            if not isinstance(by_metric, dict):
                raise CleanError(f"by_metric must be an object for {tid}.{name}")
            for metric, metric_rule in by_metric.items():
                if not isinstance(metric_rule, dict):
                    raise CleanError(f"Metric rule must be an object for {tid}.{name}.{metric}")
                validate_value_rule(metric_rule, f"{tid}.{name}.{metric}")
        key = table.get("key", [])
        if not isinstance(key, list) or any(field not in fields for field in key):
            raise CleanError(f"Table {tid} key fields must be declared fields")
        duplicates = table.get("duplicates", {})
        if duplicates.get("action", "fail") not in {"fail", "keep_first", "keep_last", "keep_all"}:
            raise CleanError(f"Unsupported duplicate action in {tid}")
        if duplicates.get("conflict_action", "fail") not in {"fail", "apply"}:
            raise CleanError(f"Unsupported duplicate conflict_action in {tid}")
        if duplicates.get("missing_key_action", "fail") not in {"fail", "quarantine"}:
            raise CleanError(f"Unsupported missing_key_action in {tid}")
        if duplicates.get("action", "fail") != "fail" and not key:
            raise CleanError(f"Duplicate handling in {tid} requires an explicit real key")
        if table.get("metric_field") and table["metric_field"] not in fields:
            raise CleanError(f"Unknown metric_field in {tid}")


def inspect_sqlite(path: Path) -> dict[str, Any]:
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        try:
            tables = []
            for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
                escaped = name.replace('"', '""')
                count = connection.execute(f'SELECT COUNT(*) FROM "{escaped}"').fetchone()[0]
                columns = [row[1] for row in connection.execute(f'PRAGMA table_info("{escaped}")')]
                tables.append({"table": name, "rows": count, "columns": columns})
            return {"tables": tables}
        finally:
            connection.close()
    except sqlite3.Error as exc:
        return {"error": str(exc)}


def inspect_command(args: argparse.Namespace) -> int:
    case_path = Path(args.case).resolve()
    case = load_json(case_path)
    root = Path(args.input_root).resolve() if args.input_root else case_path.parent
    files = []
    for path in sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: str(p)):
        record: dict[str, Any] = {
            "path": str(path), "size_bytes": path.stat().st_size, "sha256": sha256(path),
        }
        suffix = path.suffix.lower()
        if suffix in {".csv", ".tsv", ".txt"}:
            raw = path.read_bytes()
            record["nul_bytes"] = raw.count(b"\x00")
            encodings = []
            for encoding in ["utf-8-sig", "utf-8", "gb18030", "cp1252"]:
                try:
                    text = raw.decode(encoding, errors="strict")
                    item: dict[str, Any] = {"encoding": encoding, "decodes": True}
                    try:
                        item["sniffed_delimiter"] = csv.Sniffer().sniff(text[:65536], delimiters=",\t;|").delimiter
                    except csv.Error:
                        item["sniffed_delimiter"] = None
                    encodings.append(item)
                except (UnicodeError, LookupError):
                    encodings.append({"encoding": encoding, "decodes": False})
            record["encoding_trials"] = encodings
        if suffix in {".db", ".sqlite", ".sqlite3"}:
            record["sqlite"] = inspect_sqlite(path)
        files.append(record)
    result = {
        "case_id": case.get("case_id", case.get("id")),
        "output_contract": case.get("output_contract"),
        "input_root": str(root), "files": files,
        "note": "Inspection only: encoding candidates are not repair decisions. Read the workorder and dictionary.",
    }
    if args.out:
        write_json(Path(args.out), result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def sqlite_rows(table: dict[str, Any], path: Path) -> tuple[list[str], list[tuple[int, list[str], str]]]:
    query = table.get("query")
    name = table.get("table")
    if bool(query) == bool(name):
        raise CleanError(f"SQLite {table['id']} requires exactly one of table or query")
    if query:
        if not re.match(r"^\s*(SELECT|WITH)\b", str(query), re.IGNORECASE):
            raise CleanError("Only a read-only SELECT/WITH query is accepted")
        if ";" in str(query).rstrip().rstrip(";"):
            raise CleanError("Multiple SQLite statements are not accepted")
        statement = str(query)
        locator = "configured read-only query"
    else:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(name)):
            raise CleanError("SQLite table name must be a simple identifier; use an explicit query otherwise")
        statement = f'SELECT * FROM "{name}"'
        locator = str(name)
    try:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        connection.set_authorizer(sqlite_authorizer)
        try:
            cursor = connection.execute(statement)
            headers = [item[0] for item in cursor.description]
            rows = [(index, ["" if value is None else str(value) for value in row], locator)
                    for index, row in enumerate(cursor, 1)]
            return headers, rows
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise CleanError(f"SQLite read failed for {table['id']}: {exc}") from exc


def sqlite_authorizer(action: int, arg1: str | None, arg2: str | None, db: str | None, source: str | None) -> int:
    allowed = {
        sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
        sqlite3.SQLITE_RECURSIVE,
    }
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


def csv_rows(table: dict[str, Any], path: Path) -> tuple[list[str], list[tuple[int, list[str], str]], list[dict[str, Any]]]:
    encoding = table.get("encoding")
    if not encoding:
        raise CleanError(f"CSV {table['id']} requires an explicit encoding after inspection")
    try:
        raw = path.read_bytes()
        text = raw.decode(encoding, errors="strict")
    except (OSError, UnicodeError, LookupError) as exc:
        raise CleanError(f"Strict decoding failed for {path}: {exc}") from exc
    if "\x00" in text:
        raise CleanError(f"NUL character in delimited input {path}; no byte deletion was attempted")
    delimiter = table.get("delimiter", "auto")
    if delimiter == "\\t":
        delimiter = "\t"
    if delimiter == "auto":
        try:
            delimiter = csv.Sniffer().sniff(text[:65536], delimiters=",\t;|").delimiter
        except csv.Error as exc:
            raise CleanError(f"Delimiter detection failed for {path}; set delimiter explicitly") from exc
    if delimiter not in {",", "\t", ";", "|"}:
        raise CleanError(f"Unsupported delimiter for {table['id']}: {delimiter!r}")
    repairs = table.get("header_repairs", {})
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        headers = next(reader)
    except StopIteration as exc:
        raise CleanError(f"Empty table {path}") from exc
    except csv.Error as exc:
        raise CleanError(f"Malformed CSV header {path}: {exc}") from exc
    header_audit = []
    original_headers = list(headers)
    headers = [repairs.get(header, header) for header in headers]
    for index, (before, after) in enumerate(zip(original_headers, headers), 1):
        if before != after:
            header_audit.append({
                "table": table["id"], "source_row": 0, "field": "__header__",
                "source_column": f"column_{index}", "raw_value": before, "output_value": after,
                "action": "header_repair", "rule": "header_repairs", "reason": "explicit authorized mapping",
            })
    if any(not header for header in headers):
        raise CleanError(f"Empty header in {path}")
    if len(headers) != len(set(headers)):
        raise CleanError(f"Duplicate headers after authorized repairs in {path}")
    rows = []
    try:
        for values in reader:
            if not values or (len(values) == 1 and values[0] == ""):
                continue
            line = reader.line_num
            if len(values) != len(headers):
                raise CleanError(f"Row width mismatch in {path} at line {line}: expected {len(headers)}, got {len(values)}")
            rows.append((line, values, f"{path.name}:line:{line}"))
    except csv.Error as exc:
        raise CleanError(f"Malformed CSV {path} near line {reader.line_num}: {exc}") from exc
    return headers, rows, header_audit


def needs_status(rule: dict[str, Any]) -> bool:
    keys = {"text_repairs", "trim", "casefold", "unicode_normalization", "missing_tokens",
            "units", "qc", "date_formats", "by_metric", "decimal_separator"}
    return bool(rule.get("emit_status")) or any(key in rule for key in keys) or rule.get("type", "text") != "text"


def has_unit_rules(rule: dict[str, Any]) -> bool:
    return bool(rule.get("units")) or any(isinstance(item, dict) and item.get("units")
                                           for item in rule.get("by_metric", {}).values())


def effective_rule(rule: dict[str, Any], metric: str | None) -> tuple[dict[str, Any], bool]:
    base = {key: value for key, value in rule.items() if key != "by_metric"}
    by_metric = rule.get("by_metric")
    if not by_metric:
        return base, True
    if metric is not None and metric in by_metric:
        merged = dict(base)
        merged.update(by_metric[metric])
        return merged, True
    return base, False


def row_signature(row: dict[str, Any], key_fields: list[str]) -> str:
    values = {name: value for name, value in row["values"].items() if name not in key_fields}
    states = {name: value for name, value in row["statuses"].items() if name not in key_fields}
    reasons = {name: value for name, value in row["reasons"].items() if name not in key_fields}
    return json.dumps([values, states, reasons], ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def process_table(table: dict[str, Any], path: Path) -> dict[str, Any]:
    if table.get("format", "csv") == "sqlite":
        headers, raw_rows = sqlite_rows(table, path)
        header_audit: list[dict[str, Any]] = []
    else:
        headers, raw_rows, header_audit = csv_rows(table, path)
    if not raw_rows and not table.get("allow_empty", False):
        raise CleanError(f"Table {table['id']} contains headers but no data rows; set allow_empty only if authorized")
    fields: OrderedDict[str, dict[str, Any]] = OrderedDict(table["fields"])
    source_to_name = {rule["source"]: name for name, rule in fields.items()}
    if len(source_to_name) != len(fields):
        raise CleanError(f"Two canonical fields use the same source column in {table['id']}")
    missing_sources = [rule["source"] for rule in fields.values() if rule["source"] not in headers]
    if missing_sources:
        raise CleanError(f"Missing source columns in {table['id']}: {missing_sources}")
    unmapped = [header for header in headers if header not in source_to_name]
    unmapped_action = table.get("unmapped_columns", "preserve")
    if unmapped == []:
        pass
    elif unmapped_action == "fail":
        raise CleanError(f"Unmapped source columns in {table['id']}: {unmapped}")
    elif unmapped_action == "preserve":
        for header in unmapped:
            if header in fields or header.startswith("__"):
                raise CleanError(f"Cannot preserve colliding column {header!r}")
            fields[header] = {"source": header, "type": "text", "preserved_unmapped": True}
    elif unmapped_action != "drop_authorized":
        raise CleanError(f"Unknown unmapped_columns action: {unmapped_action}")
    source_to_name = {rule["source"]: name for name, rule in fields.items()}
    records = []
    audit = list(header_audit)
    for index, item in enumerate(audit, 1):
        item["sequence"] = index
    sequence = len(audit)

    def add_audit(record: dict[str, Any], field: str, raw: str, output: str, action: str,
                  rule: str, reason: str, source: str | None = None) -> None:
        nonlocal sequence
        sequence += 1
        audit.append({
            "sequence": sequence, "table": table["id"], "source_row": record["source_row"],
            "field": field, "source_column": source if source is not None else fields[field]["source"],
            "raw_value": raw, "output_value": output, "action": action, "rule": rule, "reason": reason,
        })

    # Unit labels and metric IDs must be storage-repaired before value interpretation.
    ordered_names = list(fields)
    priority = []
    if table.get("metric_field"):
        priority.append(table["metric_field"])
    for rule in fields.values():
        unit_rule_sets = [rule.get("units", {})]
        unit_rule_sets.extend(item.get("units", {}) for item in rule.get("by_metric", {}).values())
        for unit_rules in unit_rule_sets:
            unit_source = unit_rules.get("source_field")
            if unit_source:
                priority.append(unit_source)
    ordered_names = list(dict.fromkeys(priority + ordered_names))

    for source_row, values, locator in raw_rows:
        source_map = dict(zip(headers, values))
        record: dict[str, Any] = {
            "table": table["id"], "source_row": source_row, "source_locator": locator,
            "values": OrderedDict((name, source_map[rule["source"]]) for name, rule in fields.items()),
            "statuses": {}, "reasons": {}, "canonical_units": {}, "action": "cleaned", "row_reasons": [],
            "duplicate_of": "", "normalized_key": "",
        }
        for name in ordered_names:
            base_rule = fields[name]
            raw = record["values"][name]
            current = raw
            for repair in base_rule.get("text_repairs", []):
                before = current
                if repair.get("mode", "exact") == "exact":
                    current = repair["to"] if current == repair["from"] else current
                else:
                    current = current.replace(repair["from"], repair["to"])
                if current != before:
                    add_audit(record, name, before, current, "text_repair", "text_repairs", "explicit authorized storage/encoding mapping")
            if base_rule.get("trim"):
                before = current
                current = current.strip()
                if current != before:
                    add_audit(record, name, before, current, "trim", "trim", "authorized surrounding-whitespace removal")
            normalization = base_rule.get("unicode_normalization")
            if normalization:
                if normalization not in {"NFC", "NFKC", "NFD", "NFKD"}:
                    raise CleanError(f"Unsupported Unicode normalization: {normalization}")
                before = current
                current = unicodedata.normalize(normalization, current)
                if current != before:
                    add_audit(record, name, before, current, "unicode_normalization", "unicode_normalization", normalization)
            if base_rule.get("casefold"):
                before = current
                current = current.casefold()
                if current != before:
                    add_audit(record, name, before, current, "casefold", "casefold", "authorized output normalization")
            record["values"][name] = current
            record["statuses"].setdefault(name, "ok")
            record["reasons"].setdefault(name, "")

            metric = str(record["values"].get(table.get("metric_field"), "")) if table.get("metric_field") else None
            metric_field = table.get("metric_field")
            if (base_rule.get("by_metric") and metric_field in table.get("key", [])
                    and record["statuses"].get(metric_field) in {"missing", "invalid"}):
                reason = "metric key is missing/invalid; value interpretation deferred to authorized missing-key handling"
                add_audit(record, name, raw, "", "invalid_missing_metric", "key", reason)
                record["values"][name] = ""
                record["statuses"][name] = "invalid"
                record["reasons"][name] = reason
                continue
            rule, known_metric = effective_rule(base_rule, metric)
            if not known_metric:
                action = base_rule.get("unknown_metric_action", base_rule.get("invalid_action", "fail"))
                reason = f"metric {metric!r} has no explicit rule"
                if action == "fail":
                    raise CleanError(f"{table['id']} row {source_row} field {name}: {reason}")
                add_audit(record, name, raw, current if action == "flag" else "", "invalid_unknown_metric", "by_metric", reason)
                record["statuses"][name] = "invalid"
                record["reasons"][name] = reason
                record["values"][name] = current if action == "flag" else ""
                if action == "quarantine":
                    record["action"] = "quarantined"
                    record["row_reasons"].append(f"{name}:{reason}")
                continue

            if rule.get("units"):
                record["canonical_units"][name] = rule["units"]["canonical"]
            missing_tokens = rule.get("missing_tokens", {})
            if current in missing_tokens:
                reason = str(missing_tokens[current])
                add_audit(record, name, raw, "", "missing_authorized", "missing_tokens", reason)
                record["values"][name] = ""
                record["statuses"][name] = "missing"
                record["reasons"][name] = reason
                continue

            parsed: Decimal | None = None
            invalid_reason = None
            field_type = rule.get("type", "text")
            before_type_conversion = current
            try:
                if field_type in {"decimal", "integer"}:
                    parsed = parse_decimal(current, rule.get("decimal_separator", "."))
                    if field_type == "integer" and parsed != parsed.to_integral_value():
                        raise CleanError(f"Not an integer: {current!r}")
                    current = decimal_text(parsed)
                elif field_type == "date":
                    formats = rule.get("date_formats")
                    if not formats:
                        raise CleanError("date_formats must explicitly list accepted source formats")
                    parsed_date = None
                    for date_format in formats:
                        try:
                            parsed_date = datetime.strptime(current, date_format).date()
                            break
                        except ValueError:
                            pass
                    if parsed_date is None:
                        raise CleanError(f"Date does not match authorized formats: {current!r}")
                    current = parsed_date.strftime(rule.get("output_format", "%Y-%m-%d"))
            except CleanError as exc:
                invalid_reason = str(exc)
            if invalid_reason is None and current != before_type_conversion:
                action = "numeric_normalization" if field_type in {"decimal", "integer"} else "date_format"
                add_audit(record, name, before_type_conversion, current, action,
                          "type/date_formats", "explicit type or date output normalization")

            units = rule.get("units")
            unit_cfg = None
            if invalid_reason is None and units:
                source_unit_field = units.get("source_field")
                if source_unit_field:
                    source_unit = str(record["values"][source_unit_field])
                else:
                    source_unit = units.get("fixed_source_unit")
                if source_unit is None:
                    invalid_reason = "No source unit; unit inference is forbidden"
                else:
                    unit_cfg = units["conversions"].get(source_unit)
                    if unit_cfg is None:
                        invalid_reason = f"Unknown or unauthorized unit {source_unit!r}"
            if invalid_reason is None and unit_cfg is not None:
                if parsed is None:
                    invalid_reason = "Unit conversion requires a numeric decimal/integer field"
                else:
                    factor = parse_decimal(str(unit_cfg.get("factor", "1")))
                    offset = parse_decimal(str(unit_cfg.get("offset", "0")))
                    before = current
                    converted = exact_scaled(parsed, factor, offset)
                    current = decimal_text(converted)
                    parsed = converted
                    add_audit(record, name, before, current, "unit_conversion", "units.conversions", f"({before} * {factor}) + {offset}; canonical={units['canonical']}")
                    if record["statuses"][name] == "ok":
                        record["statuses"][name] = "converted"
                    source_unit_field = units.get("source_field")
                    if source_unit_field and record["values"][source_unit_field] != units["canonical"]:
                        unit_before = str(record["values"][source_unit_field])
                        record["values"][source_unit_field] = units["canonical"]
                        add_audit(record, source_unit_field, unit_before, units["canonical"], "unit_label", "units.canonical", "authorized canonical unit label")
                        if record["statuses"].get(source_unit_field) == "ok":
                            record["statuses"][source_unit_field] = "converted"
            if invalid_reason is None and parsed is not None and field_type in {"decimal", "integer"}:
                # A unit conversion can change the value; QC always uses the canonical value.
                current = decimal_text(parsed)
            if invalid_reason is None and current != raw and record["statuses"][name] == "ok":
                record["statuses"][name] = "normalized"

            qc = rule.get("qc", {})
            if invalid_reason is None and parsed is not None:
                minimum = parse_decimal(str(qc["minimum"])) if qc.get("minimum") is not None else None
                maximum = parse_decimal(str(qc["maximum"])) if qc.get("maximum") is not None else None
                if minimum is not None:
                    below = parsed < minimum if qc.get("include_minimum", True) else parsed <= minimum
                    if below:
                        invalid_reason = f"canonical value {parsed} violates minimum {minimum} (inclusive={qc.get('include_minimum', True)})"
                if maximum is not None:
                    above = parsed > maximum if qc.get("include_maximum", True) else parsed >= maximum
                    if above:
                        invalid_reason = f"canonical value {parsed} violates maximum {maximum} (inclusive={qc.get('include_maximum', True)})"
            allowed_values = rule.get("allowed_values")
            if invalid_reason is None and allowed_values is not None and current not in allowed_values:
                invalid_reason = f"Value {current!r} is not in the authorized allowed_values list"

            if invalid_reason is not None:
                action = rule.get("invalid_action", "fail")
                if action == "fail":
                    raise CleanError(f"{table['id']} row {source_row} field {name}: {invalid_reason}")
                output = current if action == "flag" else ""
                add_audit(record, name, raw, output, "invalid_" + action, "type/units/qc", invalid_reason)
                record["statuses"][name] = "invalid"
                record["reasons"][name] = invalid_reason
                record["values"][name] = output
                if action == "quarantine":
                    record["action"] = "quarantined"
                    record["row_reasons"].append(f"{name}:{invalid_reason}")
            else:
                record["values"][name] = current
        records.append(record)

    key_fields = table.get("key", [])
    duplicate_cfg = table.get("duplicates", {})
    normalizations = duplicate_cfg.get("normalize", {})
    groups: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for record in records:
        if record["action"] == "quarantined":
            continue
        if key_fields:
            parts = []
            missing = False
            for field in key_fields:
                value = str(record["values"][field])
                if value == "" or record["statuses"].get(field) in {"missing", "invalid"}:
                    missing = True
                operations = normalizations.get(field, [])
                parts.append(normalize_key_text(value, operations))
            if missing:
                action = duplicate_cfg.get("missing_key_action", "fail")
                if action == "fail":
                    raise CleanError(f"Missing/invalid key in {table['id']} row {record['source_row']}")
                record["action"] = "quarantined"
                record["row_reasons"].append("missing_or_invalid_key")
                continue
            key = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
            record["normalized_key"] = key
            groups.setdefault(key, []).append(record)

    duplicate_groups = []
    for key, grouped in groups.items():
        if len(grouped) < 2:
            continue
        action = duplicate_cfg.get("action", "fail")
        conflict = len({row_signature(row, key_fields) for row in grouped}) > 1
        rows = [str(row["source_row"]) for row in grouped]
        if action == "fail":
            raise CleanError(f"Unauthorized duplicate key in {table['id']}: {key}; rows {rows}")
        if conflict and duplicate_cfg.get("conflict_action", "fail") == "fail":
            raise CleanError(f"Conflicting duplicate key in {table['id']}: {key}; rows {rows}")
        if action == "keep_last":
            survivor = grouped[-1]
            rejected = grouped[:-1]
        elif action == "keep_first":
            survivor = grouped[0]
            rejected = grouped[1:]
        else:
            survivor = grouped[0]
            rejected = []
        for row in rejected:
            row["action"] = "quarantined"
            row["duplicate_of"] = str(survivor["source_row"])
            row["row_reasons"].append("duplicate_conflict_authorized_choice" if conflict else "duplicate_authorized_choice")
        duplicate_groups.append({
            "table": table["id"], "normalized_key": key, "source_rows": ";".join(rows),
            "survivor_row": survivor["source_row"] if action != "keep_all" else "",
            "conflict": conflict, "action": action,
        })

    output_fields = ["__source_table", "__source_row"] + list(fields)
    for name, rule in fields.items():
        if needs_status(rule):
            output_fields.extend([f"{name}__status", f"{name}__reason"])
        if has_unit_rules(rule):
            output_fields.append(f"{name}__unit")

    def flat(record: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {
            "__source_table": table["id"], "__source_row": record["source_row"],
        }
        result.update(record["values"])
        for name, rule in fields.items():
            if needs_status(rule):
                result[f"{name}__status"] = record["statuses"].get(name, "ok")
                result[f"{name}__reason"] = record["reasons"].get(name, "")
            if has_unit_rules(rule):
                result[f"{name}__unit"] = record["canonical_units"].get(name, "")
        return result

    cleaned = [flat(record) for record in records if record["action"] == "cleaned"]
    quarantine = []
    for record in records:
        if record["action"] == "quarantined":
            row = flat(record)
            row["__row_action"] = record["action"]
            row["__reason"] = ";".join(record["row_reasons"])
            row["__duplicate_of"] = record["duplicate_of"]
            quarantine.append(row)
    row_audit = [{
        "table": table["id"], "source_row": record["source_row"],
        "source_locator": record["source_locator"], "normalized_key": record["normalized_key"],
        "action": record["action"], "reason": ";".join(record["row_reasons"]),
        "duplicate_of": record["duplicate_of"],
    } for record in records]
    for item in audit:
        item.setdefault("sequence", 0)
    return {
        "id": table["id"], "source": path, "input_rows": len(raw_rows), "fields": output_fields,
        "data_fields": list(fields), "field_sources": {name: rule["source"] for name, rule in fields.items()},
        "cleaned": cleaned, "quarantine": quarantine, "audit": audit,
        "row_audit": row_audit, "duplicate_groups": duplicate_groups,
    }


def mapping_rows(audit: list[dict[str, Any]]) -> list[dict[str, Any]]:
    mappings = []
    for item in audit:
        if (item["raw_value"] == item["output_value"] and item["action"] != "unit_conversion"
                and not item["action"].startswith(("missing", "invalid"))):
            continue
        action = item["action"]
        if action == "unit_conversion":
            reversibility = "exact raw value retained; inverse=(cleaned-offset)/factor using the logged rule"
        elif action in {"text_repair", "header_repair", "unit_label"}:
            reversibility = "raw token and exact replacement retained in this mapping"
        elif action.startswith(("missing", "invalid")):
            reversibility = "no imputation; blank output retains raw source and reason in audit"
        else:
            reversibility = "raw value retained in this mapping and raw snapshot"
        mappings.append({
            "table": item["table"], "source_row": item["source_row"], "field": item["field"],
            "mapping_type": action, "raw_value": item["raw_value"], "output_value": item["output_value"],
            "rule": item["rule"], "reversibility": reversibility,
        })
    return mappings


def build_report(results: list[dict[str, Any]], staging: Path, case_id: Any) -> dict[str, Any]:
    tables = []
    all_checks = []
    total_cleaned = total_quarantined = total_input = 0
    action_counts = Counter()
    for result in results:
        tid = result["id"]
        cleaned_path = staging / f"cleaned_{tid}.csv"
        quarantine_path = staging / f"quarantine_{tid}.csv"
        audit_path = staging / f"value_audit_{tid}.csv"
        cleaned = read_csv_rows(cleaned_path)
        quarantined = read_csv_rows(quarantine_path)
        audit = read_csv_rows(audit_path)
        row_audit = read_csv_rows(staging / f"row_audit_{tid}.csv")
        counts = Counter(item["action"] for item in audit)
        action_counts.update(counts)
        input_rows = len(row_audit)
        check = input_rows == len(cleaned) + len(quarantined)
        unique_check = len({row["source_row"] for row in row_audit}) == input_rows
        all_checks.extend([check, unique_check])
        field_quality = []
        emitted_rows = cleaned + quarantined
        format_actions = {"text_repair", "trim", "casefold", "unicode_normalization",
                          "numeric_normalization", "date_format"}
        for field in result["data_fields"]:
            selected = [item for item in audit if item["field"] == field]
            field_counts = Counter(item["action"] for item in selected)
            missing = field_counts.get("missing_authorized", 0)
            invalid = sum(value for key, value in field_counts.items() if key.startswith("invalid_"))
            status_name = f"{field}__status"
            status_counts = Counter(row[status_name] for row in emitted_rows if status_name in row)
            field_quality.append(OrderedDict([
                ("field", field), ("source_column", result["field_sources"][field]),
                ("input_rows_denominator", input_rows),
                ("missing_cells", missing),
                ("missing_rate", missing / input_rows if input_rows else None),
                ("invalid_cells", invalid),
                ("unit_conversions", field_counts.get("unit_conversion", 0)),
                ("unit_label_changes", field_counts.get("unit_label", 0)),
                ("storage_or_format_changes", sum(field_counts.get(action, 0) for action in format_actions)),
                ("cleaned_nonblank_cells", sum(1 for row in cleaned if row.get(field, "") != "")),
                ("emitted_status_counts", dict(sorted(status_counts.items()))),
            ]))
        field_totals_check = (
            sum(item["missing_cells"] for item in field_quality) == counts.get("missing_authorized", 0)
            and sum(item["invalid_cells"] for item in field_quality)
                == sum(value for key, value in counts.items() if key.startswith("invalid_"))
            and sum(item["unit_conversions"] for item in field_quality) == counts.get("unit_conversion", 0)
        )
        all_checks.append(field_totals_check)
        tables.append(OrderedDict([
            ("table", tid), ("input_rows", input_rows), ("cleaned_rows", len(cleaned)),
            ("quarantined_rows", len(quarantined)), ("value_audit_rows", len(audit)),
            ("missing_cells", counts.get("missing_authorized", 0)),
            ("invalid_cells", sum(value for key, value in counts.items() if key.startswith("invalid_"))),
            ("unit_conversions", counts.get("unit_conversion", 0)),
            ("text_or_header_repairs", counts.get("text_repair", 0) + counts.get("header_repair", 0)),
            ("duplicate_groups", len(read_csv_rows(staging / f"duplicate_groups_{tid}.csv"))),
            ("duplicate_rows_quarantined", sum(1 for row in row_audit if row["duplicate_of"])),
            ("field_quality", field_quality),
            ("row_conservation_passed", check), ("source_row_uniqueness_passed", unique_check),
            ("field_totals_consistency_passed", field_totals_check),
        ]))
        total_cleaned += len(cleaned)
        total_quarantined += len(quarantined)
        total_input += input_rows
    return OrderedDict([
        ("schema_version", SCHEMA_VERSION), ("engine_version", ENGINE_VERSION),
        ("case_id", case_id), ("status", "success"),
        ("scope", "published aggregate-table transcription cleaning only; no population inference or imputation"),
        ("tables", tables),
        ("totals", OrderedDict([
            ("input_rows", total_input), ("cleaned_rows", total_cleaned),
            ("quarantined_rows", total_quarantined),
            ("missing_cells", action_counts.get("missing_authorized", 0)),
            ("invalid_cells", sum(value for key, value in action_counts.items() if key.startswith("invalid_"))),
            ("unit_conversions", action_counts.get("unit_conversion", 0)),
            ("text_or_header_repairs", action_counts.get("text_repair", 0) + action_counts.get("header_repair", 0)),
        ])),
        ("all_consistency_checks_passed", all(all_checks)),
        ("method_note", "Counts were obtained by reading the emitted CSV files; invalid/missing source values were never imputed."),
    ])


def write_sqlite(path: Path, results: list[dict[str, Any]], report: dict[str, Any]) -> None:
    connection = sqlite3.connect(str(path))
    try:
        for result in results:
            tid = re.sub(r"[^A-Za-z0-9_]", "_", result["id"])
            for kind, fields, rows in [
                ("cleaned", result["fields"], result["cleaned"]),
                ("quarantine", result["fields"] + ["__row_action", "__reason", "__duplicate_of"], result["quarantine"]),
                ("value_audit", AUDIT_FIELDS, result["audit"]),
                ("row_audit", ROW_AUDIT_FIELDS, result["row_audit"]),
            ]:
                name = f"{kind}_{tid}"
                quoted = ", ".join(f'"{field}" TEXT' for field in fields)
                connection.execute(f'CREATE TABLE "{name}" ({quoted})')
                placeholders = ",".join("?" for _ in fields)
                connection.executemany(
                    f'INSERT INTO "{name}" VALUES ({placeholders})',
                    [[csv_value(row.get(field, "")) for field in fields] for row in rows],
                )
        connection.execute("CREATE TABLE quality_report (json TEXT NOT NULL)")
        connection.execute("INSERT INTO quality_report VALUES (?)", (json.dumps(report, ensure_ascii=False),))
        connection.commit()
    finally:
        connection.close()


def semantic_value(key: str, shape: Any, context: dict[str, Any]) -> Any:
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    if normalized == "caseid":
        value: Any = context["case_id"]
    elif "status" in normalized:
        value = context["status"]
    elif "uncertain" in normalized or "limitation" in normalized:
        value = context["uncertainty"]
    elif "error" in normalized or "warning" in normalized:
        value = context["errors"]
    elif "source" in normalized or "provenance" in normalized:
        value = context["sources"]
    elif "change" in normalized or "audit" in normalized:
        value = context["changes"]
    elif "stat" in normalized or "count" in normalized or "summary" in normalized:
        value = context["statistics"]
    elif "report" in normalized or "quality" in normalized:
        value = "quality_report.json"
    elif "clean" in normalized and ("file" in normalized or "csv" in normalized or "path" in normalized):
        value = context["cleaned_paths"]
    elif "output" in normalized or "artifact" in normalized or "result" in normalized:
        value = context["outputs"]
    else:
        value = None
    if isinstance(shape, dict) and not isinstance(value, dict):
        return value if value is not None else {}
    if isinstance(shape, list) and not isinstance(value, list):
        if value is None:
            return []
        return [value]
    if isinstance(shape, str) and isinstance(value, list):
        return value[0] if value else ""
    if value is None:
        return None
    return value


def fill_contract(contract: Any, context: dict[str, Any], root: bool = True) -> dict[str, Any]:
    base = OrderedDict()
    if root:
        base.update([
            ("case_id", context["case_id"]), ("status", context["status"]),
            ("outputs", context["outputs"]), ("sources", context["sources"]),
            ("uncertainty", context["uncertainty"]), ("changes", context["changes"]),
            ("statistics", context["statistics"]), ("errors", context["errors"]),
        ])
    if isinstance(contract, dict):
        for key, shape in contract.items():
            if isinstance(shape, dict):
                if shape:
                    # Recurse unconditionally: no nested output_contract key may disappear.
                    base[key] = fill_contract(shape, context, root=False)
                else:
                    semantic = semantic_value(key, shape, context)
                    base[key] = semantic if isinstance(semantic, dict) else {}
            else:
                base[key] = semantic_value(key, shape, context)
    elif isinstance(contract, list):
        for key in contract:
            if isinstance(key, str):
                base[key] = semantic_value(key, None, context)
    if root:
        base["output_contract"] = contract
    return base


def refresh_manifest(staging: Path) -> None:
    manifest_path = staging / "manifest.json"
    old = load_json(manifest_path) if manifest_path.exists() else {}
    outputs = []
    for path in sorted(staging.rglob("*"), key=lambda p: str(p)):
        if path.is_file() and path != manifest_path:
            outputs.append({"path": relative_posix(path, staging), "size_bytes": path.stat().st_size,
                            "sha256": sha256(path)})
    old["generated_files"] = outputs
    write_json(manifest_path, old)


def execute_run(args: argparse.Namespace, staging: Path) -> dict[str, Any]:
    case_path = Path(args.case).resolve()
    config_path = Path(args.config).resolve()
    case = load_json(case_path)
    config = load_json(config_path)
    if not isinstance(case, dict) or not isinstance(config, dict):
        raise CleanError("case and config JSON roots must be objects")
    validate_config(config, case)
    case_id = case.get("case_id", case.get("id"))
    sources = [resolve_source(table["path"], config_path, case_path) for table in config["tables"]]
    safe_output(Path(args.output), sources + [case_path, config_path])
    if len(set(sources)) != len(sources):
        # A shared source is allowed only when explicitly acknowledged.
        if not config.get("allow_shared_source", False):
            raise CleanError("Two table definitions share a source; set allow_shared_source only if intentional")
    source_records = []
    used_names = set()
    for index, (table, source) in enumerate(zip(config["tables"], sources), 1):
        snapshot_name = f"source_{index:02d}_{source.name}"
        if snapshot_name in used_names:
            raise CleanError("Raw snapshot filename collision")
        used_names.add(snapshot_name)
        snapshot = staging / "raw_snapshot" / snapshot_name
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, snapshot)
        source_records.append({
            "table": table["id"], "original_path": str(source), "snapshot": relative_posix(snapshot, staging),
            "size_bytes": source.stat().st_size, "sha256": sha256(source),
        })
        if table.get("format") == "sqlite":
            for suffix in ["-wal", "-shm"]:
                companion = Path(str(source) + suffix)
                if companion.exists():
                    target = Path(str(snapshot) + suffix)
                    shutil.copyfile(companion, target)
    case_snapshot = staging / "raw_snapshot" / "case.json"
    shutil.copyfile(case_path, case_snapshot)
    write_json(staging / "rules_used.json", config)
    manifest = {
        "schema_version": SCHEMA_VERSION, "engine_version": ENGINE_VERSION, "case_id": case_id,
        "python_version": sys.version.split()[0], "case_sha256": sha256(case_path),
        "config_sha256": sha256(config_path), "inputs": source_records,
    }
    write_json(staging / "manifest.json", manifest)

    results = [process_table(table, source) for table, source in zip(config["tables"], sources)]
    for source, record in zip(sources, source_records):
        if sha256(source) != record["sha256"]:
            raise CleanError(f"Source changed during run: {source}")
    for result in results:
        tid = result["id"]
        write_csv(staging / f"cleaned_{tid}.csv", result["fields"], result["cleaned"])
        write_csv(staging / f"quarantine_{tid}.csv", result["fields"] + ["__row_action", "__reason", "__duplicate_of"], result["quarantine"])
        write_csv(staging / f"value_audit_{tid}.csv", AUDIT_FIELDS, result["audit"])
        write_csv(staging / f"row_audit_{tid}.csv", ROW_AUDIT_FIELDS, result["row_audit"])
        write_csv(staging / f"duplicate_groups_{tid}.csv", DUP_FIELDS, result["duplicate_groups"])
        write_csv(staging / f"mappings_{tid}.csv", MAP_FIELDS, mapping_rows(result["audit"]))
    report = build_report(results, staging, case_id)
    if not report["all_consistency_checks_passed"]:
        raise CleanError("Output-derived consistency check failed")
    write_json(staging / "quality_report.json", report)
    sqlite_output = config.get("output", {}).get("sqlite", False)
    if sqlite_output:
        write_sqlite(staging / "cleaned.sqlite", results, report)
    outputs = []
    cleaned_paths = []
    for result in results:
        tid = result["id"]
        cleaned_paths.append(f"cleaned_{tid}.csv")
        outputs.extend([
            {"kind": "cleaned_table", "table": tid, "path": f"cleaned_{tid}.csv"},
            {"kind": "quarantine", "table": tid, "path": f"quarantine_{tid}.csv"},
            {"kind": "field_audit", "table": tid, "path": f"value_audit_{tid}.csv"},
            {"kind": "row_audit", "table": tid, "path": f"row_audit_{tid}.csv"},
            {"kind": "reversible_mappings", "table": tid, "path": f"mappings_{tid}.csv"},
        ])
    outputs.append({"kind": "quality_report", "path": "quality_report.json"})
    if sqlite_output:
        outputs.append({"kind": "sqlite", "path": "cleaned.sqlite"})
    uncertainty = [
        "Only explicit dictionary/workorder rules were applied; unknown units, metrics, keys, and malformed storage were not inferred.",
        "No missing or invalid source value was imputed; blank cleaned cells require the accompanying status/reason and raw audit.",
    ]
    if case_id is None:
        uncertainty.append("The input case had no case_id/id; this remains unknown.")
    context = {
        "case_id": case_id, "status": "success", "outputs": outputs, "cleaned_paths": cleaned_paths,
        "sources": source_records, "uncertainty": uncertainty,
        "changes": {"rules": "rules_used.json", "field_audit": [f"value_audit_{r['id']}.csv" for r in results],
                    "row_audit": [f"row_audit_{r['id']}.csv" for r in results]},
        "statistics": report["totals"], "errors": [],
    }
    result_json = fill_contract(case.get("output_contract"), context)
    write_json(staging / "result.json", result_json)
    log = [
        f"engine_version={ENGINE_VERSION}", f"schema_version={SCHEMA_VERSION}",
        "source_mode=read_only", "imputation=disabled", "population_inference=not_performed",
        f"tables={len(results)}", f"input_rows={report['totals']['input_rows']}",
        f"cleaned_rows={report['totals']['cleaned_rows']}", f"quarantined_rows={report['totals']['quarantined_rows']}",
        "consistency_checks=passed",
    ]
    (staging / "run.log").write_text("\n".join(log) + "\n", encoding="utf-8", newline="\n")
    refresh_manifest(staging)
    return result_json


def write_failure(staging: Path, case_path: Path, exc: Exception) -> None:
    case: dict[str, Any] = {}
    try:
        loaded = load_json(case_path)
        if isinstance(loaded, dict):
            case = loaded
            snapshot = staging / "raw_snapshot" / "case.json"
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(case_path, snapshot)
    except Exception:
        pass
    error = {"type": type(exc).__name__, "message": str(exc)}
    write_json(staging / "error.json", error)
    context = {
        "case_id": case.get("case_id", case.get("id")), "status": "failed", "outputs": [],
        "sources": [], "uncertainty": ["Cleaning did not complete; no cleaned table is claimed."],
        "changes": {}, "statistics": {}, "errors": [error], "cleaned_paths": [],
    }
    write_json(staging / "result.json", fill_contract(case.get("output_contract"), context))
    (staging / "run.log").write_text(f"status=failed\nerror_type={type(exc).__name__}\nerror={exc}\n", encoding="utf-8", newline="\n")
    refresh_manifest(staging)


def run_command(args: argparse.Namespace) -> int:
    case_path = Path(args.case).resolve()
    output = Path(args.output).resolve()
    work = Path(args.work).resolve()
    staging = work / f"aggregate-cleaner-staging-{os.getpid()}"
    protected_sources: list[Path] = []
    try:
        # Resolve sources before any failure cleanup, so even failures cannot replace an input.
        preflight_case = load_json(case_path)
        preflight_config = load_json(Path(args.config).resolve())
        if isinstance(preflight_config, dict) and isinstance(preflight_config.get("tables"), list):
            for table in preflight_config["tables"]:
                if isinstance(table, dict) and isinstance(table.get("path"), str):
                    protected_sources.append(resolve_source(table["path"], Path(args.config).resolve(), case_path))
        protected_sources.extend([case_path, Path(args.config).resolve()])
        safe_output(output, protected_sources)
        staging = prepare_staging(work, output, args.overwrite)
        execute_run(args, staging)
        promote(staging, output, args.overwrite)
        print(f"SUCCESS: {output / 'result.json'}")
        return 0
    except Exception as exc:
        try:
            if not staging.exists():
                staging.mkdir(parents=True, exist_ok=True)
            write_failure(staging, case_path, exc)
            # Replace only an explicitly authorized old output; never touch source files.
            safe_output(output, protected_sources)
            promote(staging, output, args.overwrite)
        except Exception as nested:
            print(f"FAILURE: {exc}; additionally could not write failure result: {nested}", file=sys.stderr)
            return 2
        print(f"FAILURE: {exc}; see {output / 'result.json'}", file=sys.stderr)
        return 2


def verify_command(args: argparse.Namespace) -> int:
    output = Path(args.output).resolve()
    manifest = load_json(output / "manifest.json")
    errors = []
    for record in manifest.get("generated_files", []):
        path = output / record["path"]
        if not path.is_file():
            errors.append(f"missing:{record['path']}")
        elif sha256(path) != record["sha256"]:
            errors.append(f"hash_mismatch:{record['path']}")
    result = load_json(output / "result.json")
    if "case_id" not in result or "status" not in result:
        errors.append("result_missing_case_id_or_status")
    if result.get("status") == "success":
        report = load_json(output / "quality_report.json")
        if not report.get("all_consistency_checks_passed"):
            errors.append("quality_consistency_failed")
    verification = {"status": "passed" if not errors else "failed", "errors": errors,
                    "checked_files": len(manifest.get("generated_files", []))}
    print(json.dumps(verification, ensure_ascii=False, indent=2))
    return 0 if not errors else 2


def deep_merge_preserving(original: Any, updates: Any) -> Any:
    if isinstance(original, dict) and isinstance(updates, dict):
        result = OrderedDict(original)
        for key, value in updates.items():
            result[key] = deep_merge_preserving(result[key], value) if key in result else value
        return result
    return updates


def finalize_command(args: argparse.Namespace) -> int:
    output = Path(args.output).resolve()
    result_path = output / "result.json"
    result = load_json(result_path)
    updates = load_json(Path(args.updates).resolve())
    if not isinstance(result, dict) or not isinstance(updates, dict):
        raise CleanError("result and updates must be JSON objects")
    if "case_id" in updates and updates["case_id"] != result.get("case_id"):
        raise CleanError("Refusing to change case_id during finalization")
    contract = result.get("output_contract")
    finalized = deep_merge_preserving(result, updates)
    if isinstance(contract, dict):
        missing = [key for key in contract if key not in finalized]
        if missing:
            raise CleanError(f"Finalization dropped output_contract fields: {missing}")
    finalized["output_contract"] = contract
    write_json(result_path, finalized)
    refresh_manifest(output)
    print(f"FINALIZED: {result_path}")
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--version", action="version", version=ENGINE_VERSION)
    commands = root.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="Inventory files and test strict decoding without cleaning")
    inspect.add_argument("--case", required=True)
    inspect.add_argument("--input-root")
    inspect.add_argument("--out")
    inspect.set_defaults(func=inspect_command)
    run = commands.add_parser("run", help="Run an explicit dictionary/workorder configuration")
    run.add_argument("--case", required=True)
    run.add_argument("--config", required=True)
    run.add_argument("--output", required=True)
    run.add_argument("--work", required=True)
    run.add_argument("--overwrite", action="store_true")
    run.set_defaults(func=run_command)
    verify = commands.add_parser("verify", help="Verify result contract basics, output hashes and QC consistency")
    verify.add_argument("--output", required=True)
    verify.set_defaults(func=verify_command)
    finalize = commands.add_parser("finalize", help="Merge actual case-specific results without dropping contract fields")
    finalize.add_argument("--output", required=True)
    finalize.add_argument("--updates", required=True)
    finalize.set_defaults(func=finalize_command)
    return root


def main() -> int:
    args = parser().parse_args()
    try:
        return args.func(args)
    except CleanError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

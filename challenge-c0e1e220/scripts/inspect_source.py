#!/usr/bin/env python3
"""Inspect CSV/SQLite structure without computing statistics or selecting tests.

Uses only the Python standard library. Values shown are short raw schema examples,
not a cleaned dataset or an analysis result. Full analysis remains plan-driven.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def inspect_csv(path: Path, encoding: str, delimiter: str, sample_rows: int) -> dict[str, Any]:
    with path.open("r", encoding=encoding, newline="") as handle:
        reader = csv.reader(handle, delimiter=delimiter)
        try:
            columns = next(reader)
        except StopIteration as error:
            raise ValueError("CSV has no header row.") from error
        if not columns or any(not column.strip() for column in columns):
            raise ValueError("CSV header contains an empty column name.")
        if len(set(columns)) != len(columns):
            raise ValueError("CSV header contains duplicate column names.")
        samples = [dict(zip(columns, row)) for _, row in zip(range(sample_rows), reader)]
    return {
        "type": "csv", "path": str(path), "sha256": sha256_file(path),
        "columns": [{"name": name, "declared_source_type": "untyped CSV text"} for name in columns],
        "raw_schema_examples": samples,
        "note": "Examples support dictionary construction only. No types, units, cleaning, tests or scientific answers are inferred."
    }


def inspect_sqlite(path: Path, sample_rows: int) -> dict[str, Any]:
    if not path.is_file():
        raise ValueError(f"SQLite database does not exist: {path}")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only = ON")
        table_names = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()]
        tables = []
        for table in table_names:
            quoted = table.replace('"', '""')
            info = connection.execute(f'PRAGMA table_info("{quoted}")').fetchall()
            columns = [
                {"cid": row[0], "name": row[1], "declared_source_type": row[2],
                 "not_null": bool(row[3]), "default": row[4], "primary_key_position": row[5]}
                for row in info
            ]
            names = [row[1] for row in info]
            rows = []
            if names:
                cursor = connection.execute(f'SELECT * FROM "{quoted}" LIMIT ?', (sample_rows,))
                rows = [dict(zip(names, row)) for row in cursor.fetchall()]
            tables.append({"name": table, "columns": columns, "raw_schema_examples": rows})
        return {
            "type": "sqlite", "path": str(path), "sha256": sha256_file(path), "tables": tables,
            "note": "Read-only structural inventory. Examples are not statistical findings; verify units and semantics from the supplied dictionary/task."
        }
    finally:
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv")
    source.add_argument("--sqlite")
    parser.add_argument("--encoding", default="utf-8-sig")
    parser.add_argument("--delimiter", default=",")
    parser.add_argument("--sample-rows", type=int, default=5)
    parser.add_argument("--output", help="Optional UTF-8 JSON inventory path")
    args = parser.parse_args()
    if not 0 <= args.sample_rows <= 20:
        parser.error("--sample-rows must be between 0 and 20")
    try:
        if args.csv:
            report = inspect_csv(Path(args.csv).resolve(), args.encoding, args.delimiter, args.sample_rows)
        else:
            report = inspect_sqlite(Path(args.sqlite).resolve(), args.sample_rows)
        text = json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
        if args.output:
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text, encoding="utf-8", newline="\n")
        print(text, end="")
        return 0
    except Exception as error:
        print(f"Source inspection failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

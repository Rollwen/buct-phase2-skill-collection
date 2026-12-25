#!/usr/bin/env python3
"""Initialize an honest case workspace without interpreting scientific content."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def write_json(path: Path, value: Any, *, overwrite: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not overwrite:
        return
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def find_named_value(value: Any, name: str, trail: str = "$") -> tuple[Any, str] | None:
    if isinstance(value, dict):
        if name in value:
            return value[name], trail + "." + name
        for key, child in value.items():
            found = find_named_value(child, name, trail + "." + str(key))
            if found is not None:
                return found
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found = find_named_value(child, name, f"{trail}[{index}]")
            if found is not None:
                return found
    return None


def find_case_id(case: Any) -> Any:
    if isinstance(case, dict):
        if "case_id" in case and case["case_id"] not in (None, ""):
            return case["case_id"]
        for key in ("case", "input", "metadata"):
            if key in case:
                found = find_case_id(case[key])
                if found not in (None, ""):
                    return found
    return None


def field_name(item: Any) -> str | None:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("name", "key", "id", "field", "path"):
            if isinstance(item.get(key), str):
                return item[key]
    return None


def contract_fields(contract: Any) -> list[str]:
    """Extract declared field names while leaving the raw contract authoritative."""
    if isinstance(contract, list):
        return list(dict.fromkeys(filter(None, (field_name(x) for x in contract))))
    if not isinstance(contract, dict):
        return []
    if isinstance(contract.get("properties"), dict):
        return list(contract["properties"].keys())
    if "fields" in contract:
        fields = contract["fields"]
        if isinstance(fields, dict):
            return list(fields.keys())
        if isinstance(fields, list):
            return list(dict.fromkeys(filter(None, (field_name(x) for x in fields))))
    if isinstance(contract.get("required"), list) and all(
        isinstance(x, str) for x in contract["required"]
    ):
        return list(dict.fromkeys(contract["required"]))
    reserved = {
        "$schema", "$id", "title", "description", "instructions", "notes",
        "type", "version", "schema_version", "additionalProperties", "required",
    }
    return [key for key in contract if key not in reserved]


def inventory(root: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        stat = path.stat()
        records.append(
            {
                "path": path.relative_to(root).as_posix(),
                "size_bytes": stat.st_size,
                "sha256": sha256_file(path),
                "suffix": path.suffix.lower(),
            }
        )
    return records


def command_record(executable: str, args: list[str]) -> dict[str, Any]:
    resolved = shutil.which(executable)
    record: dict[str, Any] = {"name": executable, "path": resolved}
    if not resolved:
        record["status"] = "missing"
        return record
    try:
        completed = subprocess.run(
            [resolved, *args], capture_output=True, text=True, timeout=10, check=False
        )
        output = (completed.stdout or completed.stderr).strip().splitlines()
        record.update(
            {
                "status": "present" if completed.returncode == 0 else "error",
                "returncode": completed.returncode,
                "version_output": output[0][:500] if output else "",
            }
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        record.update({"status": "error", "error": str(error)})
    return record


def environment_report(input_root: Path) -> dict[str, Any]:
    modules = {}
    for name in ("pptx", "PIL", "fitz", "pypdf", "pdfplumber", "lxml"):
        available = importlib.util.find_spec(name) is not None
        version = None
        if available:
            distributions = {
                "pptx": "python-pptx", "PIL": "Pillow", "fitz": "PyMuPDF",
                "pypdf": "pypdf", "pdfplumber": "pdfplumber", "lxml": "lxml",
            }
            try:
                version = importlib.metadata.version(distributions[name])
            except importlib.metadata.PackageNotFoundError:
                pass
        modules[name] = {"available": available, "version": version}
    command_specs = (
        ("soffice", ["--version"]), ("libreoffice", ["--version"]),
        ("pdftotext", ["-v"]), ("pdftoppm", ["-v"]), ("pdfinfo", ["-v"]),
        ("tesseract", ["--version"]), ("fc-list", ["--version"]),
    )
    # Missing or slow tools must not consume the case budget serially.
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {name: pool.submit(command_record, name, args) for name, args in command_specs}
        commands = {name: future.result() for name, future in futures.items()}
    candidates = [
        input_root / "environment" / "resources.yaml",
        input_root / "resources.yaml",
        Path("/app/environment/resources.yaml"),
    ]
    resources = next((p for p in candidates if p.is_file()), None)
    return {
        "schema_version": "presentation-environment/v1",
        "recorded_at": utc_now(),
        "python": sys.version,
        "platform": platform.platform(),
        "modules": modules,
        "commands": commands,
        "resources_manifest": str(resources) if resources else None,
        "note": "Presence checks only; no scientific or rendering success is implied.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    input_root = args.input.resolve()
    work = args.work.resolve()
    output = args.output.resolve()
    case_path = input_root / "case.json"
    task_path = input_root / "task.md"
    if not case_path.is_file() or not task_path.is_file():
        parser.error("both case.json and task.md must exist under --input")
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)

    case = load_json(case_path)
    case_id = find_case_id(case)
    if case_id in (None, ""):
        raise SystemExit("case_id is missing from case.json; refusing to synthesize one")
    task_text = task_path.read_text(encoding="utf-8-sig")
    files = inventory(input_root)
    env = environment_report(input_root)
    found_contract = find_named_value(case, "output_contract")
    raw_contract = found_contract[0] if found_contract else None
    contract_path = found_contract[1] if found_contract else None
    fields = contract_fields(raw_contract)

    write_json(work / "input_inventory.json", {
        "schema_version": "input-inventory/v1", "case_id": case_id,
        "input_root": str(input_root), "files": files,
    })
    write_json(output / "input_manifest.json", {
        "schema_version": "input-inventory/v1", "case_id": case_id, "files": files,
    })
    write_json(work / "environment.json", env)
    write_json(work / "case_brief.json", {
        "schema_version": "case-brief/v1", "case_id": case_id,
        "case_top_level_keys": list(case.keys()) if isinstance(case, dict) else [],
        "task_markdown": task_text,
        "output_contract_path": contract_path,
        "declared_output_fields": fields,
        "instruction": "Derive mode, audience, duration, slide count, filenames and source rules from the actual task text; no constraint has been inferred here.",
    })
    write_json(work / "contract.json", {
        "schema_version": "raw-output-contract/v1", "case_id": case_id,
        "json_path": contract_path, "raw": raw_contract, "declared_fields": fields,
    })
    # Contract values are case-specific; never carry stale values into a new
    # bootstrap. The agent fills them again from the current case/artifacts.
    write_json(work / "result_values.json", {name: None for name in fields})
    write_json(work / "source_ledger.json", {
        "schema_version": "source-ledger/v1", "case_id": case_id, "entries": [],
    }, overwrite=False)

    if env["resources_manifest"]:
        resource_path = Path(env["resources_manifest"])
        (work / "resources.yaml").write_text(
            resource_path.read_text(encoding="utf-8-sig"), encoding="utf-8"
        )

    initial_result = {name: None for name in fields}
    initial_result.update({"case_id": case_id, "status": "partial"})
    generic_initial = {
        "artifacts": {},
        "sources": [],
        "uncertainty": ["Pipeline initialized; case execution is incomplete."],
        "changes": [{"at": utc_now(), "action": "bootstrap", "detail": "Inventory and contract recorded; no presentation claim made."}],
    }
    for name, value in generic_initial.items():
        if name not in fields:
            initial_result[name] = value
    # A new bootstrap always invalidates any stale completion from an earlier
    # attempt in the same directory; useful artifacts remain untouched.
    write_json(output / "result.json", initial_result)
    write_json(output / "run_record.json", {
        "schema_version": "presentation-run-record/v1", "case_id": case_id,
        "status": "partial", "started_at": utc_now(), "environment": env,
        "events": [{"at": utc_now(), "action": "bootstrap", "status": "partial"}],
        "font_observations": [], "uncertainty": ["Run has not been completed."],
    })
    print(json.dumps({
        "status": "initialized", "case_id": case_id,
        "input_files": len(files), "declared_output_fields": fields,
        "work": str(work), "output": str(output),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

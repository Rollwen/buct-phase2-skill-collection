#!/usr/bin/env python3
"""Atomically invalidate stale completion state when a build or render changes."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import zipfile


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load(path: Path) -> Any:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}


def dump(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def usable_presentation(path: Path | None) -> bool:
    if path is None or not path.is_file() or not zipfile.is_zipfile(path):
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            return {"[Content_Types].xml", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"}.issubset(names)
    except (OSError, zipfile.BadZipFile):
        return False


def invalidate_completion(output_dir: Path, presentation: Path | None, action: str, error: str | None = None) -> str:
    status = "partial" if usable_presentation(presentation) else "failed"
    event = {"at": now(), "action": action, "status": status}
    if error:
        event["error"] = error
    result_path = output_dir / "result.json"
    result = load(result_path)
    if not isinstance(result, dict):
        result = {}
    result["status"] = status
    result["last_runtime_event"] = event
    if error:
        message = f"{action}: {error}"
        if isinstance(result.get("limitations"), list):
            result["limitations"] = list(dict.fromkeys([*result["limitations"], message]))
        elif "limitations" not in result:
            result["limitations"] = [message]
    dump(result_path, result)

    validation_path = output_dir / "validation.json"
    validation = load(validation_path)
    if not isinstance(validation, dict):
        validation = {}
    validation.update({
        "checked_at": now(), "status": "failed", "effective_status": status,
        "stale": True, "stale_reason": event,
    })
    validation_errors = validation.get("errors") if isinstance(validation.get("errors"), list) else []
    validation["errors"] = [*validation_errors, {"code": "stale_validation", "message": f"Prior validation is stale after {action}. Re-run final validation."}]
    dump(validation_path, validation)

    run_path = output_dir / "run_record.json"
    run = load(run_path)
    if not isinstance(run, dict):
        run = {}
    run["status"] = status
    run["finished_at"] = now()
    events = run.get("events") if isinstance(run.get("events"), list) else []
    run["events"] = [*events, event]
    dump(run_path, run)
    return status

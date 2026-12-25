#!/usr/bin/env python3
"""Five-stage, restartable analysis pipeline with verified checkpoints.

Parent ``run`` commands spawn each stage as a real subprocess, retain its argv,
stdout/stderr and return code, and write result.json only after stage outcomes
are known. ``stage`` is the executable worker interface. No packages install.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import traceback
import uuid
from datetime import datetime, timezone
from typing import Any

from common import (
    PipelineError, EventLogger, STAGES, SKILL_VERSION, apply_contract_mapping, atomic_write_text,
    contract_mapping, load_json, relative_path, sha256_file, utc_now, write_json,
)
from stages import (
    run_clean, run_import_profile, run_report, run_statistics, run_visualize, source_path, validate_plan,
)

CHECKPOINT_SCHEMA = "1.0"


def dependency_report() -> dict[str, Any]:
    packages: dict[str, Any] = {}
    for package in ("numpy", "matplotlib", "Pillow", "scipy", "pandas"):
        available = importlib.util.find_spec(package) is not None
        version = None
        if available:
            try:
                version = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                version = "unknown"
        packages[package] = {"available": available, "version": version}
    return {"python": sys.version, "python_executable": sys.executable, "platform": platform.platform(),
            "required_for_all_stages": ["numpy", "matplotlib"], "not_required": ["scipy", "pandas", "fitz"],
            "packages": packages, "complete": all(packages[name]["available"] for name in ("numpy", "matplotlib"))}


def _inside_output(output: Path, relative: str) -> Path:
    path = (output / relative).resolve()
    try:
        path.relative_to(output.resolve())
    except ValueError as error:
        raise PipelineError(f"Checkpoint output escapes output directory: {relative}") from error
    return path


def _hash_outputs(output: Path, paths: list[str]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for relative in sorted(set(paths)):
        path = _inside_output(output, relative)
        if not path.is_file():
            raise PipelineError(f"Declared stage output is missing: {relative}")
        hashes[relative] = sha256_file(path)
    return hashes


def _base_inputs(case_path: Path, plan_path: Path, task_path: Path | None, plan: dict[str, Any], output: Path,
                 upstream_outputs: dict[str, str]) -> dict[str, Any]:
    script_dir = Path(__file__).resolve().parent
    inputs: dict[str, Any] = {
        "case": {"path": str(case_path), "sha256": sha256_file(case_path)},
        "plan": {"path": str(plan_path), "sha256": sha256_file(plan_path)},
        "task": None,
        "code": {name: sha256_file(script_dir / name) for name in ("pipeline.py", "common.py", "stages.py", "analysis_stats.py")},
        "upstream_outputs": upstream_outputs,
    }
    if task_path is not None:
        inputs["task"] = {"path": str(task_path), "sha256": sha256_file(task_path)}
    path = source_path(plan, plan_path)
    if not path.is_file():
        raise PipelineError(f"Source file does not exist: {path}")
    inputs["source"] = {"path": str(path), "sha256": sha256_file(path)}
    return inputs


def _checkpoint_valid(output: Path, stage: str, inputs: dict[str, Any]) -> tuple[bool, str, dict[str, Any] | None]:
    path = output / "checkpoints" / f"{stage}.json"
    if not path.is_file():
        return False, "checkpoint absent", None
    try:
        checkpoint = load_json(path)
        if checkpoint.get("schema_version") != CHECKPOINT_SCHEMA or checkpoint.get("stage") != stage or checkpoint.get("status") != "success":
            return False, "checkpoint schema/stage/status mismatch", checkpoint
        if checkpoint.get("inputs") != inputs:
            return False, "case/plan/task/code/source/upstream hash mismatch", checkpoint
        current = _hash_outputs(output, list(checkpoint.get("outputs", {})))
        if current != checkpoint.get("outputs"):
            return False, "declared output hash mismatch", checkpoint
        return True, "all input/upstream/output hashes validated", checkpoint
    except Exception as error:
        return False, f"checkpoint validation failed: {type(error).__name__}: {error}", None


def _execution_record(output: Path, attempt: str, stage: str) -> dict[str, Any]:
    return load_json(output / "logs" / "attempts" / attempt / f"{stage}.execution.json")


def _skipped_record(output: Path, stage: str, checkpoint: dict[str, Any], reason: str) -> dict[str, Any]:
    execution_path = checkpoint.get("execution")
    previous: dict[str, Any] = {}
    if execution_path:
        try:
            previous = load_json(_inside_output(output, execution_path))
        except Exception:
            previous = {}
    return {"stage": stage, "action": "skipped", "executed_this_attempt": False,
            "return_code": previous.get("return_code", 0), "command": previous.get("command"),
            "execution": execution_path, "checkpoint": f"checkpoints/{stage}.json",
            "skip_validation": {"valid": True, "reason": reason}, "status": "success"}


def _runtime() -> dict[str, Any]:
    return dependency_report()


def _artifact(path: Path, output: Path, stage: str | None = None) -> dict[str, Any]:
    suffix = path.suffix.lower()
    media = {".json": "application/json", ".jsonl": "application/x-ndjson", ".csv": "text/csv",
             ".md": "text/markdown", ".log": "text/plain", ".txt": "text/plain", ".png": "image/png"}.get(suffix, "application/octet-stream")
    return {"path": relative_path(path, output), "sha256": sha256_file(path), "bytes": path.stat().st_size,
            "media_type": media, "stage": stage}


def _existing_stage_outputs(output: Path) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for stage in STAGES:
        path = output / "checkpoints" / f"{stage}.json"
        if path.is_file():
            try:
                checkpoint = load_json(path)
                found.extend((stage, relative) for relative in checkpoint.get("outputs", {}) if _inside_output(output, relative).is_file())
            except Exception:
                continue
    return found


def finalize_result(output: Path, case: dict[str, Any], plan: dict[str, Any], case_path: Path, plan_path: Path,
                    task_path: Path | None, attempt: str, stage_records: list[dict[str, Any]],
                    failure: dict[str, Any] | None, started: str) -> dict[str, Any]:
    payload_path = output / "report" / "report_payload.json"
    if failure is None and payload_path.is_file():
        canonical = load_json(payload_path)
    else:
        canonical = {
            "case_id": case.get("case_id", case.get("id")), "skill_version": SKILL_VERSION, "status": "failed",
            "summary": "Pipeline failed; completed checkpoints and error evidence are retained.",
            "design": plan.get("design"), "data_dictionary": plan.get("data_dictionary", []),
            "profile": None, "quality": {}, "cleaning": None, "descriptive_statistics": [],
            "analysis_results": [], "statistics": None, "figures": [], "change_records": [],
            "uncertainty": ["The run failed before a complete report; no missing numerical result was invented."],
            "warnings": [], "report": None, "errors": [], "failure": failure,
        }
        for key, relative in (("profile", "import_profile/profile.json"), ("cleaning", "clean/cleaning.json"),
                              ("statistics", "statistics/statistics.json"), ("figures", "visualize/figures.json")):
            path = output / relative
            if path.is_file():
                try:
                    value = load_json(path)
                    canonical[key] = value.get("figures", value) if key == "figures" else value
                    if key == "statistics":
                        canonical["descriptive_statistics"] = value.get("descriptive_statistics", [])
                        canonical["analysis_results"] = value.get("analysis_results", [])
                    if key == "cleaning":
                        canonical["change_records"] = value.get("row_changes", [])
                        canonical["quality"] = {"row_accounting": value.get("row_accounting")}
                except Exception:
                    pass
    canonical["status"] = "failed" if failure else canonical.get("status", "partial")
    canonical["failure"] = failure
    canonical["errors"] = [failure] if failure else []
    canonical["stages"] = stage_records
    checkpoints = []
    for stage in STAGES:
        path = output / "checkpoints" / f"{stage}.json"
        if path.is_file():
            try:
                checkpoint = load_json(path)
                checkpoints.append({"stage": stage, "path": f"checkpoints/{stage}.json", "status": checkpoint.get("status"),
                                    "attempt_id": checkpoint.get("attempt_id"), "outputs": checkpoint.get("outputs", {})})
            except Exception as error:
                checkpoints.append({"stage": stage, "path": f"checkpoints/{stage}.json", "status": "unreadable", "error": str(error)})
        else:
            checkpoints.append({"stage": stage, "path": f"checkpoints/{stage}.json", "status": "absent"})
    canonical["checkpoints"] = checkpoints
    sources = []
    for label, path in (("case", case_path), ("plan", plan_path), ("task", task_path)):
        if path is not None and path.is_file():
            sources.append({"role": label, "path": str(path), "sha256": sha256_file(path)})
    try:
        path = source_path(plan, plan_path)
        if path.is_file():
            sources.append({"role": "source_data", "path": str(path), "sha256": sha256_file(path), "access": "read_only" if plan.get("source", {}).get("type") == "sqlite" else "read"})
    except Exception:
        pass
    canonical["sources"] = sources
    artifacts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for stage, relative in _existing_stage_outputs(output):
        path = _inside_output(output, relative)
        if relative not in seen:
            artifacts.append(_artifact(path, output, stage))
            seen.add(relative)
    attempt_dir = output / "logs" / "attempts" / attempt
    if attempt_dir.is_dir():
        for path in sorted(attempt_dir.iterdir()):
            if path.is_file() and path.name != "stage-inputs.json":
                relative = relative_path(path, output)
                if relative not in seen:
                    artifacts.append(_artifact(path, output, "orchestrator"))
                    seen.add(relative)
    canonical["artifacts"] = artifacts
    pipeline_log = output / "logs" / "pipeline.jsonl"
    canonical["logs"] = {"pipeline": {"path": relative_path(pipeline_log, output), "sha256": sha256_file(pipeline_log)} if pipeline_log.is_file() else None,
                         "current_attempt": attempt, "stages": stage_records}
    hashes: dict[str, Any] = {"algorithm": "SHA-256", "files": {}}
    for source in sources:
        hashes["files"][f"{source['role']}:{source['path']}"] = source["sha256"]
    for artifact in artifacts:
        hashes["files"][artifact["path"]] = artifact["sha256"]
    canonical["hashes"] = hashes
    canonical["runtime"] = _runtime()
    if failure and not canonical.get("uncertainty"):
        canonical["uncertainty"] = ["Run failed; inspect failure and retained logs."]
    result = apply_contract_mapping(canonical, plan, case, allow_unmapped=failure is not None)
    write_json(output / "result.json", result)
    manifest = {"schema_version": "1.0", "case_id": case.get("case_id", case.get("id")), "skill_version": SKILL_VERSION,
                "attempt_id": attempt, "started_utc": started, "ended_utc": utc_now(), "status": result["status"],
                "stages": stage_records, "failure": failure, "result": {"path": "result.json", "sha256": sha256_file(output / "result.json")},
                "resume_semantics": "Skip only after exact case/plan/task/code/source/upstream and every declared output hash validate; any rerun invalidates downstream skipping for the attempt."}
    write_json(output / "run-manifest.json", manifest)
    write_json(output / "runs" / attempt / "run-manifest.json", manifest)
    return result


def run_pipeline(args: argparse.Namespace) -> int:
    case_path, plan_path = Path(args.case).resolve(), Path(args.plan).resolve()
    task_path = Path(args.task).resolve() if args.task else None
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if not args.resume and (output / "run-manifest.json").exists():
        print("Output already has run-manifest.json; use a new directory or --resume. Refusing to mix stale artifacts.", file=sys.stderr)
        return 2
    lock = output / ".pipeline.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "started_utc": utc_now()}) + "\n")
    except FileExistsError:
        print(f"Another run holds {lock}; no stage was started.", file=sys.stderr)
        return 2
    started = utc_now()
    attempt = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8]
    attempt_dir = output / "logs" / "attempts" / attempt
    attempt_dir.mkdir(parents=True, exist_ok=True)
    logger = EventLogger(output / "logs" / "pipeline.jsonl")
    logger.event("run_started", attempt_id=attempt, resume=args.resume, command=[sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
    case: dict[str, Any] = {}
    plan: dict[str, Any] = {}
    records: list[dict[str, Any]] = []
    failure: dict[str, Any] | None = None
    try:
        case, plan = load_json(case_path), load_json(plan_path)
        if not isinstance(case, dict) or not isinstance(plan, dict):
            raise PipelineError("Case and plan must be JSON objects")
        upstream: dict[str, str] = {}
        upstream_rerun = False
        for stage in STAGES:
            inputs_path = attempt_dir / f"{stage}.inputs.json"
            inputs = _base_inputs(case_path, plan_path, task_path, plan, output, upstream)
            write_json(inputs_path, inputs)
            valid, reason, checkpoint = (False, "resume not requested", None)
            if args.resume and not upstream_rerun:
                valid, reason, checkpoint = _checkpoint_valid(output, stage, inputs)
            if valid and checkpoint is not None:
                record = _skipped_record(output, stage, checkpoint, reason)
                records.append(record)
                upstream = checkpoint["outputs"]
                logger.event("stage_skipped", attempt_id=attempt, stage=stage, reason=reason)
                continue
            upstream_rerun = True
            logger.event("stage_started", attempt_id=attempt, stage=stage, checkpoint_skip_reason=reason)
            stdout_path = attempt_dir / f"{stage}.stdout.log"
            stderr_path = attempt_dir / f"{stage}.stderr.log"
            execution_path = attempt_dir / f"{stage}.execution.json"
            error_path = attempt_dir / f"{stage}.error.json"
            command = [sys.executable, str(Path(__file__).resolve()), "stage", "--stage", stage,
                       "--case", str(case_path), "--plan", str(plan_path), "--output", str(output),
                       "--attempt-id", attempt, "--inputs-file", str(inputs_path), "--error-file", str(error_path)]
            if args.fail_at == stage:
                command += ["--fail-at", stage]
            stage_started = utc_now()
            with stdout_path.open("w", encoding="utf-8", newline="\n") as stdout, stderr_path.open("w", encoding="utf-8", newline="\n") as stderr:
                completed = subprocess.run(command, cwd=output, stdout=stdout, stderr=stderr, check=False)
            execution = {"stage": stage, "action": "executed", "executed_this_attempt": True, "command": command,
                         "cwd": str(output), "started_utc": stage_started, "ended_utc": utc_now(),
                         "return_code": completed.returncode, "stdout": relative_path(stdout_path, output),
                         "stderr": relative_path(stderr_path, output), "checkpoint_skip_reason": reason,
                         "status": "success" if completed.returncode == 0 else "failed"}
            write_json(execution_path, execution)
            records.append(execution)
            if completed.returncode != 0:
                error: dict[str, Any] = {"type": "StageSubprocessFailure", "message": f"Stage {stage} returned {completed.returncode}"}
                if error_path.is_file():
                    error = load_json(error_path)
                failure = {"stage": stage, "return_code": completed.returncode, "command": command, "error": error,
                           "execution": relative_path(execution_path, output), "stdout": relative_path(stdout_path, output),
                           "stderr": relative_path(stderr_path, output)}
                logger.event("stage_failed", attempt_id=attempt, stage=stage, return_code=completed.returncode, error=error)
                break
            valid, validation_reason, checkpoint = _checkpoint_valid(output, stage, inputs)
            if not valid or checkpoint is None:
                failure = {"stage": stage, "return_code": 2,
                           "error": {"type": "CheckpointValidationFailure", "message": validation_reason},
                           "command": command, "execution": relative_path(execution_path, output)}
                logger.event("stage_failed", attempt_id=attempt, stage=stage, return_code=2, error=failure["error"])
                break
            upstream = checkpoint["outputs"]
            logger.event("stage_succeeded", attempt_id=attempt, stage=stage, outputs=upstream)
    except Exception as error:
        stage = next((stage for stage in STAGES if not any(record["stage"] == stage and record["status"] == "success" for record in records)), "import_profile")
        failure = {"stage": stage, "return_code": 2, "error": {"type": type(error).__name__, "message": str(error),
                   "traceback": traceback.format_exc()}, "command": None}
        logger.event("run_failed", attempt_id=attempt, stage=stage, error=failure["error"])
    result = finalize_result(output, case, plan, case_path, plan_path, task_path, attempt, records, failure, started)
    logger.event("run_finished", attempt_id=attempt, status=result["status"], failure_stage=failure.get("stage") if failure else None)
    # Re-finalize once so result/log hashes include run_finished; stage outputs are unchanged.
    result = finalize_result(output, case, plan, case_path, plan_path, task_path, attempt, records, failure, started)
    print(json.dumps({"case_id": result.get("case_id"), "status": result["status"], "attempt_id": attempt,
                      "failure": failure, "result": str(output / "result.json")}, ensure_ascii=False))
    lock.unlink(missing_ok=True)
    return 2 if failure else (3 if result["status"] == "partial" else 0)


def run_stage(args: argparse.Namespace) -> int:
    output = Path(args.output).resolve()
    try:
        case, plan = load_json(args.case), load_json(args.plan)
        inputs = load_json(args.inputs_file)
        context = __import__("stages").StageContext(output, args.attempt_id, args.stage)
        context.event("stage_started", inputs=inputs)
        if args.fail_at == args.stage:
            raise RuntimeError(f"Deliberate fault injection at {args.stage}")
        if args.stage == "import_profile":
            outputs = run_import_profile(plan, case, Path(args.plan).resolve(), context)
        elif args.stage == "clean":
            outputs = run_clean(plan, context)
        elif args.stage == "statistics":
            outputs = run_statistics(plan, context)
        elif args.stage == "visualize":
            outputs = run_visualize(plan, context)
        else:
            outputs = run_report(plan, case, context)
        event_log = relative_path(context.logger.path, output)
        outputs.append(event_log)
        context.event("stage_succeeded", declared_outputs=outputs)
        execution_relative = f"logs/attempts/{args.attempt_id}/{args.stage}.execution.json"
        checkpoint = {"schema_version": CHECKPOINT_SCHEMA, "stage": args.stage, "status": "success", "attempt_id": args.attempt_id,
                      "completed_utc": utc_now(), "inputs": inputs, "outputs": _hash_outputs(output, outputs),
                      "execution": execution_relative}
        write_json(output / "checkpoints" / f"{args.stage}.json", checkpoint)
        print(json.dumps({"stage": args.stage, "status": "success", "outputs": checkpoint["outputs"]}, ensure_ascii=False))
        return 0
    except Exception as error:
        error_record = {"stage": args.stage, "type": type(error).__name__, "message": str(error), "traceback": traceback.format_exc()}
        if args.error_file:
            write_json(args.error_file, error_record)
        traceback.print_exc()
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run", help="Run/resume all five stages")
    run.add_argument("--case", required=True)
    run.add_argument("--plan", required=True)
    run.add_argument("--task")
    run.add_argument("--output", required=True)
    run.add_argument("--resume", action="store_true")
    run.add_argument("--fail-at", choices=STAGES, help=argparse.SUPPRESS)
    run.set_defaults(handler=run_pipeline)
    stage = subparsers.add_parser("stage", help="Execute one worker stage (normally called by run)")
    stage.add_argument("--stage", choices=STAGES, required=True)
    stage.add_argument("--case", required=True)
    stage.add_argument("--plan", required=True)
    stage.add_argument("--output", required=True)
    stage.add_argument("--attempt-id", required=True)
    stage.add_argument("--inputs-file", required=True)
    stage.add_argument("--error-file")
    stage.add_argument("--fail-at", choices=STAGES, help=argparse.SUPPRESS)
    stage.set_defaults(handler=run_stage)
    validate = subparsers.add_parser("validate", help="Validate case/plan without reading data or computing")
    validate.add_argument("--case", required=True)
    validate.add_argument("--plan", required=True)
    def do_validate(args: argparse.Namespace) -> int:
        try:
            case, plan = load_json(args.case), load_json(args.plan)
            validate_plan(plan, case)
            print(json.dumps({"status": "valid", "case_id": plan["case_id"], "scientific_computation": False}))
            return 0
        except Exception as error:
            print(json.dumps({"status": "invalid", "error": f"{type(error).__name__}: {error}"}, ensure_ascii=False), file=sys.stderr)
            return 2
    validate.set_defaults(handler=do_validate)
    check = subparsers.add_parser("check-deps", help="Report actual local packages; never install")
    def do_check(args: argparse.Namespace) -> int:
        report = dependency_report()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["complete"] else 2
    check.set_defaults(handler=do_check)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())

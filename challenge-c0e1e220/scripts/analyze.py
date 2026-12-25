#!/usr/bin/env python3
"""Execute an explicit, agent-authored statistical analysis plan.

The standard library handles plan validation, contracts, hashing and SQLite safety.
Scientific imports are deliberately lazy so --validate-only and --check-deps work
on machines without the full runtime. Full analysis requires numpy, scipy, pandas
and matplotlib; no package installation is attempted.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import importlib
import importlib.metadata
import importlib.util
import inspect
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import sys
import tempfile
import traceback
from datetime import datetime, timezone
from typing import Any, Callable

SKILL_VERSION = "1.0.2"
SCHEMA_VERSION = "1.0"
REQUIRED_PACKAGES = ("numpy", "scipy", "pandas", "matplotlib")
ANALYSIS_TYPES = {
    "one_sample_t", "independent_t", "paired_t", "mannwhitney",
    "wilcoxon", "one_way_anova", "kruskal", "chi_square",
    "fisher_exact", "pearson", "spearman",
}
VARIABLE_TYPES = {"numeric", "integer", "categorical", "boolean", "datetime", "text"}
MISSING = object()


class PlanError(ValueError):
    """Raised before computation when a plan is incomplete or inconsistent."""


class DependencyError(RuntimeError):
    """Raised when the declared scientific runtime is unavailable."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def json_safe(value: Any) -> Any:
    """Convert scientific-Python values to strict, finite JSON values."""
    if value is MISSING:
        return None
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if hasattr(value, "item"):
        try:
            return json_safe(value.item())
        except (ValueError, TypeError):
            pass
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except (TypeError, ValueError):
            pass
    return str(value)


def write_json(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(json_safe(value), handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def stable_seed(seed: int, analysis_id: str) -> int:
    digest = hashlib.sha256(f"{seed}:{analysis_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "little") % (2**63 - 1)


class RunLogger:
    def __init__(self, output_dir: Path):
        self.path = output_dir / "analysis-log.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.records: list[dict[str, Any]] = []

    def event(self, event: str, **details: Any) -> None:
        record = {"timestamp_utc": utc_now(), "event": event, **details}
        self.records.append(record)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(json_safe(record), ensure_ascii=False, allow_nan=False) + "\n")


def dependency_report() -> dict[str, Any]:
    packages: dict[str, Any] = {}
    missing: list[str] = []
    for package in REQUIRED_PACKAGES:
        available = importlib.util.find_spec(package) is not None
        version = None
        if available:
            try:
                version = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                version = "unknown"
        else:
            missing.append(package)
        packages[package] = {"available": available, "version": version}
    return {
        "python": sys.version,
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "required": list(REQUIRED_PACKAGES),
        "packages": packages,
        "missing": missing,
        "complete": not missing,
    }


def import_scientific() -> tuple[Any, Any, Any, Any]:
    report = dependency_report()
    if report["missing"]:
        raise DependencyError(
            "Full analysis requires numpy, scipy, pandas and matplotlib. Missing: "
            + ", ".join(report["missing"])
            + ". No installation was attempted. Use a runtime providing requirements.txt."
        )
    np = importlib.import_module("numpy")
    pd = importlib.import_module("pandas")
    scipy_stats = importlib.import_module("scipy.stats")
    matplotlib = importlib.import_module("matplotlib")
    matplotlib.use("Agg", force=True)
    plt = importlib.import_module("matplotlib.pyplot")
    return np, pd, scipy_stats, plt


def resolve_path(raw: str | Path, base: Path) -> Path:
    path = Path(raw).expanduser()
    return path.resolve() if path.is_absolute() else (base / path).resolve()


def contract_field_names(contract: Any) -> list[str]:
    """Extract required top-level fields from common output-contract encodings."""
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
    if isinstance(required, list) and all(isinstance(x, str) for x in required):
        return list(required)
    # Some cases encode the contract directly as {"case_id": ..., "status": ...}.
    metadata = {"description", "title", "version", "type", "additionalProperties", "$schema"}
    return [key for key in contract if key not in metadata]


DEFAULT_CONTRACT_MAP = {
    "case_id": "/case_id",
    "id": "/case_id",
    "status": "/status",
    "run_status": "/status",
    "summary": "/summary",
    "result": "/analysis_results",
    "results": "/analysis_results",
    "analysis_result": "/analysis_results",
    "analysis_results": "/analysis_results",
    "main_results": "/analysis_results",
    "statistics": "/descriptive_statistics",
    "descriptive_statistics": "/descriptive_statistics",
    "evidence": "/sources",
    "source": "/sources",
    "sources": "/sources",
    "provenance": "/hashes",
    "hash": "/hashes",
    "hashes": "/hashes",
    "log": "/logs",
    "logs": "/logs",
    "uncertainty": "/uncertainty",
    "uncertainties": "/uncertainty",
    "limitations": "/uncertainty",
    "artifacts": "/artifacts",
    "outputs": "/artifacts",
    "quality": "/quality",
    "quality_checks": "/quality",
    "cleaning": "/cleaning",
    "change_records": "/change_records",
    "warnings": "/warnings",
    "figures": "/figures",
    "runtime": "/runtime",
}


def pointer_get(document: Any, pointer: str) -> Any:
    if pointer == "":
        return document
    if not pointer.startswith("/"):
        raise PlanError(f"Contract mapping must be an RFC 6901 JSON pointer: {pointer!r}")
    current = document
    for raw_part in pointer[1:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise PlanError(f"Contract mapping target does not exist: {pointer}")
    return current


def contract_mapping(plan: dict[str, Any], field: str) -> str | None:
    configured = plan.get("output_contract_mapping", {})
    value = configured.get(field)
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("pointer"), str):
        return value["pointer"]
    return DEFAULT_CONTRACT_MAP.get(field)


def apply_contract_mapping(
    canonical: dict[str, Any], plan: dict[str, Any], case: dict[str, Any],
    allow_unmapped: bool = False,
) -> dict[str, Any]:
    result = copy.deepcopy(canonical)
    case_id = case.get("case_id", case.get("id"))
    result["case_id"] = case_id
    contract = case.get("output_contract")
    unmapped: list[str] = []
    for field in contract_field_names(contract):
        pointer = contract_mapping(plan, field)
        if pointer is None:
            unmapped.append(field)
            continue
        try:
            result[field] = copy.deepcopy(pointer_get(result, pointer))
        except PlanError:
            if not allow_unmapped:
                raise
            unmapped.append(field)
    if unmapped:
        if not allow_unmapped:
            raise PlanError(
                "Unmapped output_contract fields: " + ", ".join(unmapped)
                + ". Add explicit JSON pointers in output_contract_mapping before computation."
            )
        for field in unmapped:
            result[field] = {
                "status": "not_completed",
                "reason": "No valid contract mapping was available; see errors and logs.",
            }
    if contract is not None:
        result["output_contract"] = copy.deepcopy(contract)
    return result


def validate_query(query: str) -> None:
    """Restrict a plan query to one read-only SELECT/WITH statement."""
    stripped = query.strip()
    if not re.match(r"^(SELECT|WITH)\b", stripped, re.IGNORECASE):
        raise PlanError("SQLite query must begin with SELECT or WITH.")
    body = stripped.rstrip(";")
    if ";" in body:
        raise PlanError("SQLite query must contain exactly one statement.")
    forbidden = r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX)\b"
    if re.search(forbidden, body, re.IGNORECASE):
        raise PlanError("SQLite query contains a forbidden non-read-only keyword.")
    if re.search(r"\b(load_extension|writefile|readfile)\s*\(", body, re.IGNORECASE):
        raise PlanError("SQLite query contains a forbidden function.")


def sqlite_rows(path: str | Path, table: str | None, query: str | None) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Open an existing SQLite database read-only and return one snapshot."""
    db_path = Path(path).resolve()
    if not db_path.is_file():
        raise PlanError(f"SQLite database does not exist: {db_path}")
    if bool(table) == bool(query):
        raise PlanError("SQLite source requires exactly one of table or query.")
    sql = f'SELECT * FROM "{table.replace(chr(34), chr(34) * 2)}"' if table else str(query)
    validate_query(sql)
    uri = db_path.as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        connection.execute("PRAGMA query_only = ON")
        cursor = connection.execute(sql)
        columns = [item[0] for item in cursor.description or []]
        rows = cursor.fetchall()
        if not columns:
            raise PlanError("SQLite query returned no columns.")
        return columns, rows
    finally:
        connection.close()


def _require(mapping: dict[str, Any], keys: list[str], where: str) -> None:
    missing = [key for key in keys if key not in mapping]
    if missing:
        raise PlanError(f"{where} missing required keys: {', '.join(missing)}")


def validate_plan(plan: dict[str, Any], case: dict[str, Any] | None = None) -> None:
    """Fail closed on ambiguous design, cleaning, inference or output mapping."""
    if not isinstance(plan, dict):
        raise PlanError("Analysis plan must be a JSON object.")
    _require(plan, [
        "schema_version", "case_id", "source", "data_dictionary", "design",
        "cleaning", "descriptives", "analyses", "figures", "multiplicity",
        "output_contract_mapping", "settings",
    ], "plan")
    if plan["schema_version"] != SCHEMA_VERSION:
        raise PlanError(f"schema_version must be {SCHEMA_VERSION!r}.")
    if not isinstance(plan["case_id"], str) or not plan["case_id"]:
        raise PlanError("plan.case_id must be a non-empty string.")
    if case is not None:
        case_id = case.get("case_id", case.get("id"))
        if case_id != plan["case_id"]:
            raise PlanError(f"case_id mismatch: case={case_id!r}, plan={plan['case_id']!r}.")

    source = plan["source"]
    if not isinstance(source, dict) or source.get("type") not in {"csv", "sqlite"}:
        raise PlanError("source.type must be csv or sqlite.")
    _require(source, ["path"], "source")
    if source["type"] == "sqlite" and bool(source.get("table")) == bool(source.get("query")):
        raise PlanError("SQLite source requires exactly one of table or query.")
    if source.get("query"):
        validate_query(source["query"])

    dictionary = plan["data_dictionary"]
    if not isinstance(dictionary, list) or not dictionary:
        raise PlanError("data_dictionary must contain at least one field.")
    variables: dict[str, dict[str, Any]] = {}
    for index, field in enumerate(dictionary):
        _require(field, ["name", "type", "role", "unit", "description"], f"data_dictionary[{index}]")
        name = field["name"]
        if not isinstance(name, str) or not name or name in variables:
            raise PlanError(f"Duplicate or invalid variable name: {name!r}.")
        if field["type"] not in VARIABLE_TYPES:
            raise PlanError(f"Unsupported type for {name}: {field['type']!r}.")
        if not isinstance(field["unit"], str) or not field["unit"].strip():
            raise PlanError(f"Unit must be explicit for {name}; use '1' for unitless or 'unknown'.")
        if not isinstance(field["description"], str) or not field["description"].strip():
            raise PlanError(f"Description is required for {name}.")
        variables[name] = field

    design = plan["design"]
    _require(design, ["research_question", "observational_unit", "sampling", "structure"], "design")
    if design["structure"] not in {"independent", "paired", "one_sample", "cross_sectional", "other"}:
        raise PlanError("design.structure is not supported.")
    for key in ("research_question", "observational_unit", "sampling"):
        if not isinstance(design[key], str) or not design[key].strip():
            raise PlanError(f"design.{key} must be explicit.")

    cleaning = plan["cleaning"]
    _require(cleaning, ["missing_tokens", "duplicates", "outliers", "exclusions", "invalid_numeric"], "cleaning")
    if not isinstance(cleaning["missing_tokens"], list):
        raise PlanError("cleaning.missing_tokens must be a list.")
    duplicate = cleaning["duplicates"]
    _require(duplicate, ["policy", "reason"], "cleaning.duplicates")
    if duplicate["policy"] not in {"report_only", "exact_drop_first", "key_drop_first", "key_error"}:
        raise PlanError("Unsupported duplicate policy.")
    if duplicate["policy"].startswith("key_") and not duplicate.get("keys"):
        raise PlanError("Key duplicate policy requires keys.")
    for key in duplicate.get("keys", []):
        if key not in variables:
            raise PlanError(f"Unknown duplicate key: {key}")
    outlier = cleaning["outliers"]
    _require(outlier, ["method", "action", "variables", "reason"], "cleaning.outliers")
    if outlier["method"] not in {"iqr", "robust_z", "none"}:
        raise PlanError("Unsupported outlier method.")
    if outlier["action"] not in {"flag", "exclude"}:
        raise PlanError("Outlier action must be flag or exclude; deletion is never implicit.")
    if "factor" in outlier and float(outlier["factor"]) <= 0:
        raise PlanError("Outlier factor must be positive.")
    for name in outlier["variables"]:
        if name not in variables or variables[name]["type"] not in {"numeric", "integer"}:
            raise PlanError(f"Outlier variable must be declared numeric: {name}")
    if cleaning["invalid_numeric"] not in {"error", "coerce_with_flag"}:
        raise PlanError("invalid_numeric must be error or coerce_with_flag.")
    if not isinstance(cleaning["exclusions"], list):
        raise PlanError("cleaning.exclusions must be a list.")
    for index, rule in enumerate(cleaning["exclusions"]):
        _require(rule, ["column", "op", "reason"], f"cleaning.exclusions[{index}]")
        if rule["column"] not in variables:
            raise PlanError(f"Unknown exclusion column: {rule['column']}")
        if rule["op"] not in {"eq", "ne", "lt", "le", "gt", "ge", "in", "is_missing", "not_missing"}:
            raise PlanError(f"Unsupported exclusion operator: {rule['op']}")
        if not str(rule["reason"]).strip():
            raise PlanError("Every row exclusion needs a reason.")

    if not isinstance(plan["descriptives"], list) or not plan["descriptives"]:
        raise PlanError("At least one descriptive block is required before inference.")
    for index, block in enumerate(plan["descriptives"]):
        _require(block, ["variables"], f"descriptives[{index}]")
        for name in block["variables"]:
            if name not in variables:
                raise PlanError(f"Unknown descriptive variable: {name}")
        if block.get("group_by") and block["group_by"] not in variables:
            raise PlanError(f"Unknown descriptive group_by: {block['group_by']}")

    analyses = plan["analyses"]
    if not isinstance(analyses, list):
        raise PlanError("analyses must be a list.")
    analysis_ids: set[str] = set()
    for index, analysis in enumerate(analyses):
        _require(analysis, [
            "id", "type", "rationale", "null_hypothesis", "alternative_hypothesis",
            "alternative", "alpha", "confidence_level", "effect_ci",
        ], f"analyses[{index}]")
        aid = analysis["id"]
        if not isinstance(aid, str) or not aid or aid in analysis_ids:
            raise PlanError(f"Duplicate or invalid analysis id: {aid!r}")
        analysis_ids.add(aid)
        if analysis["type"] not in ANALYSIS_TYPES:
            raise PlanError(f"Unsupported analysis type: {analysis['type']}")
        if analysis["alternative"] not in {"two_sided", "less", "greater"}:
            raise PlanError(f"Invalid alternative for {aid}.")
        if not (0 < float(analysis["alpha"]) < 1 and 0 < float(analysis["confidence_level"]) < 1):
            raise PlanError(f"alpha/confidence_level out of range for {aid}.")
        if not str(analysis["rationale"]).strip():
            raise PlanError(f"Method rationale is required for {aid}.")
        effect_ci = analysis["effect_ci"]
        if not isinstance(effect_ci, dict) or effect_ci.get("method") not in {"analytic", "bootstrap", "log_wald", "none"}:
            raise PlanError(f"Invalid effect_ci for {aid}.")
        if effect_ci["method"] == "bootstrap":
            reps = int(effect_ci.get("bootstrap_samples", 2000))
            if not 100 <= reps <= 20000:
                raise PlanError(f"bootstrap_samples must be 100..20000 for {aid}.")
        compatible_ci = {
            "one_sample_t": {"analytic"}, "independent_t": {"analytic"}, "paired_t": {"analytic"},
            "mannwhitney": {"bootstrap"}, "wilcoxon": {"bootstrap"},
            "one_way_anova": {"bootstrap"}, "kruskal": {"bootstrap"}, "chi_square": {"bootstrap"},
            "fisher_exact": {"log_wald"}, "pearson": {"analytic", "bootstrap"}, "spearman": {"bootstrap"},
        }
        if effect_ci["method"] != "none" and effect_ci["method"] not in compatible_ci[analysis["type"]]:
            raise PlanError(f"effect_ci method {effect_ci['method']} is not implemented for {analysis['type']} in {aid}.")
        if effect_ci["method"] == "none" and not str(analysis.get("notes", "")).strip():
            raise PlanError(f"{aid} must justify an unavailable effect CI in notes.")
        required_by_type = {
            "one_sample_t": ["outcome", "null_value"],
            "independent_t": ["outcome", "group", "group_levels", "equal_variances"],
            "paired_t": ["outcome"],
            "mannwhitney": ["outcome", "group", "group_levels"],
            "wilcoxon": ["outcome"],
            "one_way_anova": ["outcome", "group", "method"],
            "kruskal": ["outcome", "group"],
            "chi_square": ["row", "column"],
            "fisher_exact": ["row", "column"],
            "pearson": ["x", "y"],
            "spearman": ["x", "y"],
        }
        _require(analysis, required_by_type[analysis["type"]], f"analysis {aid}")
        for key in ("outcome", "group", "row", "column", "x", "y", "outcome_2", "pair_id", "condition"):
            if analysis.get(key) is not None and analysis[key] not in variables:
                raise PlanError(f"Unknown variable {analysis[key]!r} in {aid}.")
        if analysis["type"] in {"paired_t", "wilcoxon"}:
            wide = analysis.get("outcome_2") is not None
            long = all(analysis.get(key) is not None for key in ("pair_id", "condition", "condition_levels"))
            if wide == long:
                raise PlanError(f"{aid} requires either outcome_2 (wide) or pair_id+condition+condition_levels (long).")
        if analysis["type"] in {"independent_t", "mannwhitney"}:
            if not isinstance(analysis["group_levels"], list) or len(analysis["group_levels"]) != 2:
                raise PlanError(f"{aid} requires exactly two ordered group_levels [reference, comparison].")
            if not isinstance(analysis["rationale"], str):
                raise PlanError(f"Rationale required for {aid}.")
        if analysis["type"] == "one_way_anova" and analysis["method"] not in {"classic", "welch"}:
            raise PlanError(f"{aid} ANOVA method must be classic or welch.")

    families = plan["multiplicity"].get("families", {})
    if not isinstance(families, dict):
        raise PlanError("multiplicity.families must map family IDs to methods.")
    for family, method in families.items():
        if method not in {"none", "holm", "bonferroni", "benjamini_hochberg"}:
            raise PlanError(f"Unsupported multiplicity method for {family}: {method}")
    for analysis in analyses:
        family = analysis.get("family")
        if family is not None and family not in families:
            raise PlanError(f"Analysis {analysis['id']} references undeclared family {family}.")

    if not isinstance(plan["figures"], list):
        raise PlanError("figures must be a list.")
    for index, figure in enumerate(plan["figures"]):
        _require(figure, ["id", "type", "title"], f"figures[{index}]")
        if figure["type"] not in {"histogram", "boxplot", "scatter", "categorical_bar", "qq"}:
            raise PlanError(f"Unsupported figure type: {figure['type']}")
        for key in ("variable", "group", "x", "y"):
            if figure.get(key) is not None and figure[key] not in variables:
                raise PlanError(f"Unknown variable {figure[key]!r} in figure {figure['id']}.")

    settings = plan["settings"]
    _require(settings, ["seed", "bootstrap_samples", "copy_source"], "settings")
    if int(settings["bootstrap_samples"]) < 100 or int(settings["bootstrap_samples"]) > 20000:
        raise PlanError("settings.bootstrap_samples must be 100..20000.")
    if case is not None:
        # Mapping targets are checked against the canonical skeleton before computation;
        # here ensure every required field has at least a declared/default mapping.
        missing = [f for f in contract_field_names(case.get("output_contract")) if contract_mapping(plan, f) is None]
        if missing:
            raise PlanError("Unmapped output_contract fields: " + ", ".join(missing))


def numeric_values(frame: Any, column: str, np: Any) -> Any:
    values = np.asarray(frame[column].dropna(), dtype=float)
    return values[np.isfinite(values)]


def scipy_alternative(alternative: str) -> str:
    """Translate the frozen plan vocabulary at the SciPy API boundary only."""
    return {"two_sided": "two-sided", "less": "less", "greater": "greater"}[alternative]


def analytic_ci(mean: float, se: float, df: float, level: float, alternative: str, stats: Any) -> list[float | None]:
    if not all(math.isfinite(float(v)) for v in (mean, se, df)) or df <= 0:
        return [None, None]
    if alternative == "two_sided":
        critical = float(stats.t.ppf((1 + level) / 2, df))
        return [mean - critical * se, mean + critical * se]
    critical = float(stats.t.ppf(level, df))
    return [-math.inf if alternative == "greater" else mean - critical * se,
            mean + critical * se if alternative == "greater" else math.inf]


def percentile_bootstrap(
    statistic: Callable[[int], float], seed: int, reps: int, level: float, np: Any,
) -> tuple[dict[str, Any], int]:
    rng = np.random.default_rng(seed)
    estimates: list[float] = []
    attempted = 0
    for _ in range(reps):
        attempted += 1
        try:
            estimate = float(statistic(attempted - 1))
        except (ValueError, FloatingPointError, ZeroDivisionError):
            continue
        if math.isfinite(estimate):
            estimates.append(estimate)
    if len(estimates) < max(50, reps // 2):
        return {"lower": None, "upper": None, "method": "percentile_bootstrap", "seed": seed,
                "requested_replicates": reps, "successful_replicates": len(estimates),
                "warning": "Too few valid bootstrap replicates."}, len(estimates)
    lower, upper = np.percentile(np.asarray(estimates), [(1 - level) * 50, (1 + level) * 50])
    return {"lower": float(lower), "upper": float(upper), "method": "percentile_bootstrap", "seed": seed,
            "requested_replicates": reps, "successful_replicates": len(estimates)}, len(estimates)


def adjust_pvalues(results: list[dict[str, Any]], plan: dict[str, Any]) -> None:
    families = plan["multiplicity"].get("families", {})
    for result in results:
        result["p_adjusted"] = None
        result["multiplicity"] = {"family": result.get("family"), "method": "none", "family_size": 1}
    for family, method in families.items():
        members = [r for r in results if r.get("family") == family]
        valid = [r for r in members if r.get("p_value") is not None and math.isfinite(float(r["p_value"]))]
        m = len(valid)
        for result in members:
            result["multiplicity"] = {"family": family, "method": method, "family_size": m}
        if not valid:
            continue
        if method == "none":
            for result in valid:
                result["p_adjusted"] = result["p_value"]
        elif method == "bonferroni":
            for result in valid:
                result["p_adjusted"] = min(1.0, m * float(result["p_value"]))
        elif method == "holm":
            ordered = sorted(valid, key=lambda r: float(r["p_value"]))
            running = 0.0
            for rank, result in enumerate(ordered):
                running = max(running, min(1.0, (m - rank) * float(result["p_value"])))
                result["p_adjusted"] = running
        elif method == "benjamini_hochberg":
            ordered = sorted(valid, key=lambda r: float(r["p_value"]), reverse=True)
            running = 1.0
            for reverse_rank, result in enumerate(ordered):
                original_rank = m - reverse_rank
                running = min(running, float(result["p_value"]) * m / original_rank)
                result["p_adjusted"] = min(1.0, running)


def base_analysis(plan: dict[str, Any], analysis: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": analysis["id"], "type": analysis["type"], "status": "not_estimable",
        "rationale": analysis["rationale"], "null_hypothesis": analysis["null_hypothesis"],
        "alternative_hypothesis": analysis["alternative_hypothesis"], "alternative": analysis["alternative"],
        "alpha": analysis["alpha"], "confidence_level": analysis["confidence_level"],
        "family": analysis.get("family"), "sample_sizes": {}, "assumptions": [],
        "estimate": None, "confidence_interval": None, "effect_size": None,
        "test_statistic": None, "degrees_of_freedom": None, "p_value": None,
        "interpretation": None, "limitations": [],
    }


def shapiro_record(name: str, values: Any, stats: Any, np: Any) -> dict[str, Any]:
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if len(values) < 3:
        return {"name": name, "test": "shapiro_wilk", "status": "not_estimable", "n": len(values),
                "reason": "Shapiro-Wilk requires at least three finite observations."}
    if len(values) > 5000:
        return {"name": name, "test": "shapiro_wilk", "status": "not_run", "n": len(values),
                "reason": "n>5000; use prespecified QQ plot and design knowledge rather than over-sensitive testing."}
    statistic, p_value = stats.shapiro(values)
    return {"name": name, "test": "shapiro_wilk", "status": "ok", "n": len(values),
            "statistic": float(statistic), "p_value": float(p_value),
            "note": "Diagnostic only; it never triggers automatic method switching."}


def levene_record(groups: dict[str, Any], stats: Any) -> dict[str, Any]:
    arrays = [values for values in groups.values() if len(values) >= 2]
    if len(arrays) < 2:
        return {"test": "levene_median", "status": "not_estimable", "reason": "At least two groups with n>=2 required."}
    statistic, p_value = stats.levene(*arrays, center="median")
    return {"test": "levene_median", "status": "ok", "statistic": float(statistic), "p_value": float(p_value),
            "note": "Brown-Forsythe diagnostic; primary method remains the one fixed in the plan."}


def effect_ci_config(analysis: dict[str, Any], settings: dict[str, Any]) -> tuple[str, int]:
    config = analysis["effect_ci"]
    return config["method"], int(config.get("bootstrap_samples", settings["bootstrap_samples"]))


def finalise_estimate(result: dict[str, Any]) -> None:
    result["status"] = "ok"
    p_for_decision = result.get("p_adjusted") if result.get("p_adjusted") is not None else result.get("p_value")
    result["decision_p_value"] = p_for_decision
    result["interpretation"] = (
        "Report the estimate, its confidence interval and the raw/multiplicity-adjusted p-value together. "
        "A small p-value is not proof of practical importance or causation; a large p-value is not proof of no effect. "
        "Assess domain relevance, design limitations and assumption diagnostics explicitly."
    )


def run_analysis(
    frame: Any, analysis: dict[str, Any], plan: dict[str, Any], np: Any, stats: Any,
) -> dict[str, Any]:
    result = base_analysis(plan, analysis)
    kind = analysis["type"]
    level = float(analysis["confidence_level"])
    alternative = analysis["alternative"]
    ci_method, reps = effect_ci_config(analysis, plan["settings"])
    seed = stable_seed(int(plan["settings"]["seed"]), analysis["id"])
    rng = np.random.default_rng(seed)

    if kind in {"independent_t", "mannwhitney"}:
        outcome, group = analysis["outcome"], analysis["group"]
        reference, comparison = analysis["group_levels"]
        subset = frame[[outcome, group]].dropna()
        ref = numeric_values(subset.loc[subset[group] == reference], outcome, np)
        comp = numeric_values(subset.loc[subset[group] == comparison], outcome, np)
        unexpected = sorted(str(x) for x in subset[group].unique() if x not in {reference, comparison})
        result["sample_sizes"] = {"reference": int(len(ref)), "comparison": int(len(comp))}
        result["labels"] = {"reference": str(reference), "comparison": str(comparison), "direction": "comparison - reference"}
        if unexpected:
            result["limitations"].append("Rows outside the two planned group levels were excluded analysis-wise: " + ", ".join(unexpected))
        result["assumptions"] = [shapiro_record("reference", ref, stats, np), shapiro_record("comparison", comp, stats, np),
                                  levene_record({"reference": ref, "comparison": comp}, stats),
                                  {"test": "independence", "status": "design_check",
                                   "note": plan["design"]["sampling"] + "; verify independent observational units from the design."}]
        if len(ref) < 2 or len(comp) < 2:
            raise ValueError("Each group needs at least two complete finite observations.")
        u_ref = float(stats.mannwhitneyu(ref, comp, alternative=scipy_alternative("two_sided")).statistic)
        rank_biserial = 1.0 - 2.0 * u_ref / (len(ref) * len(comp))
        if kind == "independent_t":
            equal = bool(analysis["equal_variances"])
            test = stats.ttest_ind(comp, ref, equal_var=equal, alternative=scipy_alternative(alternative))
            nx, ny = len(comp), len(ref)
            vx, vy = float(np.var(comp, ddof=1)), float(np.var(ref, ddof=1))
            difference = float(np.mean(comp) - np.mean(ref))
            if equal:
                df = nx + ny - 2
                pooled_var = ((nx - 1) * vx + (ny - 1) * vy) / df
                se = math.sqrt(pooled_var * (1 / nx + 1 / ny))
            else:
                df = (vx / nx + vy / ny) ** 2 / ((vx / nx) ** 2 / (nx - 1) + (vy / ny) ** 2 / (ny - 1))
                se = math.sqrt(vx / nx + vy / ny)
            result.update({"test_name": "student_independent_t" if equal else "welch_independent_t",
                           "test_statistic": float(test.statistic), "degrees_of_freedom": float(df), "p_value": float(test.pvalue),
                           "estimate": {"mean_difference": difference, "mean_reference": float(np.mean(ref)),
                                        "mean_comparison": float(np.mean(comp)), "unit": next(f["unit"] for f in plan["data_dictionary"] if f["name"] == outcome)},
                           "confidence_interval": {"target": "mean_difference", "method": "t_distribution", "level": level,
                                                   "limits": analytic_ci(difference, se, df, level, alternative, stats), "multiplicity_adjusted": False}})
            df_g = nx + ny - 2
            pooled_sd = math.sqrt(((nx - 1) * vx + (ny - 1) * vy) / df_g)
            correction = 1 - 3 / (4 * (nx + ny) - 9)
            g = correction * difference / pooled_sd if pooled_sd > 0 else math.nan
            d = difference / pooled_sd if pooled_sd > 0 else math.nan
            var_g = correction**2 * ((nx + ny) / (nx * ny) + d**2 / (2 * df_g)) if math.isfinite(d) else math.nan
            if ci_method == "analytic" and math.isfinite(g):
                z = float(stats.norm.ppf((1 + level) / 2))
                effect_interval = [g - z * math.sqrt(var_g), g + z * math.sqrt(var_g)]
            else:
                effect_interval = [None, None]
            result["effect_size"] = {"name": "hedges_g", "value": g, "direction": "comparison - reference",
                                     "ci_method": "normal_approximation" if ci_method == "analytic" else "not_available",
                                     "confidence_interval": effect_interval}
        else:
            test = stats.mannwhitneyu(comp, ref, alternative=scipy_alternative(alternative))
            result.update({"test_name": "mann_whitney_u", "test_statistic": float(test.statistic), "p_value": float(test.pvalue),
                           "estimate": {"median_reference": float(np.median(ref)), "median_comparison": float(np.median(comp))}})
            interval = [None, None]
            details: dict[str, Any] = {"method": "not_available"}
            if ci_method == "bootstrap":
                def statistic(_: int) -> float:
                    a = rng.choice(ref, size=len(ref), replace=True)
                    b = rng.choice(comp, size=len(comp), replace=True)
                    u = float(stats.mannwhitneyu(a, b, alternative=scipy_alternative("two_sided")).statistic)
                    return 1.0 - 2.0 * u / (len(a) * len(b))
                details, _ = percentile_bootstrap(statistic, seed, reps, level, np)
                interval = [details.get("lower"), details.get("upper")]
            result["effect_size"] = {"name": "rank_biserial_correlation", "value": rank_biserial,
                                     "direction": "P(comparison>reference)-P(comparison<reference)",
                                     "confidence_interval": interval, "ci_details": details}

    elif kind in {"one_sample_t", "paired_t", "wilcoxon"}:
        if kind == "one_sample_t":
            values = numeric_values(frame, analysis["outcome"], np)
            null = float(analysis["null_value"])
            differences = values - null
            result["sample_sizes"] = {"n": int(len(values))}
            result["assumptions"] = [shapiro_record("outcome", values, stats, np),
                                      {"test": "independence", "status": "design_check", "note": plan["design"]["sampling"]}]
            if len(values) < 2:
                raise ValueError("One-sample t-test requires at least two complete finite observations.")
        else:
            if analysis.get("outcome_2"):
                pair_frame = frame[[analysis["outcome"], analysis["outcome_2"]]].replace([np.inf, -np.inf], np.nan).dropna()
                first = numeric_values(pair_frame, analysis["outcome"], np)
                second = numeric_values(pair_frame, analysis["outcome_2"], np)
            else:
                pair_id, condition = analysis["pair_id"], analysis["condition"]
                level_a, level_b = analysis["condition_levels"]
                needed = [pair_id, condition, analysis["outcome"]]
                pair_source = frame[needed].dropna()
                pair_source = pair_source[pair_source[condition].isin([level_a, level_b])]
                counts = pair_source.groupby(pair_id)[condition].nunique()
                complete_ids = counts[counts == 2].index
                pair_source = pair_source[pair_source[pair_id].isin(complete_ids)]
                if pair_source.duplicated([pair_id, condition]).any():
                    raise ValueError("Duplicate pair_id/condition rows; pairing is ambiguous.")
                wide = pair_source.pivot(index=pair_id, columns=condition, values=analysis["outcome"])
                wide = wide.replace([np.inf, -np.inf], np.nan).dropna(subset=[level_a, level_b])
                first = numeric_values(wide, level_a, np)
                second = numeric_values(wide, level_b, np)
            differences = second - first
            differences = differences[np.isfinite(differences)]
            result["sample_sizes"] = {"pairs": int(len(differences))}
            result["labels"] = {"direction": "outcome_2 - outcome (wide) or condition_levels[1] - condition_levels[0] (long)"}
            result["assumptions"] = [shapiro_record("paired_differences", differences, stats, np),
                                      {"test": "pairing", "status": "design_check", "note": "Pairs are matched by row or explicit pair_id; verify exchangeability and independence between pairs."}]
            if len(differences) < 2:
                raise ValueError("Paired analysis requires at least two complete pairs.")
        mean_difference = float(np.mean(differences))
        sd = float(np.std(differences, ddof=1))
        se = sd / math.sqrt(len(differences))
        df = len(differences) - 1
        if kind == "wilcoxon":
            zero_method = analysis.get("zero_method", "wilcox")
            test = stats.wilcoxon(differences, zero_method=zero_method, alternative=scipy_alternative(alternative))
            nonzero = differences[differences != 0]
            ranks = stats.rankdata(abs(nonzero))
            w_plus = float(ranks[nonzero > 0].sum())
            w_minus = float(ranks[nonzero < 0].sum())
            rank_biserial = (w_plus - w_minus) / (w_plus + w_minus) if w_plus + w_minus > 0 else math.nan
            result.update({"test_name": "wilcoxon_signed_rank", "test_statistic": float(test.statistic), "p_value": float(test.pvalue),
                           "estimate": {"median_difference": float(np.median(differences)), "zero_method": zero_method}})
            interval = [None, None]
            details = {"method": "not_available"}
            if ci_method == "bootstrap":
                def statistic(_: int) -> float:
                    sample = rng.choice(differences, size=len(differences), replace=True)
                    sample = sample[sample != 0]
                    if not len(sample):
                        return math.nan
                    rank = stats.rankdata(abs(sample))
                    wp, wm = float(rank[sample > 0].sum()), float(rank[sample < 0].sum())
                    return (wp - wm) / (wp + wm) if wp + wm else math.nan
                details, _ = percentile_bootstrap(statistic, seed, reps, level, np)
                interval = [details.get("lower"), details.get("upper")]
            result["effect_size"] = {"name": "matched_pairs_rank_biserial", "value": rank_biserial,
                                     "direction": "positive means second measurement tends to be larger",
                                     "confidence_interval": interval, "ci_details": details}
        else:
            test = stats.ttest_1samp(differences, 0, alternative=scipy_alternative(alternative))
            result.update({"test_name": "one_sample_t" if kind == "one_sample_t" else "paired_t",
                           "test_statistic": float(test.statistic), "degrees_of_freedom": float(df), "p_value": float(test.pvalue),
                           "estimate": {"mean_difference": mean_difference, "sd_difference": sd},
                           "confidence_interval": {"target": "mean_difference", "method": "t_distribution", "level": level,
                                                   "limits": analytic_ci(mean_difference, se, df, level, alternative, stats),
                                                   "multiplicity_adjusted": False}})
            correction = 1 - 3 / (4 * len(differences) - 5)
            g = correction * mean_difference / sd if sd > 0 else math.nan
            var_g = correction**2 * (1 / len(differences) + (mean_difference / sd) ** 2 / (2 * df)) if sd > 0 else math.nan
            z = float(stats.norm.ppf((1 + level) / 2))
            interval = [g - z * math.sqrt(var_g), g + z * math.sqrt(var_g)] if ci_method == "analytic" and math.isfinite(g) else [None, None]
            result["effect_size"] = {"name": "hedges_g_difference", "value": g, "direction": "mean difference / SD",
                                     "ci_method": "normal_approximation" if ci_method == "analytic" else "not_available",
                                     "confidence_interval": interval}

    elif kind in {"one_way_anova", "kruskal"}:
        outcome, group = analysis["outcome"], analysis["group"]
        subset = frame[[outcome, group]].dropna()
        labels = [str(x) for x in subset[group].unique()]
        groups = {label: numeric_values(subset.loc[subset[group].astype(str) == label], outcome, np) for label in labels}
        groups = {label: values for label, values in groups.items() if len(values)}
        result["sample_sizes"] = {label: int(len(values)) for label, values in groups.items()}
        result["assumptions"] = [shapiro_record(label, values, stats, np) for label, values in groups.items()]
        result["assumptions"].append(levene_record(groups, stats))
        result["assumptions"].append({"test": "independence", "status": "design_check", "note": plan["design"]["sampling"]})
        if len(groups) < 2 or any(len(values) < 2 for values in groups.values()):
            raise ValueError("Omnibus analysis requires at least two groups and n>=2 per group.")
        arrays = list(groups.values())
        k = len(arrays)
        all_values = np.concatenate(arrays)
        if kind == "one_way_anova":
            if analysis["method"] == "classic":
                test = stats.f_oneway(*arrays)
                statistic, p_value, df1 = float(test.statistic), float(test.pvalue), k - 1
                df2 = len(all_values) - k
                test_name = "classic_one_way_anova"
            else:
                ns = np.asarray([len(x) for x in arrays], dtype=float)
                means = np.asarray([np.mean(x) for x in arrays])
                variances = np.asarray([np.var(x, ddof=1) for x in arrays])
                if np.any(variances <= 0):
                    raise ValueError("Welch ANOVA is not estimable with a zero-variance group.")
                weights = ns / variances
                weight_sum = float(weights.sum())
                weighted_mean = float((weights * means).sum() / weight_sum)
                correction_sum = float((((1 - weights / weight_sum) ** 2) / (ns - 1)).sum())
                numerator = float((weights * (means - weighted_mean) ** 2).sum() / (k - 1))
                denominator = 1 + 2 * (k - 2) / (k**2 - 1) * correction_sum
                statistic = numerator / denominator
                df1, df2 = k - 1, (k**2 - 1) / (3 * correction_sum)
                p_value = float(stats.f.sf(statistic, df1, df2))
                test_name = "welch_one_way_anova"
            grand = float(np.mean(all_values))
            ss_between = sum(len(x) * (float(np.mean(x)) - grand) ** 2 for x in arrays)
            ss_total = float(((all_values - grand) ** 2).sum())
            ss_within = sum(float(((x - np.mean(x)) ** 2).sum()) for x in arrays)
            ms_within = ss_within / (len(all_values) - k)
            eta = ss_between / ss_total if ss_total > 0 else math.nan
            omega = (ss_between - (k - 1) * ms_within) / (ss_total + ms_within) if ss_total + ms_within > 0 else math.nan
            result.update({"test_name": test_name, "test_statistic": statistic, "degrees_of_freedom": [float(df1), float(df2)],
                           "p_value": p_value, "estimate": {"group_means": {label: float(np.mean(x)) for label, x in groups.items()}}})
            effect_name, effect_value = "eta_squared", eta
            result["omega_squared"] = omega
        else:
            test = stats.kruskal(*arrays)
            statistic, p_value = float(test.statistic), float(test.pvalue)
            epsilon = (statistic - k + 1) / (len(all_values) - k) if len(all_values) > k else math.nan
            result.update({"test_name": "kruskal_wallis", "test_statistic": statistic, "degrees_of_freedom": k - 1,
                           "p_value": p_value, "estimate": {"group_medians": {label: float(np.median(x)) for label, x in groups.items()}}})
            effect_name, effect_value = "epsilon_squared", epsilon
        interval = [None, None]
        details = {"method": "not_available"}
        if ci_method == "bootstrap":
            def statistic_fn(_: int) -> float:
                sampled = [rng.choice(x, size=len(x), replace=True) for x in arrays]
                combined = np.concatenate(sampled)
                if kind == "kruskal":
                    h = float(stats.kruskal(*sampled).statistic)
                    return (h - k + 1) / (len(combined) - k)
                grand_sample = float(np.mean(combined))
                ssb = sum(len(x) * (float(np.mean(x)) - grand_sample) ** 2 for x in sampled)
                sst = float(((combined - grand_sample) ** 2).sum())
                return ssb / sst if sst > 0 else math.nan
            details, _ = percentile_bootstrap(statistic_fn, seed, reps, level, np)
            interval = [details.get("lower"), details.get("upper")]
        result["effect_size"] = {"name": effect_name, "value": effect_value, "confidence_interval": interval,
                                 "ci_details": details, "note": "Omega squared is also reported for ANOVA; epsilon squared may be negative without truncation."}

    elif kind in {"chi_square", "fisher_exact"}:
        row, column = analysis["row"], analysis["column"]
        subset = frame[[row, column]].dropna()
        table = __import__("pandas").crosstab(subset[row], subset[column])
        result["sample_sizes"] = {"n": int(table.to_numpy().sum())}
        result["contingency_table"] = {"index": [str(x) for x in table.index], "columns": [str(x) for x in table.columns],
                                       "values": table.to_numpy().tolist()}
        if table.shape[0] < 2 or table.shape[1] < 2:
            raise ValueError("Contingency table requires at least two non-empty rows and columns.")
        chi2, p_chi, dof, expected = stats.chi2_contingency(table.to_numpy(), correction=bool(analysis.get("yates", False)))
        min_expected = float(np.min(expected))
        result["assumptions"] = [{"test": "expected_cell_counts", "status": "ok" if min_expected >= 5 else "warning",
                                  "minimum_expected": min_expected, "cells_expected_below_5": int((expected < 5).sum()),
                                  "note": "Use Fisher exact only for a prespecified 2x2 table; sparse larger tables need exact/Monte Carlo or category review."},
                                 {"test": "independence", "status": "design_check", "note": plan["design"]["sampling"]}]
        n = int(table.to_numpy().sum())
        denom = min(table.shape[0] - 1, table.shape[1] - 1)
        cramer = math.sqrt(float(chi2) / (n * denom)) if n > 0 and denom > 0 else math.nan
        if kind == "chi_square":
            result.update({"test_name": "pearson_chi_square_independence", "test_statistic": float(chi2),
                           "degrees_of_freedom": int(dof), "p_value": float(p_chi)})
            interval = [None, None]
            details = {"method": "not_available"}
            if ci_method == "bootstrap":
                original = subset.reset_index(drop=True)
                row_categories, col_categories = table.index, table.columns
                pd = __import__("pandas")
                def statistic_fn(_: int) -> float:
                    indices = rng.integers(0, len(original), len(original))
                    sampled = original.iloc[indices]
                    sampled_table = pd.crosstab(sampled[row], sampled[column]).reindex(index=row_categories, columns=col_categories, fill_value=0)
                    if sampled_table.to_numpy().sum() == 0 or (sampled_table.to_numpy().sum(axis=0) == 0).any() or (sampled_table.to_numpy().sum(axis=1) == 0).any():
                        return math.nan
                    stat = float(stats.chi2_contingency(sampled_table.to_numpy(), correction=False)[0])
                    return math.sqrt(stat / (len(sampled) * denom))
                details, _ = percentile_bootstrap(statistic_fn, seed, reps, level, np)
                interval = [details.get("lower"), details.get("upper")]
            result["effect_size"] = {"name": "cramers_v", "value": cramer, "confidence_interval": interval, "ci_details": details,
                                     "note": "Uncorrected Cramer's V; interpret with table dimensions and sparse-cell diagnostics."}
        else:
            if table.shape != (2, 2):
                raise ValueError("Fisher exact test is restricted to a prespecified 2x2 table.")
            odds_ratio, p_fisher = stats.fisher_exact(table.to_numpy(), alternative=scipy_alternative(alternative))
            values = table.to_numpy(dtype=float)
            a, b, c, d = values.ravel()
            corrected = values + 0.5 if np.any(values == 0) else values
            if np.any(values == 0):
                result["limitations"].append("A zero cell makes the sample odds ratio or its boundary non-finite; 0.5 was added to every cell only for the approximate log-Wald interval.")
            aa, bb, cc, dd = corrected.ravel()
            log_or = math.log((aa * dd) / (bb * cc))
            se_log_or = math.sqrt(1 / aa + 1 / bb + 1 / cc + 1 / dd)
            z = float(stats.norm.ppf((1 + level) / 2))
            interval = [math.exp(log_or - z * se_log_or), math.exp(log_or + z * se_log_or)] if ci_method == "log_wald" else [None, None]
            result.update({"test_name": "fisher_exact", "test_statistic": None, "p_value": float(p_fisher),
                           "estimate": {"sample_odds_ratio": float(odds_ratio)},
                           "effect_size": {"name": "odds_ratio", "value": float(odds_ratio), "confidence_interval": interval,
                                           "ci_method": "log_wald_with_0.5_correction_if_zero" if ci_method == "log_wald" else "not_available"},
                           "limitations": ["Log-Wald interval is approximate and not the conditional exact Fisher interval."]})

    elif kind in {"pearson", "spearman"}:
        x_name, y_name = analysis["x"], analysis["y"]
        subset = frame[[x_name, y_name]].replace([np.inf, -np.inf], np.nan).dropna()
        x = numeric_values(subset, x_name, np)
        y = numeric_values(subset, y_name, np)
        if len(x) < 3:
            raise ValueError("Correlation requires at least three complete finite pairs.")
        result["sample_sizes"] = {"pairs": int(len(x))}
        result["assumptions"] = [{"test": "linearity_and_independence", "status": "design_and_plot_check",
                                  "note": "Inspect the prespecified scatter plot and design; Pearson also assumes bivariate normal structure for its Fisher-z interval."}]
        test = (stats.pearsonr(x, y, alternative=scipy_alternative(alternative)) if kind == "pearson"
                else stats.spearmanr(x, y, alternative=scipy_alternative(alternative)))
        coefficient = float(test.statistic)
        result.update({"test_name": f"{kind}_correlation", "test_statistic": coefficient,
                       "degrees_of_freedom": len(x) - 2 if kind == "pearson" else None,
                       "p_value": float(test.pvalue), "estimate": {"coefficient": coefficient}})
        if kind == "pearson" and ci_method == "analytic" and abs(coefficient) < 1:
            fisher_z = math.atanh(coefficient)
            se = 1 / math.sqrt(len(x) - 3)
            critical = float(stats.norm.ppf((1 + level) / 2))
            interval = [math.tanh(fisher_z - critical * se), math.tanh(fisher_z + critical * se)]
            details = {"method": "fisher_z"}
        elif ci_method == "bootstrap":
            def statistic_fn(_: int) -> float:
                indices = rng.integers(0, len(x), len(x))
                if len(np.unique(x[indices])) < 2 or len(np.unique(y[indices])) < 2:
                    return math.nan
                sampled = stats.pearsonr(x[indices], y[indices]) if kind == "pearson" else stats.spearmanr(x[indices], y[indices])
                return float(sampled.statistic)
            details, _ = percentile_bootstrap(statistic_fn, seed, reps, level, np)
            interval = [details.get("lower"), details.get("upper")]
        else:
            interval, details = [None, None], {"method": "not_available"}
        result["effect_size"] = {"name": f"{kind}_r", "value": coefficient, "confidence_interval": interval, "ci_details": details,
                                 "note": "Correlation is not evidence of causation or a regression slope."}
    else:
        raise ValueError(f"Unsupported analysis: {kind}")

    if result.get("p_value") is None or not math.isfinite(float(result["p_value"])):
        result["limitations"].append("Test p-value is not finite; check zero variance, constant input, ties and sample size. Diagnostic records are retained but no inferential decision is made.")
        result["p_value"] = None
        return result
    finalise_estimate(result)
    return result


def create_figures(frame: Any, plan: dict[str, Any], output_dir: Path, np: Any, plt: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    figure_dir = output_dir / "figures"
    figure_dir.mkdir(parents=True, exist_ok=True)
    units = {field["name"]: field["unit"] for field in plan["data_dictionary"]}
    for spec in plan["figures"]:
        figure_id = re.sub(r"[^A-Za-z0-9_.-]", "_", spec["id"])
        path = figure_dir / f"{figure_id}.png"
        fig, ax = plt.subplots(figsize=(7, 5))
        kind = spec["type"]
        if kind == "histogram":
            variable, group = spec["variable"], spec.get("group")
            if group:
                for label, subset in frame.dropna(subset=[variable, group]).groupby(group):
                    ax.hist(numeric_values(subset, variable, np), bins=spec.get("bins", 15), alpha=0.45, label=str(label))
                ax.legend(title=group)
            else:
                ax.hist(numeric_values(frame, variable, np), bins=spec.get("bins", 15), color="#4C78A8")
            ax.set_xlabel(f"{variable} ({units[variable]})")
            ax.set_ylabel("Count")
        elif kind == "boxplot":
            variable, group = spec["variable"], spec["group"]
            subset = frame.dropna(subset=[variable, group])
            labels, values = [], []
            for label, group_frame in subset.groupby(group):
                labels.append(str(label))
                values.append(numeric_values(group_frame, variable, np))
            label_parameter = "tick_labels" if "tick_labels" in inspect.signature(ax.boxplot).parameters else "labels"
            ax.boxplot(values, **{label_parameter: labels}, showmeans=True)
            ax.set_xlabel(group)
            ax.set_ylabel(f"{variable} ({units[variable]})")
        elif kind == "scatter":
            x_name, y_name = spec["x"], spec["y"]
            subset = frame.dropna(subset=[x_name, y_name])
            ax.scatter(subset[x_name], subset[y_name], alpha=0.6, s=24)
            ax.set_xlabel(f"{x_name} ({units[x_name]})")
            ax.set_ylabel(f"{y_name} ({units[y_name]})")
        elif kind == "categorical_bar":
            variable, group = spec["variable"], spec.get("group")
            counts = frame.dropna(subset=[variable] + ([group] if group else [])).groupby(([variable] + ([group] if group else []))).size()
            counts.plot(kind="bar", ax=ax, color="#4C78A8")
            ax.set_ylabel("Count")
            ax.set_xlabel(", ".join(str(x) for x in counts.index.names))
        elif kind == "qq":
            from scipy import stats as scipy_stats  # available after preflight
            variable, group = spec["variable"], spec.get("group")
            if group:
                groups = list(frame.dropna(subset=[variable, group]).groupby(group))
                plt.close(fig)
                fig, axes = plt.subplots(1, len(groups), figsize=(5 * len(groups), 4), squeeze=False)
                for ax_item, (label, subset) in zip(axes[0], groups):
                    scipy_stats.probplot(numeric_values(subset, variable, np), dist="norm", plot=ax_item)
                    ax_item.set_title(f"{variable}: {label}")
                ax = axes[0, 0]
            else:
                scipy_stats.probplot(numeric_values(frame, variable, np), dist="norm", plot=ax)
        if kind == "qq" and spec.get("group"):
            fig.suptitle(spec["title"])
        else:
            ax.set_title(spec["title"])
        fig.tight_layout()
        fig.savefig(path, dpi=160, metadata={"Software": f"plan-first-skill/{SKILL_VERSION}"})
        plt.close(fig)
        records.append({"id": spec["id"], "type": kind, "title": spec["title"], "path": str(path),
                        "sha256": sha256_file(path), "note": "Figure generated from the declared analysis population; counts may differ by variable because of missingness."})
    return records


def convert_types(raw: Any, plan: dict[str, Any], np: Any, pd: Any) -> tuple[Any, list[dict[str, Any]], dict[str, Any]]:
    frame = raw.copy()
    changes: list[dict[str, Any]] = []
    invalid: dict[str, Any] = {}
    tokens = set(str(x) for x in plan["cleaning"]["missing_tokens"])
    for field in plan["data_dictionary"]:
        name, kind = field["name"], field["type"]
        field_tokens = tokens | {str(x) for x in field.get("missing_tokens", [])}
        if name not in frame.columns:
            raise PlanError(f"Declared variable is absent from source: {name}")
        original = frame[name].copy()
        if kind in {"categorical", "text"}:
            frame[name] = frame[name].map(lambda x: pd.NA if x is None or str(x).strip() in field_tokens else str(x).strip())
        else:
            frame[name] = frame[name].map(lambda x: pd.NA if x is None or str(x).strip() in field_tokens else x)
        if kind in {"numeric", "integer"}:
            converted = pd.to_numeric(frame[name], errors="coerce")
            bad = frame[name].notna() & converted.isna()
            invalid[name] = {"count": int(bad.sum()), "raw_examples": [str(x) for x in original[bad].head(5)],
                             "source_rows": [int(i + 1) for i in np.flatnonzero(np.asarray(bad))]}
            if bad.any() and plan["cleaning"]["invalid_numeric"] == "error":
                raise PlanError(f"Non-numeric values in {name}: {invalid[name]}")
            if bad.any():
                changes.append({"rule": "invalid_numeric_coerce_with_flag", "variable": name, "count": int(bad.sum()),
                                "reason": "Explicit plan policy; affected rows remain flagged in quality report."})
            frame[name] = converted
        elif kind == "datetime":
            converted = pd.to_datetime(frame[name], errors="coerce", utc=True)
            bad = frame[name].notna() & converted.isna()
            invalid[name] = {"count": int(bad.sum()), "raw_examples": [str(x) for x in original[bad].head(5)]}
            if bad.any():
                raise PlanError(f"Invalid datetime values in {name}: {invalid[name]}")
            frame[name] = converted
        elif kind == "boolean":
            mapping = {str(k).lower(): v for k, v in field.get("boolean_mapping", {"true": True, "false": False, "1": True, "0": False}).items()}
            bad = frame[name].notna() & ~frame[name].map(lambda x: str(x).lower() in mapping)
            if bad.any():
                raise PlanError(f"Unmapped boolean values in {name}: {original[bad].head(5).tolist()}")
            frame[name] = frame[name].map(lambda x: mapping[str(x).lower()] if x is not pd.NA and not pd.isna(x) else pd.NA)
    return frame, changes, invalid


def clean_data(frame: Any, plan: dict[str, Any], np: Any, pd: Any) -> tuple[Any, dict[str, Any], list[dict[str, Any]]]:
    cleaning = plan["cleaning"]
    changes: list[dict[str, Any]] = []
    working = frame.copy()
    working.insert(0, "_source_row", np.arange(1, len(working) + 1))
    raw_rows = len(working)
    data_columns = list(frame.columns)
    missing_before = {name: {"count": int(working[name].isna().sum()), "percent": float(working[name].isna().mean() * 100)}
                      for name in data_columns}

    exact_mask = working.duplicated(subset=data_columns, keep="first")
    working["_duplicate_exact"] = exact_mask
    duplicate_policy = cleaning["duplicates"]["policy"]
    duplicate_info: dict[str, Any] = {"policy": duplicate_policy, "reason": cleaning["duplicates"]["reason"],
                                      "exact_duplicate_rows_after_first": int(exact_mask.sum()),
                                      "exact_duplicate_source_rows_after_first": working.loc[exact_mask, "_source_row"].tolist()}
    if duplicate_policy == "exact_drop_first":
        working = working.loc[~exact_mask].copy()
        changes.append({"rule": "exact_drop_first", "count": int(exact_mask.sum()), "reason": cleaning["duplicates"]["reason"]})
    if duplicate_policy.startswith("key_"):
        keys = cleaning["duplicates"]["keys"]
        key_mask = working.duplicated(subset=keys, keep=False)
        duplicate_info["key_duplicate_rows"] = int(key_mask.sum())
        duplicate_info["key_duplicate_source_rows"] = working.loc[key_mask, "_source_row"].tolist()
        duplicate_info["keys"] = keys
        working["_duplicate_key"] = key_mask
        if duplicate_policy == "key_error" and key_mask.any():
            raise PlanError(f"Duplicate keys violate the declared uniqueness rule: {keys}")
        if duplicate_policy == "key_drop_first":
            drop = working.duplicated(subset=keys, keep="first")
            working = working.loc[~drop].copy()
            changes.append({"rule": "key_drop_first", "keys": keys, "count": int(drop.sum()), "reason": cleaning["duplicates"]["reason"]})
    else:
        working["_duplicate_key"] = False
    rows_after_duplicates = len(working)

    excluded = np.zeros(len(working), dtype=bool)
    reasons = np.full(len(working), "", dtype=object)
    for rule in cleaning["exclusions"]:
        column, op = rule["column"], rule["op"]
        values = working[column]
        target = rule.get("value")
        operations = {
            "eq": lambda: values == target, "ne": lambda: values != target,
            "lt": lambda: values < target, "le": lambda: values <= target,
            "gt": lambda: values > target, "ge": lambda: values >= target,
            "in": lambda: values.isin(target), "is_missing": lambda: values.isna(),
            "not_missing": lambda: values.notna(),
        }
        if op not in operations:
            raise PlanError(f"Unsupported exclusion operator: {op}")
        mask_object = operations[op]()
        mask = np.asarray(mask_object.fillna(False) if hasattr(mask_object, "fillna") else mask_object, dtype=bool)
        excluded |= mask
        reasons[mask] = [("; ".join(filter(None, [old, rule["reason"]]))) for old in reasons[mask]]
        changes.append({"rule": "explicit_row_exclusion", "column": column, "op": op, "value": target,
                        "matched_rows": int(mask.sum()), "matched_source_rows": working.loc[mask, "_source_row"].tolist(),
                        "reason": rule["reason"]})
    working["_excluded_by_rule"] = excluded
    working["_exclusion_reason"] = reasons
    working = working.loc[~excluded].copy()
    rows_after_exclusions = len(working)

    outlier_info: dict[str, Any] = {"method": cleaning["outliers"]["method"], "action": cleaning["outliers"]["action"],
                                    "reason": cleaning["outliers"]["reason"], "variables": {}}
    outlier_flags = np.zeros(len(working), dtype=bool)
    outlier_fields = np.full(len(working), "", dtype=object)
    if cleaning["outliers"]["method"] != "none":
        factor = float(cleaning["outliers"].get("factor", 1.5 if cleaning["outliers"]["method"] == "iqr" else 3.5))
        for name in cleaning["outliers"]["variables"]:
            values = numeric_values(working, name, np)
            if not len(values):
                outlier_info["variables"][name] = {"status": "not_estimable", "reason": "No finite values."}
                continue
            if cleaning["outliers"]["method"] == "iqr":
                q1, q3 = np.percentile(values, [25, 75])
                spread = q3 - q1
                lower, upper = q1 - factor * spread, q3 + factor * spread
                mask = (working[name] < lower) | (working[name] > upper)
                details = {"q1": float(q1), "q3": float(q3), "lower": float(lower), "upper": float(upper), "factor": factor}
            else:
                median = float(np.median(values))
                mad = float(np.median(np.abs(values - median)))
                robust = 0.6745 * (working[name].astype(float) - median) / mad if mad > 0 else working[name] * 0
                mask = abs(robust) > factor
                details = {"median": median, "mad": mad, "threshold_abs_robust_z": factor}
            mask = mask.fillna(False)
            outlier_flags |= np.asarray(mask)
            for idx in working.index[mask]:
                outlier_fields[working.index.get_loc(idx)] = "; ".join(filter(None, [outlier_fields[working.index.get_loc(idx)], name]))
            outlier_info["variables"][name] = {**details, "count": int(mask.sum()),
                                               "source_rows": working.loc[mask, "_source_row"].tolist(),
                                               "unit": next(f["unit"] for f in plan["data_dictionary"] if f["name"] == name)}
    working["_outlier_fields"] = outlier_fields
    working["_outlier"] = outlier_flags
    if cleaning["outliers"]["action"] == "exclude":
        working = working.loc[~outlier_flags].copy()
        changes.append({"rule": "declared_outlier_exclusion", "count": int(outlier_flags.sum()), "reason": cleaning["outliers"]["reason"]})
    else:
        changes.append({"rule": "outliers_flagged_not_deleted", "count": int(outlier_flags.sum()), "reason": cleaning["outliers"]["reason"]})

    missing_after = {name: {"count": int(working[name].isna().sum()), "percent": float(working[name].isna().mean() * 100) if len(working) else None}
                     for name in data_columns}
    quality = {
        "row_counts": {"raw": raw_rows, "after_exact_duplicates": raw_rows - (int(exact_mask.sum()) if duplicate_policy == "exact_drop_first" else 0),
                       "after_all_duplicate_rules": rows_after_duplicates,
                       "after_explicit_exclusions": rows_after_exclusions, "analysis_population": len(working)},
        "missing_before": missing_before, "missing_after": missing_after,
        "duplicates": duplicate_info, "outliers": outlier_info,
        "analysis_note": "Descriptive and inferential n are complete-case per declared variable set; missing values are never converted to zero.",
    }
    return working, quality, changes


def descriptive_results(frame: Any, plan: dict[str, Any], np: Any, stats: Any) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    dictionary = {field["name"]: field for field in plan["data_dictionary"]}
    for block in plan["descriptives"]:
        group = block.get("group_by")
        grouped = [("all", frame)] if not group else list(frame.groupby(group, dropna=False))
        for label, subset in grouped:
            for name in block["variables"]:
                field = dictionary[name]
                base = {"variable": name, "group_by": group, "group": str(label), "unit": field["unit"],
                        "type": field["type"], "n_total": int(len(subset)), "n_missing": int(subset[name].isna().sum())}
                if field["type"] in {"numeric", "integer"}:
                    values = numeric_values(subset, name, np)
                    n = len(values)
                    base.update({"n_valid": int(n), "n_nonfinite_removed": int(subset[name].notna().sum() - n)})
                    if n:
                        mean = float(np.mean(values))
                        sd = float(np.std(values, ddof=1)) if n > 1 else None
                        se = sd / math.sqrt(n) if sd is not None else None
                        ci = analytic_ci(mean, se, n - 1, float(block.get("confidence_level", 0.95)), "two_sided", stats) if n > 1 else [None, None]
                        base.update({"mean": mean, "sd": sd, "standard_error": se, "mean_ci": ci,
                                     "mean_ci_level": float(block.get("confidence_level", 0.95)),
                                     "median": float(np.median(values)), "q1": float(np.percentile(values, 25)),
                                     "q3": float(np.percentile(values, 75)), "minimum": float(np.min(values)),
                                     "maximum": float(np.max(values)), "iqr": float(np.percentile(values, 75) - np.percentile(values, 25)),
                                     "skewness": float(stats.skew(values, bias=False)) if n > 2 else None})
                else:
                    counts = subset[name].value_counts(dropna=True)
                    base.update({"n_valid": int(counts.sum()), "levels": [
                        {"value": str(level_value), "count": int(count), "proportion": float(count / counts.sum()) if counts.sum() else None}
                        for level_value, count in counts.items()
                    ]})
                output.append(base)
    return output


def base_canonical(case: dict[str, Any], plan: dict[str, Any], dependencies: dict[str, Any]) -> dict[str, Any]:
    return {
        "case_id": case.get("case_id", case.get("id")), "skill_version": SKILL_VERSION,
        "status": "failed", "summary": "Analysis has not completed.", "design": plan.get("design"),
        "data_dictionary": plan.get("data_dictionary", []), "source": plan.get("source"),
        "quality": {}, "cleaning": {"rules": plan.get("cleaning")}, "descriptive_statistics": [],
        "analysis_results": [], "figures": [], "artifacts": {}, "sources": [], "hashes": {"inputs": {}, "artifacts": {}},
        "logs": {"path": "analysis-log.jsonl"}, "uncertainty": [], "warnings": [], "change_records": [],
        "runtime": dependencies, "errors": [],
    }


def execute(case_path: Path, plan_path: Path, output_dir: Path) -> int:
    case: dict[str, Any] = {}
    plan: dict[str, Any] = {}
    logger: RunLogger | None = None
    canonical: dict[str, Any] = {}
    try:
        case = load_json(case_path)
        plan = load_json(plan_path)
        dependencies = dependency_report()
        canonical = base_canonical(case, plan, dependencies)
        output_dir.mkdir(parents=True, exist_ok=True)
        logger = RunLogger(output_dir)
        logger.event("run_started", skill_version=SKILL_VERSION, case_id=case.get("case_id", case.get("id")))
        validate_plan(plan, case)
        apply_contract_mapping(canonical, plan, case)  # validate custom pointers before computation
        logger.event("plan_validated", plan_sha256=sha256_file(plan_path),
                     note="Plan and output contract fields/pointers were fixed before scientific computation.")
        for field in plan["data_dictionary"]:
            if field["unit"].strip().lower() == "unknown":
                canonical["uncertainty"].append(f"{field['name']}: unit is unknown; numerical unit conversion and domain interpretation require confirmation.")

        source_spec = plan["source"]
        source_path = resolve_path(source_spec["path"], plan_path.parent)
        if not source_path.is_file():
            raise PlanError(f"Source data file does not exist: {source_path}")
        canonical["hashes"]["inputs"]["case"] = {"path": str(case_path), "sha256": sha256_file(case_path)}
        canonical["hashes"]["inputs"]["plan"] = {"path": str(plan_path), "sha256": sha256_file(plan_path)}
        canonical["hashes"]["inputs"]["source"] = {"path": str(source_path), "sha256": sha256_file(source_path)}
        canonical["hashes"]["inputs"]["code"] = {"path": str(Path(__file__).resolve()), "sha256": sha256_file(__file__)}
        task_path = case_path.parent / "task.md"
        if task_path.is_file():
            canonical["hashes"]["inputs"]["task"] = {"path": str(task_path), "sha256": sha256_file(task_path)}
        canonical["sources"] = [{"role": "analysis_source", "path": str(source_path),
                                 "sha256": canonical["hashes"]["inputs"]["source"]["sha256"]}]
        if plan["settings"].get("copy_source", True):
            snapshot_source = output_dir / "snapshots" / source_path.name
            snapshot_source.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, snapshot_source)
            canonical["artifacts"]["source_snapshot"] = str(snapshot_source)
            canonical["hashes"]["artifacts"]["source_snapshot"] = {"path": str(snapshot_source), "sha256": sha256_file(snapshot_source)}
        if not dependencies["complete"]:
            raise DependencyError("Missing required scientific packages: " + ", ".join(dependencies["missing"]))

        np, pd, stats, plt = import_scientific()
        logger.event("dependencies_loaded", packages=dependencies["packages"])
        if source_spec["type"] == "csv":
            raw = pd.read_csv(source_path, dtype=str, keep_default_na=False, na_filter=False,
                              encoding=source_spec.get("encoding", "utf-8-sig"), delimiter=source_spec.get("delimiter", ","))
            query = None
        else:
            columns, rows = sqlite_rows(source_path, source_spec.get("table"), source_spec.get("query"))
            raw = pd.DataFrame.from_records(rows, columns=columns)
            query = source_spec.get("query") or f"SELECT * FROM {source_spec.get('table')}"
        if raw.empty:
            raise PlanError("Source returned zero rows; no statistical result is claimed.")
        post_read_hash = sha256_file(source_path)
        if post_read_hash != canonical["hashes"]["inputs"]["source"]["sha256"]:
            raise RuntimeError("Source bytes changed during extraction; results are not considered a stable snapshot.")
        raw_path = output_dir / "raw-query-snapshot.csv"
        raw.to_csv(raw_path, index=False)
        canonical["artifacts"]["raw_query_snapshot"] = str(raw_path)
        canonical["source"] = {**source_spec, "resolved_path": str(source_path), "query": query,
                               "rows_extracted": int(len(raw)), "columns_extracted": list(raw.columns)}
        logger.event("source_snapshotted", rows=len(raw), columns=list(raw.columns), source_sha256=canonical["hashes"]["inputs"]["source"]["sha256"])

        converted, conversion_changes, invalid = convert_types(raw, plan, np, pd)
        cleaned, quality, cleaning_changes = clean_data(converted, plan, np, pd)
        quality["invalid_values"] = invalid
        canonical["quality"] = quality
        canonical["change_records"] = conversion_changes + cleaning_changes
        canonical["cleaning"] = {"rules": plan["cleaning"], "change_records": canonical["change_records"]}
        cleaned_path = output_dir / "cleaned-analysis-table.csv"
        cleaned.to_csv(cleaned_path, index=False)
        canonical["artifacts"]["cleaned_analysis_table"] = str(cleaned_path)
        logger.event("cleaning_completed", row_counts=quality["row_counts"], changes=canonical["change_records"])
        if cleaned.empty:
            raise PlanError("No rows remain after declared cleaning; analysis stopped without fabricating results.")

        canonical["descriptive_statistics"] = descriptive_results(cleaned, plan, np, stats)
        descriptive_path = output_dir / "descriptive-statistics.csv"
        # Nested categorical levels and CIs remain fully available in result.json.
        pd.DataFrame([{k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v) for k, v in row.items()}
                      for row in canonical["descriptive_statistics"]]).to_csv(descriptive_path, index=False)
        canonical["artifacts"]["descriptive_statistics"] = str(descriptive_path)
        logger.event("descriptives_completed", blocks=len(plan["descriptives"]))

        results: list[dict[str, Any]] = []
        for analysis in plan["analyses"]:
            try:
                logger.event("analysis_started", analysis_id=analysis["id"], analysis_type=analysis["type"])
                analysis_result = run_analysis(cleaned, analysis, plan, np, stats)
                results.append(analysis_result)
                logger.event("analysis_completed", analysis_id=analysis["id"], status=analysis_result["status"])
            except Exception as error:  # one non-estimable analysis must not erase other evidence
                failed = base_analysis(plan, analysis)
                failed["limitations"].append(str(error))
                failed["error_type"] = type(error).__name__
                results.append(failed)
                canonical["uncertainty"].append(f"{analysis['id']} was not estimable: {error}")
                logger.event("analysis_not_estimable", analysis_id=analysis["id"], error=str(error), error_type=type(error).__name__)
        adjust_pvalues(results, plan)
        for result in results:
            if result["status"] == "ok":
                finalise_estimate(result)
                alpha = float(result["alpha"])
                result["reject_null_at_declared_alpha"] = bool(result["decision_p_value"] < alpha) if result.get("decision_p_value") is not None else None
        canonical["analysis_results"] = results
        logger.event("multiplicity_applied", families=plan["multiplicity"].get("families", {}))

        try:
            canonical["figures"] = create_figures(cleaned, plan, output_dir, np, plt)
            logger.event("figures_completed", count=len(canonical["figures"]))
        except Exception as error:
            canonical["uncertainty"].append(f"Figure generation failed: {error}")
            logger.event("figures_failed", error=str(error))

        incomplete = [r["id"] for r in results if r["status"] != "ok"]
        canonical["status"] = "partial" if incomplete or len(canonical["figures"]) != len(plan["figures"]) else "complete"
        canonical["summary"] = {
            "research_question": plan["design"]["research_question"],
            "rows_raw": quality["row_counts"]["raw"], "rows_analysed": len(cleaned),
            "analyses_requested": len(results), "analyses_completed": len(results) - len(incomplete),
            "message": "Computed strictly from the fixed plan. Interpret estimates with uncertainty, assumptions, multiplicity and observational design; do not equate statistical significance with proof or practical importance.",
        }
        canonical["uncertainty"].extend([
            "Confidence intervals quantify sampling uncertainty under the stated model, not the range of individual observations or all sources of bias.",
            "Unless the supplied design explicitly supports random assignment or causal identification, results are associational and not causal.",
            "Assumption diagnostics do not prove assumptions and were not used to select a method after seeing p-values.",
            "Outlier flags are screening diagnostics, not proof of measurement error; no outlier is deleted unless the fixed plan explicitly declares exclusion.",
        ])
        for result in results:
            for diagnostic in result.get("assumptions", []):
                if diagnostic.get("status") == "warning" or (diagnostic.get("test") == "shapiro_wilk" and diagnostic.get("p_value") is not None and diagnostic["p_value"] < result["alpha"]):
                    canonical["warnings"].append(f"{result['id']}: inspect assumption diagnostic {diagnostic.get('test')} ({diagnostic.get('name', 'all groups')}).")
            canonical["uncertainty"].extend(f"{result['id']}: {item}" for item in result.get("limitations", []))
        canonical["uncertainty"] = list(dict.fromkeys(canonical["uncertainty"]))

        # Editable execution record and complete reproduction bundle.
        plan_copy = output_dir / "analysis-plan.executed.json"
        shutil.copy2(plan_path, plan_copy)
        code_copy = output_dir / "analyze.executed.py"
        shutil.copy2(Path(__file__).resolve(), code_copy)
        canonical["artifacts"].update({"executed_plan": str(plan_copy), "executed_code": str(code_copy),
                                       "log": str(logger.path), "result_json": str(output_dir / "result.json")})
        for key, value in list(canonical["artifacts"].items()):
            artifact_path = Path(value)
            if artifact_path.is_file() and key != "result_json":
                canonical["hashes"]["artifacts"][key] = {"path": str(artifact_path), "sha256": sha256_file(artifact_path)}
        canonical["logs"] = {"path": str(logger.path), "sha256": sha256_file(logger.path)}
        logger.event("run_completed", status=canonical["status"])
        canonical["logs"]["sha256"] = sha256_file(logger.path)
        if "log" in canonical["hashes"]["artifacts"]:
            canonical["hashes"]["artifacts"]["log"]["sha256"] = canonical["logs"]["sha256"]
        result = apply_contract_mapping(canonical, plan, case)
        write_json(output_dir / "result.json", result)
        return 0 if canonical["status"] == "complete" else 1
    except Exception as error:
        if not canonical:
            canonical = base_canonical(case, plan, dependency_report())
        canonical["status"] = "failed" if not canonical.get("analysis_results") else "partial"
        canonical["summary"] = "Run did not complete all requested operations; no missing computation is implied."
        canonical["errors"].append({"type": type(error).__name__, "message": str(error)})
        canonical["uncertainty"].append(f"Incomplete run: {error}")
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            if logger is None:
                logger = RunLogger(output_dir)
            logger.event("run_failed", status=canonical["status"], error=str(error), error_type=type(error).__name__,
                         traceback=traceback.format_exc(limit=8))
            canonical["logs"] = {"path": str(logger.path), "sha256": sha256_file(logger.path)}
            result = apply_contract_mapping(canonical, plan, case, allow_unmapped=True)
            write_json(output_dir / "result.json", result)
        except Exception as output_error:
            print(f"Unable to write failure result: {output_error}", file=sys.stderr)
        print(f"Analysis failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", help="Path to case.json")
    parser.add_argument("--plan", help="Path to agent-authored analysis-plan.json")
    parser.add_argument("--output", default="/app/output", help="Output directory (default: /app/output)")
    parser.add_argument("--validate-only", action="store_true", help="Validate plan and contract without scientific imports or computation")
    parser.add_argument("--check-deps", action="store_true", help="Report required runtime packages and exit nonzero if missing")
    args = parser.parse_args(argv)
    if args.check_deps:
        report = dependency_report()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["complete"] else 2
    if not args.case or not args.plan:
        parser.error("--case and --plan are required unless --check-deps is used")
    if args.validate_only:
        try:
            case, plan = load_json(args.case), load_json(args.plan)
            validate_plan(plan, case)
            print(json.dumps({"status": "valid", "case_id": plan["case_id"],
                              "analyses": len(plan["analyses"]), "scientific_computation_performed": False}, ensure_ascii=False, indent=2))
            return 0
        except Exception as error:
            print(f"Plan invalid: {error}", file=sys.stderr)
            return 2
    return execute(Path(args.case).resolve(), Path(args.plan).resolve(), Path(args.output).resolve())


if __name__ == "__main__":
    raise SystemExit(main())

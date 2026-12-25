#!/usr/bin/env python3
"""Implementations of the five hash-linked analysis stages."""
from __future__ import annotations

import csv
import math
import os
from pathlib import Path
import shutil
import sqlite3
from typing import Any

from common import (
    PipelineError, EventLogger, atomic_write_bytes, atomic_write_text, contract_field_names,
    contract_mapping, csv_text, json_safe, json_text, load_json, pointer_get, read_jsonl, relative_path,
    resolve_path, sha256_file, validate_query, write_json, write_jsonl,
)
from analysis_stats import compute_statistics, finite_numbers, normal_ppf, paired_values, pearson_values, quantile

VARIABLE_TYPES = {"numeric", "integer", "categorical", "boolean", "datetime", "text"}
ANALYSIS_TYPES = {"one_sample_t", "independent_t", "paired_t", "mannwhitney", "one_way_anova", "kruskal", "chi_square", "pearson", "spearman"}
FIGURE_TYPES = {"histogram", "boxplot", "scatter", "categorical_bar", "qq", "correlation_heatmap"}


class StageContext:
    def __init__(self, output: Path, attempt_id: str, stage: str):
        self.output = output
        self.attempt_id = attempt_id
        self.stage = stage
        self.directory = output / stage
        self.directory.mkdir(parents=True, exist_ok=True)
        self.logger = EventLogger(output / "logs" / "attempts" / attempt_id / f"{stage}-events.jsonl")

    def event(self, event: str, **details: Any) -> None:
        self.logger.event(event, stage=self.stage, **details)

    def path(self, name: str) -> Path:
        return self.directory / name

    def outputs(self, names: list[str]) -> list[str]:
        return [relative_path(self.path(name), self.output) for name in names]


def _require(mapping: dict[str, Any], keys: list[str], where: str) -> None:
    if not isinstance(mapping, dict):
        raise PipelineError(f"{where} must be an object")
    missing = [key for key in keys if key not in mapping]
    if missing:
        raise PipelineError(f"{where} missing required keys: {', '.join(missing)}")


def validate_plan(plan: dict[str, Any], case: dict[str, Any]) -> None:
    """Fail before computation on ambiguous schema, design, rules or contract."""
    _require(plan, ["schema_version", "case_id", "source", "data_dictionary", "design", "cleaning",
                    "descriptives", "analyses", "figures", "multiplicity", "output_contract_mapping", "settings"], "plan")
    if plan["schema_version"] != "1.0":
        raise PipelineError("plan.schema_version must be '1.0'")
    case_id = case.get("case_id", case.get("id"))
    if not case_id or plan["case_id"] != case_id:
        raise PipelineError(f"case_id mismatch: case={case_id!r}, plan={plan['case_id']!r}")
    source = plan["source"]
    _require(source, ["type", "path"], "source")
    if source["type"] not in {"csv", "sqlite"}:
        raise PipelineError("source.type must be csv or sqlite")
    if source["type"] == "sqlite":
        if bool(source.get("table")) == bool(source.get("query")):
            raise PipelineError("SQLite source requires exactly one of table or query")
        if source.get("query"):
            validate_query(source["query"])
    elif len(source.get("delimiter", ",")) != 1:
        raise PipelineError("CSV delimiter must be exactly one character")

    dictionary = plan["data_dictionary"]
    if not isinstance(dictionary, list) or not dictionary:
        raise PipelineError("data_dictionary must contain at least one field")
    variables: dict[str, dict[str, Any]] = {}
    for index, field in enumerate(dictionary):
        _require(field, ["name", "type", "role", "unit", "description"], f"data_dictionary[{index}]")
        name = field["name"]
        if not isinstance(name, str) or not name or name.startswith("__") or name in variables:
            raise PipelineError(f"Invalid, reserved or duplicate variable name: {name!r}")
        if field["type"] not in VARIABLE_TYPES:
            raise PipelineError(f"Unsupported type for {name}: {field['type']!r}")
        if not str(field["unit"]).strip() or not str(field["description"]).strip() or not str(field["role"]).strip():
            raise PipelineError(f"Explicit role/unit/description required for {name}; use unit '1' or 'unknown'")
        variables[name] = field

    design = plan["design"]
    _require(design, ["research_question", "observational_unit", "sampling", "structure"], "design")
    if design["structure"] not in {"independent", "paired", "one_sample", "cross_sectional", "other"}:
        raise PipelineError("Unsupported design.structure")
    for key in ("research_question", "observational_unit", "sampling"):
        if not str(design[key]).strip():
            raise PipelineError(f"design.{key} must be explicit")

    cleaning = plan["cleaning"]
    _require(cleaning, ["missing_tokens", "duplicates", "outliers", "exclusions", "invalid_numeric"], "cleaning")
    if not isinstance(cleaning["missing_tokens"], list):
        raise PipelineError("cleaning.missing_tokens must be a list")
    duplicate = cleaning["duplicates"]
    _require(duplicate, ["policy", "reason"], "cleaning.duplicates")
    if duplicate["policy"] not in {"report_only", "exact_drop_first", "key_drop_first", "key_error"}:
        raise PipelineError("Unsupported duplicate policy")
    if duplicate["policy"].startswith("key_") and not duplicate.get("keys"):
        raise PipelineError("Key duplicate policy requires keys")
    for key in duplicate.get("keys", []):
        if key not in variables:
            raise PipelineError(f"Unknown duplicate key: {key}")
    if not str(duplicate["reason"]).strip():
        raise PipelineError("Duplicate policy requires a reason")
    outlier = cleaning["outliers"]
    _require(outlier, ["method", "action", "variables", "reason"], "cleaning.outliers")
    if outlier["method"] not in {"iqr", "robust_z", "none"} or outlier["action"] not in {"flag", "exclude"}:
        raise PipelineError("Unsupported outlier method/action")
    if float(outlier.get("factor", 1.5 if outlier["method"] == "iqr" else 3.5)) <= 0:
        raise PipelineError("Outlier factor must be positive")
    for name in outlier["variables"]:
        if name not in variables or variables[name]["type"] not in {"numeric", "integer"}:
            raise PipelineError(f"Outlier variable must be declared numeric: {name}")
    if cleaning["invalid_numeric"] not in {"error", "coerce_with_flag"}:
        raise PipelineError("invalid_numeric must be error or coerce_with_flag")
    if not isinstance(cleaning["exclusions"], list):
        raise PipelineError("cleaning.exclusions must be a list")
    for index, rule in enumerate(cleaning["exclusions"]):
        _require(rule, ["column", "op", "reason"], f"cleaning.exclusions[{index}]")
        if rule["column"] not in variables:
            raise PipelineError(f"Unknown exclusion column: {rule['column']}")
        if rule["op"] not in {"eq", "ne", "lt", "le", "gt", "ge", "in", "is_missing", "not_missing"}:
            raise PipelineError(f"Unsupported exclusion operator: {rule['op']}")
        if rule["op"] not in {"is_missing", "not_missing", "in"} and "value" not in rule:
            raise PipelineError(f"Exclusion {index} requires value")
        if rule["op"] == "in" and not isinstance(rule.get("value"), list):
            raise PipelineError(f"Exclusion {index} in-operator requires a list")
        if not str(rule["reason"]).strip():
            raise PipelineError("Every row exclusion needs a reason")

    if not isinstance(plan["descriptives"], list) or not plan["descriptives"]:
        raise PipelineError("At least one descriptive block is required")
    for index, block in enumerate(plan["descriptives"]):
        _require(block, ["variables"], f"descriptives[{index}]")
        if not block["variables"]:
            raise PipelineError("Descriptive variables cannot be empty")
        for name in block["variables"]:
            if name not in variables:
                raise PipelineError(f"Unknown descriptive variable: {name}")
        if block.get("group_by") and block["group_by"] not in variables:
            raise PipelineError(f"Unknown descriptive group_by: {block['group_by']}")
        if not 0 < float(block.get("confidence_level", 0.95)) < 1:
            raise PipelineError("Invalid descriptive confidence_level")

    analyses = plan["analyses"]
    if not isinstance(analyses, list):
        raise PipelineError("analyses must be a list")
    analysis_ids: set[str] = set()
    required_by_type = {
        "one_sample_t": ["outcome", "null_value"], "independent_t": ["outcome", "group", "group_levels", "equal_variances"],
        "paired_t": ["outcome"], "mannwhitney": ["outcome", "group", "group_levels"],
        "one_way_anova": ["outcome", "group", "method"], "kruskal": ["outcome", "group"],
        "chi_square": ["row", "column"], "pearson": ["x", "y"], "spearman": ["x", "y"],
    }
    for index, analysis in enumerate(analyses):
        _require(analysis, ["id", "type", "rationale", "null_hypothesis", "alternative_hypothesis", "alternative",
                            "alpha", "confidence_level", "effect_ci"], f"analyses[{index}]")
        aid = analysis["id"]
        if not isinstance(aid, str) or not aid or aid in analysis_ids:
            raise PipelineError(f"Duplicate or invalid analysis id: {aid!r}")
        analysis_ids.add(aid)
        kind = analysis["type"]
        if kind not in ANALYSIS_TYPES:
            raise PipelineError(f"Unsupported analysis type: {kind}")
        _require(analysis, required_by_type[kind], f"analysis {aid}")
        if analysis["alternative"] not in {"two_sided", "less", "greater"}:
            raise PipelineError(f"Invalid alternative for {aid}")
        if not 0 < float(analysis["alpha"]) < 1 or not 0 < float(analysis["confidence_level"]) < 1:
            raise PipelineError(f"Invalid alpha/confidence_level for {aid}")
        if not str(analysis["rationale"]).strip():
            raise PipelineError(f"Method rationale required for {aid}")
        for key in ("outcome", "outcome_2", "group", "row", "column", "x", "y", "pair_id", "condition"):
            if analysis.get(key) is not None and analysis[key] not in variables:
                raise PipelineError(f"Unknown variable {analysis[key]!r} in {aid}")
        numeric_keys = [key for key in ("outcome", "outcome_2", "x", "y") if analysis.get(key)]
        if kind not in {"chi_square"}:
            for key in numeric_keys:
                if variables[analysis[key]]["type"] not in {"numeric", "integer"}:
                    raise PipelineError(f"{aid} requires numeric {key}")
        if kind in {"independent_t", "mannwhitney"}:
            if not isinstance(analysis["group_levels"], list) or len(analysis["group_levels"]) != 2:
                raise PipelineError(f"{aid} requires exactly two ordered group_levels [reference, comparison]")
        if kind == "paired_t":
            wide = analysis.get("outcome_2") is not None
            long = all(analysis.get(key) is not None for key in ("pair_id", "condition", "condition_levels"))
            if wide == long:
                raise PipelineError(f"{aid} requires either outcome_2 (wide) or pair_id+condition+condition_levels (long)")
            if long and len(analysis["condition_levels"]) != 2:
                raise PipelineError(f"{aid} condition_levels must contain two levels")
        if kind == "one_way_anova" and analysis["method"] not in {"classic", "welch"}:
            raise PipelineError(f"{aid} ANOVA method must be classic or welch")
        effect_ci = analysis["effect_ci"]
        if not isinstance(effect_ci, dict) or effect_ci.get("method") not in {"analytic", "none"}:
            raise PipelineError(f"{aid} effect_ci.method must be analytic or none in this dependency-free implementation")
        compatible = {"one_sample_t", "independent_t", "paired_t", "pearson"}
        if effect_ci["method"] == "analytic" and kind not in compatible:
            raise PipelineError(f"Analytic effect CI is not implemented for {kind} in {aid}")
        if effect_ci["method"] == "none" and not str(analysis.get("notes", "")).strip():
            raise PipelineError(f"{aid} must justify effect_ci none in notes")

    multiplicity = plan["multiplicity"]
    _require(multiplicity, ["families", "rationale"], "multiplicity")
    if not isinstance(multiplicity["families"], dict) or not str(multiplicity["rationale"]).strip():
        raise PipelineError("Multiplicity families/rationale must be explicit")
    for family, method in multiplicity["families"].items():
        if method not in {"none", "holm", "bonferroni", "benjamini_hochberg"}:
            raise PipelineError(f"Unsupported multiplicity method for {family}: {method}")
    for analysis in analyses:
        if analysis.get("family") is not None and analysis["family"] not in multiplicity["families"]:
            raise PipelineError(f"Analysis {analysis['id']} references undeclared family {analysis['family']}")

    if not isinstance(plan["figures"], list):
        raise PipelineError("figures must be a list")
    figure_ids: set[str] = set()
    for index, figure in enumerate(plan["figures"]):
        _require(figure, ["id", "type", "title"], f"figures[{index}]")
        if figure["id"] in figure_ids or not str(figure["id"]).strip():
            raise PipelineError(f"Duplicate/empty figure id: {figure['id']}")
        figure_ids.add(figure["id"])
        if figure["type"] not in FIGURE_TYPES:
            raise PipelineError(f"Unsupported figure type: {figure['type']}")
        for key in ("variable", "group", "x", "y"):
            if figure.get(key) is not None and figure[key] not in variables:
                raise PipelineError(f"Unknown variable {figure[key]!r} in figure {figure['id']}")
        required = {"histogram": ["variable"], "boxplot": ["variable", "group"], "scatter": ["x", "y"],
                    "categorical_bar": ["variable"], "qq": ["variable"], "correlation_heatmap": ["variables"]}
        _require(figure, required[figure["type"]], f"figure {figure['id']}")
        if figure["type"] == "correlation_heatmap":
            if not isinstance(figure["variables"], list) or len(figure["variables"]) < 2:
                raise PipelineError("correlation_heatmap requires at least two variables")
            for name in figure["variables"]:
                if name not in variables or variables[name]["type"] not in {"numeric", "integer"}:
                    raise PipelineError(f"Heatmap variable must be numeric: {name}")
        if figure["type"] != "correlation_heatmap":
            for key in ("variable", "x", "y"):
                if figure.get(key) and variables[figure[key]]["type"] not in {"numeric", "integer"} and figure["type"] != "categorical_bar":
                    raise PipelineError(f"Figure {figure['id']} requires numeric {key}")

    settings = plan["settings"]
    _require(settings, ["copy_source"], "settings")
    if not isinstance(settings["copy_source"], bool):
        raise PipelineError("settings.copy_source must be boolean")
    missing = [field for field in contract_field_names(case.get("output_contract")) if contract_mapping(plan, field) is None]
    if missing:
        raise PipelineError("Unmapped output_contract fields: " + ", ".join(missing))
    skeleton = {key: None for key in ("case_id", "status", "summary", "design", "data_dictionary", "profile", "quality",
                "cleaning", "statistics", "figures", "artifacts", "sources", "hashes", "logs", "checkpoints", "stages",
                "change_records", "uncertainty", "warnings", "runtime", "errors", "failure", "report")}
    skeleton.update({"descriptive_statistics": [None], "analysis_results": [None]})
    for field in contract_field_names(case.get("output_contract")):
        pointer = contract_mapping(plan, field)
        if pointer is not None:
            pointer_get(skeleton, pointer)


def source_path(plan: dict[str, Any], plan_path: Path) -> Path:
    return resolve_path(plan["source"]["path"], plan_path.parent)


def _tokens(plan: dict[str, Any], field: dict[str, Any]) -> set[str]:
    values = plan["cleaning"]["missing_tokens"] + field.get("missing_tokens", [])
    return {str(value).strip() for value in values if value is not None}


def _is_missing(value: Any, tokens: set[str]) -> bool:
    if value is None:
        return True
    return isinstance(value, str) and value.strip() in tokens


def run_import_profile(plan: dict[str, Any], case: dict[str, Any], plan_path: Path, context: StageContext) -> list[str]:
    validate_plan(plan, case)
    source = plan["source"]
    path = source_path(plan, plan_path)
    if not path.is_file():
        raise PipelineError(f"Source file does not exist: {path}")
    before_hash = sha256_file(path)
    context.event("source_open", path=str(path), sha256=before_hash, type=source["type"])
    columns: list[str]
    rows: list[dict[str, Any]] = []
    if source["type"] == "csv":
        encoding = source.get("encoding", "utf-8-sig")
        with path.open("r", encoding=encoding, newline="") as handle:
            reader = csv.reader(handle, delimiter=source.get("delimiter", ","))
            try:
                columns = next(reader)
            except StopIteration as error:
                raise PipelineError("CSV has no header row") from error
            if not columns or any(not column.strip() for column in columns) or len(set(columns)) != len(columns):
                raise PipelineError("CSV header must contain unique, non-empty column names")
            for line_number, values in enumerate(reader, 2):
                if len(values) != len(columns):
                    raise PipelineError(f"CSV row {line_number} has {len(values)} fields; expected {len(columns)}")
                rows.append({"__source_row": line_number, **dict(zip(columns, values))})
        query = None
    else:
        before = before_hash
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            connection.execute("PRAGMA query_only = ON")
            if source.get("table"):
                quoted = source["table"].replace('"', '""')
                query = f'SELECT * FROM "{quoted}"'
            else:
                query = source["query"]
            validate_query(query)
            cursor = connection.execute(query)
            columns = [item[0] for item in cursor.description or []]
            if not columns or len(set(columns)) != len(columns):
                raise PipelineError("SQLite result must have unique, non-empty columns")
            for index, values in enumerate(cursor.fetchall(), 1):
                rows.append({"__source_row": index, **dict(zip(columns, values))})
        finally:
            connection.close()
        if sha256_file(path) != before:
            raise PipelineError("SQLite source bytes changed during read; snapshot is not accepted")
    names = [field["name"] for field in plan["data_dictionary"]]
    if set(columns) != set(names):
        raise PipelineError("Dictionary/source columns differ. Missing in dictionary: " + str(sorted(set(columns) - set(names)))
                            + "; absent in source: " + str(sorted(set(names) - set(columns))))
    if sha256_file(path) != before_hash:
        raise PipelineError("Source bytes changed during import; snapshot is not accepted")

    raw_rows = [{key: row.get(key) for key in ["__source_row"] + columns} for row in rows]
    write_jsonl(context.path("raw_snapshot.jsonl"), raw_rows)
    atomic_write_text(context.path("raw_snapshot.csv"), csv_text(["__source_row"] + columns, raw_rows))
    profile_columns = []
    for field in plan["data_dictionary"]:
        name = field["name"]
        values = [row.get(name) for row in rows]
        tokens = _tokens(plan, field)
        missing = sum(_is_missing(value, tokens) for value in values)
        nonmissing = [value for value in values if not _is_missing(value, tokens)]
        numeric_parse_failures = 0
        if field["type"] in {"numeric", "integer"}:
            for value in nonmissing:
                try:
                    float(value)
                except (TypeError, ValueError):
                    numeric_parse_failures += 1
        profile_columns.append({"name": name, "declared_type": field["type"], "role": field["role"], "unit": field["unit"],
                                "raw_missing_n": missing, "raw_nonmissing_n": len(nonmissing),
                                "raw_distinct_nonmissing_n": len({json_text(value).strip() for value in nonmissing}),
                                "raw_numeric_parse_failures_n": numeric_parse_failures})
    profile = {"case_id": plan["case_id"], "source": {"type": source["type"], "path": str(path), "sha256": before_hash,
               "query": query, "encoding": source.get("encoding"), "delimiter": source.get("delimiter")},
               "raw_rows": len(rows), "raw_columns": len(columns), "columns": profile_columns,
               "note": "Raw structural profile before cleaning; no rows were dropped during import."}
    write_json(context.path("profile.json"), profile)
    outputs = context.outputs(["raw_snapshot.jsonl", "raw_snapshot.csv", "profile.json"])
    if plan["settings"]["copy_source"]:
        destination = context.path("source_snapshot" + path.suffix)
        atomic_write_bytes(destination, path.read_bytes())
        outputs.append(relative_path(destination, context.output))
    context.event("import_complete", raw_rows=len(rows), raw_columns=len(columns), outputs=outputs)
    return outputs


def _convert_value(value: Any, field: dict[str, Any], tokens: set[str], policy: str, source_row: Any) -> tuple[Any, list[str]]:
    flags: list[str] = []
    if _is_missing(value, tokens):
        return None, flags
    kind = field["type"]
    if kind in {"numeric", "integer"}:
        try:
            number = float(value)
            if kind == "integer" and (not math.isfinite(number) or number != math.trunc(number)):
                raise ValueError("not an integer")
        except (TypeError, ValueError) as error:
            if policy == "error":
                raise PipelineError(f"Invalid {kind} at source row {source_row}, column {field['name']}: {value!r}") from error
            flags.append("invalid_numeric")
            return None, flags
        if not math.isfinite(number):
            flags.append("nonfinite")
            return None, flags
        return int(number) if kind == "integer" else number, flags
    if kind == "boolean":
        mapping = field.get("boolean_mapping", {})
        if str(value) not in mapping:
            raise PipelineError(f"Boolean value not in boolean_mapping at row {source_row}, {field['name']}: {value!r}")
        return bool(mapping[str(value)]), flags
    if kind == "datetime":
        from datetime import datetime
        try:
            datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as error:
            raise PipelineError(f"Invalid ISO datetime at row {source_row}, {field['name']}: {value!r}") from error
        return str(value), flags
    return str(value), flags


def _signature(row: dict[str, Any], columns: list[str]) -> str:
    return json_text([row.get(column) for column in columns]).strip()


def _compare(actual: Any, operator: str, expected: Any) -> bool:
    if operator == "is_missing":
        return actual is None
    if operator == "not_missing":
        return actual is not None
    if actual is None:
        return False
    if operator == "in":
        return actual in expected or str(actual) in [str(value) for value in expected]
    left, right = actual, expected
    if isinstance(actual, (int, float)) and not isinstance(actual, bool):
        try:
            right = float(expected)
        except (TypeError, ValueError):
            right = expected
    if operator == "eq":
        return left == right or str(left) == str(right)
    if operator == "ne":
        return not (left == right or str(left) == str(right))
    try:
        return {"lt": left < right, "le": left <= right, "gt": left > right, "ge": left >= right}[operator]
    except (TypeError, KeyError) as error:
        raise PipelineError(f"Cannot apply exclusion operator {operator} to {actual!r} and {expected!r}") from error


def run_clean(plan: dict[str, Any], context: StageContext) -> list[str]:
    raw_path = context.output / "import_profile" / "raw_snapshot.jsonl"
    raw_rows = read_jsonl(raw_path)
    fields = plan["data_dictionary"]
    names = [field["name"] for field in fields]
    cleaning = plan["cleaning"]
    rows: list[dict[str, Any]] = []
    raw_signatures: dict[str, Any] = {}
    key_signatures: dict[str, Any] = {}
    duplicate_policy = cleaning["duplicates"]["policy"]
    per_column = {name: {"raw_n": len(raw_rows), "missing_n": 0, "invalid_n": 0, "nonfinite_n": 0} for name in names}
    row_changes: list[dict[str, Any]] = []

    for raw in raw_rows:
        row = dict(raw)
        missing_columns: list[str] = []
        invalid_columns: list[str] = []
        nonfinite_columns: list[str] = []
        for field in fields:
            name = field["name"]
            converted, flags = _convert_value(raw.get(name), field, _tokens(plan, field), cleaning["invalid_numeric"], raw["__source_row"])
            if converted is None:
                missing_columns.append(name)
                per_column[name]["missing_n"] += 1
            if "invalid_numeric" in flags:
                invalid_columns.append(name)
                per_column[name]["invalid_n"] += 1
            if "nonfinite" in flags:
                nonfinite_columns.append(name)
                per_column[name]["nonfinite_n"] += 1
            row[name] = converted
            allowed = field.get("allowed_values")
            if allowed is not None and converted is not None and converted not in allowed and str(converted) not in [str(x) for x in allowed]:
                raise PipelineError(f"Disallowed value at source row {raw['__source_row']}, {name}: {converted!r}")
        row.update({"__missing_columns": missing_columns, "__invalid_columns": invalid_columns,
                    "__nonfinite_columns": nonfinite_columns, "__duplicate_of": None, "__duplicate_kind": None,
                    "__exclusion_reasons": [], "__outlier_columns": [], "__included": True})
        duplicate_of = None
        duplicate_kind = None
        raw_signature = _signature(raw, names)
        if raw_signature in raw_signatures:
            duplicate_of, duplicate_kind = raw_signatures[raw_signature], "exact_raw"
        else:
            raw_signatures[raw_signature] = raw["__source_row"]
        if duplicate_policy.startswith("key_"):
            keys = cleaning["duplicates"]["keys"]
            signature = _signature(row, keys)
            if signature in key_signatures:
                duplicate_of, duplicate_kind = key_signatures[signature], "key"
            else:
                key_signatures[signature] = raw["__source_row"]
        row["__duplicate_of"], row["__duplicate_kind"] = duplicate_of, duplicate_kind
        if duplicate_of is not None and duplicate_policy == "key_error":
            raise PipelineError(f"Key duplicate at source row {raw['__source_row']} duplicates {duplicate_of}")
        if duplicate_of is not None and duplicate_policy in {"exact_drop_first", "key_drop_first"}:
            row["__included"] = False
            row["__exclusion_reasons"].append(f"duplicate_{duplicate_kind}_of_source_row_{duplicate_of}")
        rows.append(row)

    rule_counts: list[dict[str, Any]] = []
    for rule in cleaning["exclusions"]:
        matched = 0
        for row in rows:
            if _compare(row.get(rule["column"]), rule["op"], rule.get("value")):
                matched += 1
                row["__included"] = False
                row["__exclusion_reasons"].append(f"explicit:{rule['column']} {rule['op']} {rule.get('value')!r}: {rule['reason']}")
        rule_counts.append({**rule, "matched_rows": matched})

    outlier = cleaning["outliers"]
    factor = float(outlier.get("factor", 1.5 if outlier["method"] == "iqr" else 3.5))
    thresholds: dict[str, Any] = {}
    for name in outlier["variables"]:
        eligible = [row for row in rows if row["__included"]]
        values = finite_numbers(eligible, name)
        median = quantile(values, 0.5)
        q1, q3 = quantile(values, 0.25), quantile(values, 0.75)
        mad_values = [abs(value - median) for value in values] if median is not None else []
        mad = quantile(mad_values, 0.5)
        record: dict[str, Any] = {"method": outlier["method"], "action": outlier["action"], "factor": factor,
                                  "basis_n": len(values), "median": median, "q1": q1, "q3": q3, "mad": mad,
                                  "flagged_rows": 0, "excluded_rows": 0}
        for row in eligible:
            value = row.get(name)
            if value is None:
                continue
            flagged = False
            if outlier["method"] == "iqr" and q1 is not None and q3 is not None:
                iqr = q3 - q1
                lower, upper = q1 - factor * iqr, q3 + factor * iqr
                record["lower"], record["upper"] = lower, upper
                flagged = float(value) < lower or float(value) > upper
            elif outlier["method"] == "robust_z" and median is not None and mad is not None and mad > 0:
                score = 0.6745 * (float(value) - median) / mad
                record["score_formula"] = "0.6745*(x-median)/MAD"
                flagged = abs(score) > factor
            if flagged:
                record["flagged_rows"] += 1
                row["__outlier_columns"].append(name)
                if outlier["action"] == "exclude":
                    row["__included"] = False
                    record["excluded_rows"] += 1
                    row["__exclusion_reasons"].append(f"outlier:{name}:{outlier['method']}:{outlier['reason']}")
        if outlier["method"] == "robust_z" and mad == 0:
            record["warning"] = "MAD=0; no robust-z flags were produced"
        thresholds[name] = record

    for row in rows:
        row["__row_status"] = "included" if row["__included"] else "excluded"
        if row["__exclusion_reasons"] or row["__missing_columns"] or row["__invalid_columns"] or row["__outlier_columns"] or row["__duplicate_of"] is not None:
            row_changes.append({"source_row": row["__source_row"], "included": row["__included"],
                                "missing_columns": row["__missing_columns"], "invalid_columns": row["__invalid_columns"],
                                "nonfinite_columns": row["__nonfinite_columns"], "duplicate_of": row["__duplicate_of"],
                                "duplicate_kind": row["__duplicate_kind"], "outlier_columns": row["__outlier_columns"],
                                "reasons": row["__exclusion_reasons"]})
    duplicate_flagged = sum(row["__duplicate_of"] is not None for row in rows)
    duplicate_dropped = sum(any(reason.startswith("duplicate_") for reason in row["__exclusion_reasons"]) for row in rows)
    outlier_flagged = sum(bool(row["__outlier_columns"]) for row in rows)
    included = sum(bool(row["__included"]) for row in rows)
    excluded = len(rows) - included
    if len(rows) != len(raw_rows) or included + excluded != len(raw_rows):
        raise PipelineError("Internal row reconciliation failure; output was not accepted")
    quality = {"case_id": plan["case_id"], "rules": cleaning,
               "row_accounting": {"raw_rows": len(raw_rows), "cleaned_output_rows": len(rows), "included_rows": included,
                                  "excluded_rows": excluded, "duplicate_flagged_rows": duplicate_flagged,
                                  "duplicate_dropped_rows": duplicate_dropped, "outlier_flagged_rows": outlier_flagged,
                                  "reconciliation": "cleaned_output_rows == raw_rows; included_rows + excluded_rows == raw_rows",
                                  "reconciled": True},
               "columns": per_column, "explicit_exclusion_rules": rule_counts, "outlier_thresholds": thresholds,
               "row_changes": row_changes,
               "notes": ["Every raw row remains in cleaned.jsonl/cleaned.csv with flags; statistics use __included=true only.",
                         "Missing/invalid/non-finite values remain missing and are never zero-filled.",
                         "Duplicate and outlier actions are exactly those declared in the frozen plan."]}
    write_jsonl(context.path("cleaned.jsonl"), rows)
    metadata = ["__source_row", "__row_status", "__included", "__missing_columns", "__invalid_columns", "__nonfinite_columns",
                "__duplicate_of", "__duplicate_kind", "__outlier_columns", "__exclusion_reasons"]
    atomic_write_text(context.path("cleaned.csv"), csv_text(["__source_row"] + names + metadata[1:], rows))
    write_json(context.path("cleaning.json"), quality)
    outputs = context.outputs(["cleaned.jsonl", "cleaned.csv", "cleaning.json"])
    context.event("clean_complete", raw_rows=len(raw_rows), included_rows=included, excluded_rows=excluded,
                  duplicate_flagged=duplicate_flagged, outlier_flagged=outlier_flagged)
    return outputs


def _included_rows(output: Path) -> list[dict[str, Any]]:
    rows = read_jsonl(output / "clean" / "cleaned.jsonl")
    return [dict(row, __included=True) for row in rows if row.get("__included") is True]


def run_statistics(plan: dict[str, Any], context: StageContext) -> list[str]:
    rows = _included_rows(context.output)
    document = compute_statistics(rows, plan, context.directory)
    ok = sum(result["status"] == "ok" for result in document["analysis_results"])
    context.event("statistics_complete", included_rows=len(rows), analyses_ok=ok,
                  analyses_not_estimable=len(document["analysis_results"]) - ok)
    return context.outputs(["statistics.json", "descriptive_statistics.csv", "inferential_statistics.csv"])


def _qq_analysis(plan: dict[str, Any], variable: str) -> dict[str, Any] | None:
    """Link a QQ request only when one supported t analysis unambiguously owns it."""
    matches = []
    for analysis in plan["analyses"]:
        independent = analysis["type"] == "independent_t" and analysis.get("outcome") == variable
        paired = analysis["type"] == "paired_t" and variable in {analysis.get("outcome"), analysis.get("outcome_2")}
        if independent or paired:
            matches.append(analysis)
    return matches[0] if len(matches) == 1 else None


def _draw_qq(ax: Any, values: list[float], label: str | None = None, color: Any = None) -> dict[str, Any]:
    """Draw one normal QQ series and return its independently checkable summary."""
    ordered = sorted(values)
    n = len(ordered)
    if n < 2:
        raise PipelineError("QQ plot requires at least two finite values per series")
    mean_value = sum(ordered) / n
    sd = math.sqrt(sum((value - mean_value) ** 2 for value in ordered) / (n - 1))
    if sd <= 0:
        raise PipelineError("QQ plot is not informative with zero SD")
    theoretical = [normal_ppf((index + 0.5) / n) for index in range(n)]
    ax.scatter(theoretical, ordered, s=20, alpha=0.75, label=label, color=color)
    low, high = min(theoretical), max(theoretical)
    ax.plot([low, high], [mean_value + sd * low, mean_value + sd * high],
            color=color or "#E15759", linestyle="--")
    return {"n": n, "mean": mean_value, "sample_sd": sd, "minimum": ordered[0], "maximum": ordered[-1]}


def run_visualize(plan: dict[str, Any], context: StageContext) -> list[str]:
    try:
        import numpy as np
        import matplotlib
        matplotlib.use("Agg", force=True)
        import matplotlib.pyplot as plt
    except ImportError as error:
        raise PipelineError("Visualization requires preinstalled numpy and matplotlib; no installation was attempted") from error
    rows = _included_rows(context.output)
    dictionary = {field["name"]: field for field in plan["data_dictionary"]}
    figure_dir = context.path("figures")
    figure_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    outputs: list[str] = []
    for spec in plan["figures"]:
        record: dict[str, Any] = {"id": spec["id"], "type": spec["type"], "title": spec["title"], "status": "not_generated",
                                  "source_population": "cleaned __included=true", "eligible_rows": len(rows)}
        try:
            fig, ax = plt.subplots(figsize=spec.get("figsize", [8, 5]), dpi=120)
            kind = spec["type"]
            if kind == "histogram":
                variable = spec["variable"]
                if spec.get("group"):
                    groups: dict[str, list[float]] = {}
                    for row in rows:
                        label = "(missing)" if row.get(spec["group"]) is None else str(row[spec["group"]])
                        values = finite_numbers([row], variable)
                        if values:
                            groups.setdefault(label, []).extend(values)
                    for label, values in sorted(groups.items()):
                        ax.hist(values, bins=spec.get("bins", 20), alpha=0.45, label=f"{label} (n={len(values)})")
                    if groups:
                        ax.legend()
                    record["valid_n_by_group"] = {label: len(values) for label, values in groups.items()}
                else:
                    values = finite_numbers(rows, variable)
                    ax.hist(values, bins=spec.get("bins", 20), color="#4C78A8", edgecolor="white")
                    record["valid_n"] = len(values)
                ax.set_xlabel(f"{variable} [{dictionary[variable]['unit']}]")
                ax.set_ylabel("Count")
            elif kind == "boxplot":
                variable, group = spec["variable"], spec["group"]
                groups = {}
                for row in rows:
                    values = finite_numbers([row], variable)
                    if values and row.get(group) is not None:
                        groups.setdefault(str(row[group]), []).extend(values)
                labels = sorted(groups)
                ax.boxplot([groups[label] for label in labels])
                ax.set_xticks(range(1, len(labels) + 1))
                ax.set_xticklabels(labels)
                ax.set_xlabel(group)
                ax.set_ylabel(f"{variable} [{dictionary[variable]['unit']}]")
                record["valid_n_by_group"] = {label: len(groups[label]) for label in labels}
            elif kind == "scatter":
                x, y = spec["x"], spec["y"]
                group = spec.get("group")
                pairs_by_group: dict[str, list[tuple[float, float]]] = {}
                for row in rows:
                    xv, yv = finite_numbers([row], x), finite_numbers([row], y)
                    if xv and yv:
                        label = str(row.get(group)) if group else "all"
                        pairs_by_group.setdefault(label, []).append((xv[0], yv[0]))
                for label, pairs in sorted(pairs_by_group.items()):
                    ax.scatter([pair[0] for pair in pairs], [pair[1] for pair in pairs], alpha=0.7, s=24, label=f"{label} (n={len(pairs)})")
                if group and pairs_by_group:
                    ax.legend()
                ax.set_xlabel(f"{x} [{dictionary[x]['unit']}]")
                ax.set_ylabel(f"{y} [{dictionary[y]['unit']}]")
                record["complete_pairs_by_group"] = {label: len(pairs) for label, pairs in pairs_by_group.items()}
            elif kind == "categorical_bar":
                variable = spec["variable"]
                counts: dict[str, int] = {}
                for row in rows:
                    if row.get(variable) is not None:
                        label = str(row[variable])
                        counts[label] = counts.get(label, 0) + 1
                labels = sorted(counts)
                ax.bar(labels, [counts[label] for label in labels], color="#59A14F")
                ax.set_xlabel(variable)
                ax.set_ylabel("Count")
                record["counts"] = counts
            elif kind == "qq":
                variable = spec["variable"]
                unit = dictionary[variable]["unit"]
                analysis = _qq_analysis(plan, variable)
                ax.set_xlabel("Theoretical normal quantile")
                if analysis is not None and analysis["type"] == "independent_t":
                    group = analysis["group"]
                    levels = [str(level) for level in analysis["group_levels"]]
                    groups: dict[str, list[float]] = {level: [] for level in levels}
                    for row in rows:
                        if row.get(group) is not None and str(row[group]) in groups:
                            groups[str(row[group])].extend(finite_numbers([row], variable))
                    summaries = {}
                    for index, label in enumerate(levels):
                        summaries[label] = _draw_qq(ax, groups[label], label=f"{label} (n={len(groups[label])})", color=f"C{index}")
                    ax.legend()
                    ax.set_ylabel(f"Observed {variable} within {group} [{unit}]")
                    sizes = ", ".join(f"{label} n={summaries[label]['n']}" for label in levels)
                    record.update({
                        "title": f"{spec['title']}: group-wise {variable}",
                        "valid_n_by_group": {label: summaries[label]["n"] for label in levels},
                        "series_summaries": summaries,
                        "diagnostic_analysis_id": analysis["id"],
                        "diagnostic_target": "independent_t_within_group_outcome",
                        "diagnostic_note": f"Diagnostic population: {sizes} for analysis `{analysis['id']}`. Separate group-wise QQ series avoid pooling across different group means.",
                        "source_population": f"cleaned __included=true; finite {variable} within declared {group} levels",
                    })
                elif analysis is not None and analysis["type"] == "paired_t":
                    first, second = paired_values(rows, analysis)
                    differences = [b - a for a, b in zip(first, second)]
                    if analysis.get("outcome_2"):
                        quantity = f"{analysis['outcome_2']} - {analysis['outcome']}"
                    else:
                        quantity = f"{analysis['condition_levels'][1]} - {analysis['condition_levels'][0]} {variable}"
                    summary = _draw_qq(ax, differences)
                    ax.set_ylabel(f"Observed {quantity} [{unit}]")
                    record.update({
                        "title": f"{spec['title']}: {quantity} differences",
                        "valid_n": summary["n"],
                        "series_summaries": {quantity: summary},
                        "diagnostic_analysis_id": analysis["id"],
                        "diagnostic_target": "paired_t_complete_pair_differences",
                        "diagnostic_note": f"Diagnostic population: {summary['n']} complete-pair {quantity} differences for analysis `{analysis['id']}`; incomplete pairs are not plotted.",
                        "source_population": f"cleaned __included=true; complete pairs for {analysis['id']}",
                    })
                else:
                    values = finite_numbers(rows, variable)
                    summary = _draw_qq(ax, values)
                    ax.set_ylabel(f"Observed {variable} [{unit}]")
                    record["valid_n"] = summary["n"]
                    record["series_summaries"] = {variable: summary}
                    record["diagnostic_target"] = "pooled_outcome_without_unique_supported_t_analysis"
            else:
                variables = spec["variables"]
                matrix = [[None for _ in variables] for _ in variables]
                for i, left in enumerate(variables):
                    for j, right in enumerate(variables):
                        pairs = []
                        for row in rows:
                            lv, rv = finite_numbers([row], left), finite_numbers([row], right)
                            if lv and rv:
                                pairs.append((lv[0], rv[0]))
                        matrix[i][j] = pearson_values([pair[0] for pair in pairs], [pair[1] for pair in pairs])
                numeric_matrix = np.asarray([[np.nan if value is None else value for value in line] for line in matrix], dtype=float)
                image = ax.imshow(numeric_matrix, vmin=-1, vmax=1, cmap="coolwarm")
                ax.set_xticks(range(len(variables)), variables, rotation=45, ha="right")
                ax.set_yticks(range(len(variables)), variables)
                for i in range(len(variables)):
                    for j in range(len(variables)):
                        if matrix[i][j] is not None:
                            ax.text(j, i, f"{matrix[i][j]:.2f}", ha="center", va="center", fontsize=8)
                fig.colorbar(image, ax=ax, label="Pairwise complete Pearson r")
                record["matrix"] = {"variables": variables, "values": matrix}
            ax.set_title("SYNTHETIC — " + record["title"] if plan["case_id"].startswith("synthetic") else record["title"])
            fig.tight_layout()
            filename = spec["id"] + ".png"
            temporary = figure_dir / (filename + ".tmp")
            final = figure_dir / filename
            fig.savefig(temporary, format="png", bbox_inches="tight")
            plt.close(fig)
            os.replace(temporary, final)
            record.update({"status": "generated", "path": relative_path(final, context.output), "sha256": sha256_file(final),
                           "x_axis": ax.get_xlabel(), "y_axis": ax.get_ylabel(),
                           "note": "Figure generated at run time from the hash-linked cleaned population."})
            outputs.append(relative_path(final, context.output))
        except Exception as error:
            try:
                plt.close("all")
            except Exception:
                pass
            record["error"] = {"type": type(error).__name__, "message": str(error)}
            context.event("figure_failed", figure=spec["id"], error=record["error"])
        records.append(record)
    document = {"case_id": plan["case_id"], "figures": records,
                "generated_n": sum(record["status"] == "generated" for record in records),
                "failed_n": sum(record["status"] != "generated" for record in records)}
    write_json(context.path("figures.json"), document)
    outputs.append(relative_path(context.path("figures.json"), context.output))
    context.event("visualization_complete", generated=document["generated_n"], failed=document["failed_n"])
    return outputs


def _format(value: Any) -> str:
    if value is None:
        return "not estimable"
    if isinstance(value, float):
        return format(value, ".10g")
    if isinstance(value, (dict, list)):
        return json_text(value).strip().replace("\n", " ").replace("|", "\\|")
    return str(value).replace("|", "\\|").replace("\n", " ")


def run_report(plan: dict[str, Any], case: dict[str, Any], context: StageContext) -> list[str]:
    profile = load_json(context.output / "import_profile" / "profile.json")
    cleaning = load_json(context.output / "clean" / "cleaning.json")
    statistics = load_json(context.output / "statistics" / "statistics.json")
    figures = load_json(context.output / "visualize" / "figures.json")
    not_estimable = [result for result in statistics["analysis_results"] if result["status"] != "ok"]
    base_status = "partial" if not_estimable or figures["failed_n"] or cleaning["row_accounting"]["included_rows"] == 0 else "complete"
    lines = [
        f"# Analysis report: {plan['case_id']}", "",
        f"**Run status at report generation: {base_status}.** Numeric statements below are populated from `statistics/statistics.json`, not recalculated in prose.", "",
        "## Question and design", "",
        f"- Research question: {plan['design']['research_question']}",
        f"- Observational unit: {plan['design']['observational_unit']}",
        f"- Sampling/design: {plan['design']['sampling']}; structure `{plan['design']['structure']}`.",
        "- Causal interpretation is not licensed unless separately supported by the actual design.", "",
        "## Source and data dictionary", "",
        f"- Source type: `{profile['source']['type']}`; SHA-256: `{profile['source']['sha256']}`.",
        f"- Imported rows: **{profile['raw_rows']}**; columns: **{profile['raw_columns']}**.", "",
        "| Field | Type | Role | Unit | Description |", "|---|---|---|---|---|",
    ]
    for field in plan["data_dictionary"]:
        lines.append(f"| {_format(field['name'])} | {field['type']} | {_format(field['role'])} | {_format(field['unit'])} | {_format(field['description'])} |")
    accounting = cleaning["row_accounting"]
    lines += ["", "## Explicit cleaning and reconciliation", "",
              f"Raw rows = **{accounting['raw_rows']}**; cleaned artifact rows = **{accounting['cleaned_output_rows']}**; included = **{accounting['included_rows']}**; excluded = **{accounting['excluded_rows']}**.",
              f"Duplicates flagged/dropped = **{accounting['duplicate_flagged_rows']} / {accounting['duplicate_dropped_rows']}**; rows with outlier flags = **{accounting['outlier_flagged_rows']}**.",
              "Every raw row remains in `clean/cleaned.jsonl` and `clean/cleaned.csv`; exclusions are flags, not silent physical deletion. Missing/invalid/non-finite values are not replaced by zero.", "",
              "| Source row | Included | Missing | Invalid | Duplicate of | Outliers | Reasons |", "|---:|---|---|---|---|---|---|"]
    for change in cleaning["row_changes"]:
        lines.append(f"| {change['source_row']} | {change['included']} | {_format(change['missing_columns'])} | {_format(change['invalid_columns'])} | {_format(change['duplicate_of'])} | {_format(change['outlier_columns'])} | {_format(change['reasons'])} |")
    lines += ["", "## Descriptive statistics", "",
              "Values and intervals use the included population and variable-wise finite complete observations. Mean CIs are t-based and unadjusted.", "",
              "| Variable | Group | Valid n | Missing n | Mean | Sample SD | Median | Q1 | Q3 | Unit | JSON source |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    for index, item in enumerate(statistics["descriptive_statistics"]):
        if item["type"] not in {"numeric", "integer"}:
            continue
        lines.append(f"| {_format(item['variable'])} | {_format(item['group'])} | {item['valid_n']} | {item['missing_n']} | {_format(item['mean'])} | {_format(item['sample_sd'])} | {_format(item['median'])} | {_format(item['q1'])} | {_format(item['q3'])} | {_format(item['unit'])} | `statistics/statistics.json#/descriptive_statistics/{index}` |")
    for index, item in enumerate(statistics["descriptive_statistics"]):
        if item["type"] in {"numeric", "integer"}:
            continue
        lines += ["", f"### Categorical: `{item['variable']}` (group `{item['group']}`)", "",
                  f"Valid n={item['valid_n']}; missing n={item['missing_n']}; source `statistics/statistics.json#/descriptive_statistics/{index}`.", "",
                  "| Level | n | Proportion |", "|---|---:|---:|"]
        for level in item["levels"]:
            lines.append(f"| {_format(level['level'])} | {level['n']} | {_format(level['proportion'])} |")
    lines += ["", "## Planned inferential results", "",
              "Methods were frozen in the plan. Diagnostics did not select or replace tests. CIs are unadjusted; adjusted p-values belong only to their declared family.", "",
              "| ID | Status | n | Estimate | Statistic | df | Raw p | Adjusted p | Effect | CI | JSON source |",
              "|---|---|---|---|---:|---|---:|---:|---|---|---|"]
    for index, result in enumerate(statistics["analysis_results"]):
        lines.append(f"| {_format(result['id'])} | {result['status']} | {_format(result['sample_sizes'])} | {_format(result['estimate'])} | {_format(result['test_statistic'])} | {_format(result['degrees_of_freedom'])} | {_format(result['p_value'])} | {_format(result['p_adjusted'])} | {_format(result['effect_size'])} | {_format(result['confidence_interval'])} | `statistics/statistics.json#/analysis_results/{index}` |")
        for limitation in result.get("limitations", []):
            lines.append(f"\n  - `{result['id']}` limitation: {_format(limitation)}")
        if result.get("error"):
            lines.append(f"\n  - `{result['id']}` error: {_format(result['error'])}")
    lines += ["", "## Figures", ""]
    if not figures["figures"]:
        lines.append("No figures were requested.")
    for figure in figures["figures"]:
        if figure["status"] == "generated":
            relative_from_report = os.path.relpath(context.output / figure["path"], context.directory).replace(os.sep, "/")
            lines += [f"### {figure['title']}", "", f"![{figure['id']}]({relative_from_report})", "",
                      f"SHA-256 `{figure['sha256']}`; source population: {figure['source_population']}; metadata `visualize/figures.json`."]
            if figure.get("diagnostic_note"):
                lines += ["", figure["diagnostic_note"]]
            lines.append("")
        else:
            lines.append(f"- `{figure['id']}` was not generated: {_format(figure.get('error'))}")
    lines += ["", "## Limitations, uncertainty and interpretation", "",
              "- Associations in observational UCI-style tables do not establish causation. Statistical significance is distinct from practical importance; non-significance is not equivalence.",
              "- Variable-wise complete cases can produce different n across summaries, tests and figures. No missing-at-random assumption is automatically made.",
              "- Rank/omnibus p-values use the asymptotic methods identified in JSON. Moment/QQ and variance diagnostics do not prove assumptions or trigger method shopping.",
              "- Every not-estimable analysis and failed figure remains visible; no replacement answer is invented.", "",
              "## Reproduction", "",
              "Run the frozen case/plan with `scripts/pipeline.py run`. Resume uses `--resume`; a stage is skipped only after case, plan, task, code, source, upstream and every declared output hash match. See `run-manifest.json`, `result.json`, `checkpoints/`, and `logs/attempts/` for commands, return codes, events and failure location.", ""]
    atomic_write_text(context.path("report.md"), "\n".join(lines))
    uncertainty = ["Observational association is not causal evidence.", "Complete-case n varies by variable; missingness mechanisms are not inferred."]
    unknown_units = [field["name"] for field in plan["data_dictionary"] if field["unit"] == "unknown"]
    if unknown_units:
        uncertainty.append("Units are unknown for: " + ", ".join(unknown_units) + "; no unit conversion or domain guess was made.")
    uncertainty += [f"Analysis {result['id']} is not estimable: {result.get('error', {}).get('message', 'unknown reason')}" for result in not_estimable]
    uncertainty += [f"Figure {figure['id']} failed: {figure.get('error', {}).get('message', 'unknown reason')}" for figure in figures["figures"] if figure["status"] != "generated"]
    payload = {
        "case_id": plan["case_id"], "skill_version": "1.0.0", "status": base_status,
        "summary": f"{accounting['raw_rows']} raw rows; {accounting['included_rows']} included; {len(statistics['analysis_results'])} planned analyses; {figures['generated_n']} generated figures.",
        "design": plan["design"], "data_dictionary": plan["data_dictionary"], "profile": profile,
        "quality": {"row_accounting": accounting, "analyses_ok": len(statistics["analysis_results"]) - len(not_estimable),
                    "analyses_not_estimable": len(not_estimable), "figures_generated": figures["generated_n"], "figures_failed": figures["failed_n"]},
        "cleaning": cleaning, "descriptive_statistics": statistics["descriptive_statistics"],
        "analysis_results": statistics["analysis_results"], "statistics": statistics,
        "figures": figures["figures"], "change_records": cleaning["row_changes"],
        "uncertainty": uncertainty, "warnings": [item for item in uncertainty if item.startswith(("Analysis", "Figure"))],
        "report": {"path": relative_path(context.path("report.md"), context.output), "sha256": sha256_file(context.path("report.md"))},
        "errors": [], "failure": None,
    }
    write_json(context.path("report_payload.json"), payload)
    outputs = context.outputs(["report.md", "report_payload.json"])
    context.event("report_complete", status=base_status, report_sha256=payload["report"]["sha256"])
    return outputs

#!/usr/bin/env python3
"""Plan-driven, auditable CSV/SQLite scientific visualization.

Only Python stdlib, numpy, matplotlib and Pillow are required.  The program
never imputes values, silently drops duplicates, or silently truncates groups.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import sys
import traceback
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
from matplotlib import font_manager
from matplotlib import ft2font
from matplotlib.colors import LinearSegmentedColormap
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image

VERSION = "1.0.1"
PALETTE = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#F0E442", "#000000"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "*"]
LINESTYLES = ["-", "--", "-.", ":", (0, (5, 2)), (0, (3, 1, 1, 1)), (0, (1, 1)), (0, (7, 2, 1, 2))]
HATCHES = ["", "//", "\\\\", "..", "xx", "--", "++", "oo"]
MISSING_CATEGORY = "(missing)"
SUPPORTED = {"scatter", "line", "bar", "box", "violin", "hist", "parity", "correlation"}


def contrasting_text_color(rgba: tuple[float, float, float, float]) -> str:
    """Choose readable black/white annotation text from an actual cell color."""
    linear = [channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
              for channel in rgba[:3]]
    luminance = 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    # At this boundary both black and white provide at least 4.5:1 contrast.
    return "#000000" if luminance > 0.179 else "#FFFFFF"


class PlanError(ValueError):
    """An input, plan, or data-contract error that must be visible to users."""


def sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def json_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if not np.isfinite(value) else float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(json_value(obj), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: str | Path) -> Any:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def require_keys(obj: dict, keys: list[str], where: str) -> None:
    missing = [k for k in keys if k not in obj]
    if missing:
        raise PlanError(f"{where}: missing required key(s): {', '.join(missing)}")


def safe_id(value: Any, where: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", value):
        raise PlanError(f"{where}: id must match [A-Za-z][A-Za-z0-9_-]{{0,63}}")
    return value


def resolve_path(raw: str, plan_path: Path, case_path: Path | None, output: Path | None = None) -> Path:
    value = raw.replace("${plan_dir}", str(plan_path.parent))
    if case_path is not None:
        value = value.replace("${case_dir}", str(case_path.parent))
    if output is not None:
        value = value.replace("${output_dir}", str(output))
    p = Path(value).expanduser()
    if not p.is_absolute():
        p = plan_path.parent / p
    return p.resolve()


def field_label(fields: dict[str, dict], name: str) -> str:
    spec = fields[name]
    label = str(spec.get("label", name))
    unit = spec.get("unit")
    if unit is None:
        raise PlanError(f"fields.{name}.unit is required; use 'unitless' when appropriate")
    return f"{label} [{unit}]" if str(unit).strip() and str(unit).lower() != "unitless" else f"{label} (unitless)"


def source_and_rows(plan: dict, plan_path: Path, case_path: Path | None) -> tuple[list[str], list[dict], dict]:
    source = plan.get("source")
    if not isinstance(source, dict):
        raise PlanError("source must be an object")
    require_keys(source, ["kind", "path"], "source")
    kind = source["kind"]
    if kind not in {"csv", "sqlite"}:
        raise PlanError("source.kind must be 'csv' or 'sqlite'")
    path = resolve_path(source["path"], plan_path, case_path)
    if not path.is_file():
        raise PlanError(f"source file does not exist: {path}")
    evidence: dict[str, Any] = {"kind": kind, "path": str(path), "sha256": sha256(path)}
    if kind == "csv":
        cfg = source.get("csv", {})
        encoding = cfg.get("encoding", "utf-8-sig")
        delimiter = cfg.get("delimiter", ",")
        if not isinstance(delimiter, str) or len(delimiter) != 1:
            raise PlanError("source.csv.delimiter must be one character")
        with open(path, "r", encoding=encoding, newline="") as f:
            reader = csv.DictReader(f, delimiter=delimiter)
            headers = reader.fieldnames
            if not headers or any(h is None or not h.strip() for h in headers):
                raise PlanError("CSV header is absent or contains an empty name")
            if len(headers) != len(set(headers)):
                raise PlanError("CSV header contains duplicate names")
            rows = []
            for excel_row, row in enumerate(reader, start=2):
                if None in row:
                    raise PlanError(f"CSV row {excel_row} has more values than headers")
                absent = [h for h in headers if h not in row or row[h] is None]
                if absent:
                    raise PlanError(f"CSV row {excel_row} lacks value(s) for: {absent}")
                row["__source_row__"] = excel_row
                rows.append(row)
        evidence.update({"encoding": encoding, "delimiter": delimiter, "headers": headers})
        return headers, rows, evidence

    table = source.get("table")
    query = source.get("query")
    if query is None:
        if not isinstance(table, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
            raise PlanError("SQLite source needs a SELECT query or a simple identifier source.table")
        query = f'SELECT * FROM "{table}"'
    if not isinstance(query, str) or not re.match(r"^\s*(SELECT|WITH)\b", query, re.I):
        raise PlanError("SQLite query must be a single read-only SELECT/WITH statement")
    # execute() also rejects multiple statements.  The authorizer denies writes,
    # schema changes, ATTACH and pragmas even if validation is bypassed.
    uri = "file:" + path.as_posix().replace("?", "%3f").replace("#", "%23") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    def authorizer(action: int, arg1: Any, arg2: Any, dbname: Any, source_name: Any) -> int:
        allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
        return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY
    con.set_authorizer(authorizer)
    try:
        cur = con.execute(query)
        headers = [d[0] for d in cur.description or []]
        if not headers or len(headers) != len(set(headers)):
            raise PlanError("SQLite query must return uniquely named columns")
        raw = cur.fetchall()
        rows = []
        for index, values in enumerate(raw, start=1):
            row = {h: ("" if v is None else str(v)) for h, v in zip(headers, values)}
            row["__source_row__"] = index
            rows.append(row)
    except sqlite3.Error as exc:
        raise PlanError(f"SQLite read-only query failed: {exc}") from exc
    finally:
        con.close()
    evidence.update({"query": query, "headers": headers, "rows_returned": len(rows)})
    return headers, rows, evidence


def parse_datetime(text: str) -> dt.datetime:
    value = text.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise PlanError(f"invalid ISO datetime {text!r}") from exc


def clean_rows(headers: list[str], raw_rows: list[dict], plan: dict) -> tuple[list[dict], dict, list[str]]:
    fields = plan.get("fields")
    cleaning = plan.get("cleaning")
    if not isinstance(fields, dict) or not fields:
        raise PlanError("fields must be a non-empty object keyed by exact source column names")
    if not isinstance(cleaning, dict):
        raise PlanError("cleaning is required; no default cleaning is applied")
    require_keys(cleaning, ["missing_tokens", "numeric_missing", "categorical_missing", "duplicates", "outliers"], "cleaning")
    if cleaning["numeric_missing"] != "exclude_per_plot":
        raise PlanError("cleaning.numeric_missing must be 'exclude_per_plot'; imputation is not supported")
    if cleaning["categorical_missing"] not in {"exclude_per_plot", "explicit_missing_category"}:
        raise PlanError("cleaning.categorical_missing must be 'exclude_per_plot' or 'explicit_missing_category'")
    if cleaning["outliers"] not in {"keep", "flag_iqr"}:
        raise PlanError("cleaning.outliers must be 'keep' or 'flag_iqr'; automatic outlier deletion is unsupported")
    dup = cleaning["duplicates"]
    if not isinstance(dup, dict) or dup.get("action") not in {"error", "keep", "drop"}:
        raise PlanError("cleaning.duplicates.action must be 'error', 'keep', or 'drop'")
    subset = dup.get("subset", [])
    if not isinstance(subset, list) or any(k not in headers for k in subset):
        raise PlanError("cleaning.duplicates.subset must contain exact source columns")
    dup_keys = subset or headers
    for name, spec in fields.items():
        if name not in headers:
            raise PlanError(f"field {name!r} is not present in source columns {headers}")
        if not isinstance(spec, dict) or spec.get("role") not in {"continuous", "integer", "categorical", "datetime", "identifier"}:
            raise PlanError(f"fields.{name}.role must be continuous, integer, categorical, datetime, or identifier")
        if "unit" not in spec:
            raise PlanError(f"fields.{name}.unit is required; use 'unitless' if dimensionless")
        if not isinstance(spec.get("category_order", []), list):
            raise PlanError(f"fields.{name}.category_order must be a list")

    seen: dict[tuple, int] = {}
    duplicate_groups: list[dict] = []
    dropped_rows: list[int] = []
    kept_raw: list[dict] = []
    for row in raw_rows:
        key = tuple(row.get(k) for k in dup_keys)
        if key in seen:
            duplicate_groups.append({"source_row": row["__source_row__"], "first_source_row": seen[key]})
            if dup["action"] == "drop":
                dropped_rows.append(row["__source_row__"])
                continue
        else:
            seen[key] = row["__source_row__"]
        kept_raw.append(row)
    if duplicate_groups and dup["action"] == "error":
        raise PlanError(f"found {len(duplicate_groups)} duplicate row(s) under explicit policy 'error'; first: {duplicate_groups[:5]}")

    tokens = {str(x).strip().casefold() for x in cleaning["missing_tokens"]}
    if "" not in tokens:
        tokens.add("")
    typed: list[dict] = []
    quality: dict[str, Any] = {
        "raw_rows": len(raw_rows), "rows_after_duplicate_handling": len(kept_raw),
        "duplicate_rows_detected": len(duplicate_groups), "duplicate_examples": duplicate_groups[:100],
        "duplicate_policy": dup, "dropped_duplicate_source_rows": dropped_rows,
        "missing_tokens": sorted(tokens), "fields": {}, "outlier_policy": cleaning["outliers"],
        "imputation_performed": False,
    }
    for name, spec in fields.items():
        quality["fields"][name] = {"role": spec["role"], "unit": spec["unit"], "missing": 0, "invalid": 0, "nonfinite": 0,
                                   "missing_source_rows": [], "invalid_examples": []}
    for raw in kept_raw:
        row: dict[str, Any] = {"__source_row__": raw["__source_row__"]}
        for h in headers:
            if h not in fields:
                row[h] = raw[h]
        for name, spec in fields.items():
            original = raw[name]
            is_missing = str(original).strip().casefold() in tokens
            q = quality["fields"][name]
            role = spec["role"]
            if is_missing:
                q["missing"] += 1
                q["missing_source_rows"].append(raw["__source_row__"])
                row[name] = MISSING_CATEGORY if role in {"categorical", "identifier"} and cleaning["categorical_missing"] == "explicit_missing_category" else None
                continue
            try:
                if role in {"continuous", "integer"}:
                    value = float(str(original).strip())
                    if role == "integer" and math.isfinite(value) and value != math.floor(value):
                        raise ValueError("non-integer value")
                    if not math.isfinite(value):
                        q["nonfinite"] += 1
                        value = None
                    elif role == "integer":
                        value = int(value)
                elif role == "datetime":
                    value = parse_datetime(str(original))
                else:
                    value = str(original)
                row[name] = value
            except (ValueError, TypeError) as exc:
                q["invalid"] += 1
                if len(q["invalid_examples"]) < 20:
                    q["invalid_examples"].append({"source_row": raw["__source_row__"], "raw": original, "error": str(exc)})
                row[name] = None
        typed.append(row)
    if cleaning["outliers"] == "flag_iqr":
        for name, spec in fields.items():
            if spec["role"] not in {"continuous", "integer"}:
                continue
            vals = np.array([r[name] for r in typed if r[name] is not None], dtype=float)
            if vals.size < 4:
                quality["fields"][name]["iqr_outliers"] = {"status": "not_calculated", "reason": "fewer than 4 valid values"}
                continue
            q1, q3 = np.percentile(vals, [25, 75])
            iqr = q3 - q1
            lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            flagged = [r["__source_row__"] for r in typed if r[name] is not None and not lo <= float(r[name]) <= hi]
            quality["fields"][name]["iqr_outliers"] = {"q1": q1, "q3": q3, "lower": lo, "upper": hi,
                                                          "flagged_source_rows": flagged, "removed": False}
    return typed, quality, headers


def categories(rows: list[dict], name: str, fields: dict, cleaning: dict) -> list[str]:
    vals = {r[name] for r in rows if r.get(name) is not None}
    if fields[name]["role"] not in {"categorical", "identifier"}:
        raise PlanError(f"group/category field {name!r} must be categorical or identifier")
    order = fields[name].get("category_order", [])
    if order:
        if set(order) != vals:
            raise PlanError(f"category_order for {name!r} must exactly cover observed categories; missing={sorted(vals-set(order))}, extra={sorted(set(order)-vals)}")
        return list(order)
    return sorted(vals, key=str)


def check_group_count(groups: list[str], fig: dict, export: dict) -> None:
    maximum = int(fig.get("max_groups", export.get("max_groups", 8)))
    if maximum < 1 or maximum > len(PALETTE):
        raise PlanError(f"max_groups must be 1..{len(PALETTE)} for redundant color/shape/line encodings")
    if len(groups) > maximum:
        raise PlanError(f"{len(groups)} groups exceed max_groups={maximum}; no top-k truncation is performed. Facet or revise the question explicitly.")


def role(fields: dict, name: str, accepted: set[str], where: str) -> None:
    if name not in fields:
        raise PlanError(f"{where}: field {name!r} has no explicit mapping")
    if fields[name]["role"] not in accepted:
        raise PlanError(f"{where}: {name!r} role {fields[name]['role']!r} is not one of {sorted(accepted)}")


def valid_pairs(rows: list[dict], needed: list[str], fields: dict, cleaning: dict) -> tuple[list[dict], dict]:
    kept, excluded = [], []
    for row in rows:
        reasons = []
        for name in needed:
            value = row.get(name)
            if value is None:
                if fields[name]["role"] in {"categorical", "identifier"} and cleaning["categorical_missing"] == "explicit_missing_category":
                    continue
                reasons.append(name)
        if reasons:
            excluded.append({"source_row": row["__source_row__"], "fields": reasons})
        else:
            kept.append(row)
    return kept, {"excluded_rows": len(excluded), "excluded_examples": excluded[:100], "exclusion_rule": "per-plot complete fields only; no imputation"}


def check_axis(rows: list[dict], name: str | None, axis: str, scale: str, fields: dict) -> None:
    if scale not in {"linear", "log"}:
        raise PlanError(f"{axis}_scale must be 'linear' or 'log'")
    if scale == "log":
        if name is None or fields[name]["role"] not in {"continuous", "integer"}:
            raise PlanError(f"log {axis}-axis requires a numeric field")
        bad = [r["__source_row__"] for r in rows if r.get(name) is not None and float(r[name]) <= 0]
        if bad:
            raise PlanError(f"log {axis}-axis requires strictly positive {name!r}; nonpositive source rows {bad[:20]}; values were not clipped or removed")


def aggregate(rows: list[dict], x: str, y: str | None, group: str | None, agg: str, error: str) -> list[dict]:
    if agg not in {"mean", "median", "sum", "count"}:
        raise PlanError("aggregate must be mean, median, sum, or count")
    if error not in {"none", "sd", "se", "ci95_normal"}:
        raise PlanError("error must be none, sd, se, or ci95_normal")
    if error != "none" and agg != "mean":
        raise PlanError("error bars sd/se/ci95_normal are defined here only for aggregate='mean'")
    buckets: dict[tuple, list[dict]] = {}
    for row in rows:
        key = (row[x], row[group] if group else "")
        buckets.setdefault(key, []).append(row)
    output = []
    for (xv, gv), items in buckets.items():
        vals = np.array([float(r[y]) for r in items if y and r[y] is not None], dtype=float) if agg != "count" else np.array([], dtype=float)
        if agg == "count":
            value = len(items)
        elif not vals.size:
            continue
        elif agg == "mean":
            value = float(np.mean(vals))
        elif agg == "median":
            value = float(np.median(vals))
        else:
            value = float(np.sum(vals))
        rec = {"x": xv, "group": gv, "value": value, "n": len(items), "error": None}
        if error != "none":
            if vals.size < 2:
                raise PlanError(f"{error} requires at least two observations in every aggregated cell; group={gv!r}, x={xv!r}, n={vals.size}")
            sd = float(np.std(vals, ddof=1))
            se = sd / math.sqrt(vals.size)
            rec["sd"] = sd
            rec["se"] = se
            rec["error"] = {"sd": sd, "se": se, "ci95_normal": 1.96 * se}[error]
        output.append(rec)
    return sorted(output, key=lambda r: (str(r["group"]), str(r["x"])))


def error_text(error: str) -> str:
    return {
        "none": "No error bars.",
        "sd": "Error bars: ±1 sample standard deviation (SD), SD=sqrt(sum((x-mean)^2)/(n-1)).",
        "se": "Error bars: ±1 standard error of the mean (SE), SE=SD/sqrt(n).",
        "ci95_normal": "Error bars: normal-approximation 95% CI, mean ±1.96×SE; not an exact small-sample Student-t interval.",
    }[error]


def rankdata(values: np.ndarray) -> np.ndarray:
    order = np.argsort(values, kind="mergesort")
    ranks = np.empty(len(values), dtype=float)
    sorted_values = values[order]
    i = 0
    while i < len(values):
        j = i + 1
        while j < len(values) and sorted_values[j] == sorted_values[i]:
            j += 1
        ranks[order[i:j]] = (i + j - 1) / 2 + 1
        i = j
    return ranks


def correlation(rows: list[dict], names: list[str], method: str) -> tuple[np.ndarray, np.ndarray, list[str]]:
    warnings = []
    rmat = np.full((len(names), len(names)), np.nan)
    nmat = np.zeros((len(names), len(names)), dtype=int)
    for i, a in enumerate(names):
        for j, b in enumerate(names):
            pairs = [(float(r[a]), float(r[b])) for r in rows if r.get(a) is not None and r.get(b) is not None]
            nmat[i, j] = len(pairs)
            if len(pairs) < 3:
                warnings.append(f"correlation {a}/{b}: n={len(pairs)} <3; coefficient undefined")
                continue
            x = np.array([p[0] for p in pairs])
            y = np.array([p[1] for p in pairs])
            if method == "spearman":
                x, y = rankdata(x), rankdata(y)
            if np.std(x) == 0 or np.std(y) == 0:
                warnings.append(f"correlation {a}/{b}: constant input; coefficient undefined")
                continue
            rmat[i, j] = float(np.corrcoef(x, y)[0, 1])
    return rmat, nmat, warnings


def parity_metrics(rows: list[dict], x: str, y: str) -> dict:
    obs = np.array([float(r[x]) for r in rows])
    pred = np.array([float(r[y]) for r in rows])
    residual = pred - obs
    sst = float(np.sum((obs - np.mean(obs)) ** 2))
    return {
        "n": len(rows), "mae": float(np.mean(np.abs(residual))),
        "rmse": float(np.sqrt(np.mean(residual ** 2))), "bias_pred_minus_obs": float(np.mean(residual)),
        "r2_obs_reference": None if sst == 0 else float(1 - np.sum(residual ** 2) / sst),
        "definitions": "residual=predicted-observed; MAE=mean(|residual|); RMSE=sqrt(mean(residual^2)); bias=mean(residual); R2=1-SSE/sum((observed-mean(observed))^2), may be negative; constant observed => undefined",
    }


def setup_figure(fig: dict, export: dict) -> tuple[Any, Any, int, float, float]:
    dpi = int(fig.get("dpi", export.get("dpi", 300)))
    width = float(fig.get("width_in", export.get("width_in", 3.5)))
    height = float(fig.get("height_in", export.get("height_in", 2.8)))
    font_size = float(fig.get("font_size", export.get("font_size", 8.5)))
    if dpi < 300 or width < 2.5 or height < 2.0 or font_size < 8:
        raise PlanError("export requires dpi>=300, width>=2.5in, height>=2.0in, font_size>=8pt")
    plt.rcParams.update({"font.size": font_size, "axes.linewidth": 0.8, "lines.linewidth": 1.2,
                         "savefig.dpi": dpi, "svg.fonttype": "none", "pdf.fonttype": 42,
                         "axes.grid": True, "grid.alpha": 0.22, "grid.linewidth": 0.6})
    figure, ax = plt.subplots(figsize=(width, height), constrained_layout=True)
    return figure, ax, dpi, width, height


def save_plot_data(path: Path, rows: list[dict], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json_value(row.get(k)) for k in columns})


def render_figure(fig: dict, rows: list[dict], fields: dict, cleaning: dict, export: dict, out: Path) -> dict:
    require_keys(fig, ["id", "type", "title"], "figure")
    fid = safe_id(fig["id"], "figure")
    kind = fig["type"]
    if kind not in SUPPORTED:
        raise PlanError(f"figure {fid}: unsupported type {kind!r}; choose {sorted(SUPPORTED)}")
    x, y, group = fig.get("x"), fig.get("y"), fig.get("group")
    needed, groups = [], []
    if kind == "correlation":
        names = fig.get("fields")
        if not isinstance(names, list) or len(names) < 2:
            raise PlanError("correlation requires at least two fields")
        for name in names:
            role(fields, name, {"continuous", "integer"}, fid)
        needed = names
    else:
        if kind == "hist":
            require_keys(fig, ["x"], fid)
            role(fields, x, {"continuous", "integer"}, fid)
            needed = [x]
        elif kind in {"box", "violin"}:
            require_keys(fig, ["x", "y"], fid)
            role(fields, x, {"categorical", "identifier"}, fid)
            role(fields, y, {"continuous", "integer"}, fid)
            needed = [x, y]
        elif kind == "bar" and fig.get("aggregate", "count") == "count" and y is None:
            require_keys(fig, ["x"], fid)
            role(fields, x, {"categorical", "identifier"}, fid)
            needed = [x]
        else:
            require_keys(fig, ["x", "y"], fid)
            accepted_x = {"continuous", "integer", "datetime"} if kind in {"scatter", "line", "parity"} else {"categorical", "identifier"}
            if kind == "line" and fields.get(x, {}).get("role") in {"categorical", "identifier"}:
                accepted_x |= {"categorical", "identifier"}
            role(fields, x, accepted_x, fid)
            role(fields, y, {"continuous", "integer"}, fid)
            needed = [x, y]
        if group:
            role(fields, group, {"categorical", "identifier"}, fid)
            needed.append(group)
    if kind in {"box", "violin", "bar"} and group and group == x:
        raise PlanError(f"{fid}: group and x must differ")
    if kind == "correlation":
        # Correlation is pairwise complete by definition here.  Restricting to
        # rows complete for every matrix field would silently change pairwise n.
        used = rows
        exclusion = {"excluded_rows": 0, "excluded_examples": [],
                     "exclusion_rule": "pairwise complete observations per coefficient; no matrix-wide listwise deletion or imputation"}
    else:
        used, exclusion = valid_pairs(rows, needed, fields, cleaning)
    if not used:
        raise PlanError(f"{fid}: no plottable rows after explicit per-plot missing exclusion")
    if group:
        groups = categories(used, group, fields, cleaning)
        check_group_count(groups, fig, export)
    if kind in {"box", "violin", "bar"}:
        groups = categories(used, x, fields, cleaning)
        check_group_count(groups, fig, export)
    xscale, yscale = fig.get("x_scale", "linear"), fig.get("y_scale", "linear")
    check_axis(used, x, "x", xscale, fields)
    check_axis(used, y if kind != "correlation" else None, "y", yscale, fields)
    if kind == "bar" and (xscale == "log" or yscale == "log"):
        raise PlanError("bar charts require linear axes and a zero baseline; use dot/scatter positions for log comparisons")
    if kind == "hist" and yscale == "log":
        raise PlanError("hist y_scale='log' is not supported because empty bins make log counts undefined")
    if kind == "parity":
        if xscale != yscale:
            raise PlanError("parity axes must use the same scale for a geometrically valid 1:1 reference")
        ux, uy = str(fields[x]["unit"]), str(fields[y]["unit"])
        if ux != uy and not fig.get("allow_unit_mismatch", False):
            raise PlanError(f"parity units differ ({ux!r} vs {uy!r}); convert explicitly or set allow_unit_mismatch with rationale")

    figure, ax, dpi, width, height = setup_figure(fig, export)
    # Set scales before categorical tick labels: even a subsequent linear-scale
    # call can reinstall Matplotlib's numeric AutoLocator.
    ax.set_xscale(xscale)
    ax.set_yscale(yscale)
    stats: dict[str, Any] = {}
    plot_columns = ["__source_row__"] + needed
    caption_details = []
    try:
        if kind == "scatter" or kind == "parity":
            for gi, gv in enumerate(groups or [None]):
                subset = [r for r in used if not group or r[group] == gv]
                ax.scatter([r[x] for r in subset], [r[y] for r in subset], s=28,
                           color=PALETTE[gi], marker=MARKERS[gi], alpha=0.78, linewidths=0.45,
                           edgecolors="black", label=str(gv) if group else None)
            if kind == "parity":
                all_values = np.array([float(r[v]) for r in used for v in (x, y)])
                lo, hi = float(np.min(all_values)), float(np.max(all_values))
                if lo == hi:
                    pad = max(1.0, abs(lo) * 0.05)
                else:
                    pad = (hi - lo) * 0.05
                limits = (lo - pad, hi + pad)
                if xscale == "log":
                    limits = (max(lo * 0.9, np.finfo(float).tiny), hi * 1.1)
                ax.plot(limits, limits, color="black", linestyle="--", linewidth=1, label="1:1 reference")
                ax.set_xlim(limits)
                ax.set_ylim(limits)
                ax.set_aspect("equal", adjustable="box")
                stats["overall"] = parity_metrics(used, x, y)
                if group:
                    stats["by_group"] = {str(g): parity_metrics([r for r in used if r[group] == g], x, y) for g in groups}
                caption_details.append("Dashed line is y=x; axes use identical limits and aspect. " + stats["overall"]["definitions"])
        elif kind == "line":
            agg = fig.get("aggregate", "none")
            err = fig.get("error", "none")
            categorical_x_order = fields[x].get("category_order", []) if fields[x]["role"] in {"categorical", "identifier"} else []
            if fields[x]["role"] in {"categorical", "identifier"} and not categorical_x_order:
                raise PlanError("line with categorical x requires fields.<x>.category_order to encode an explicit order")
            def line_x_key(value: Any) -> Any:
                return categorical_x_order.index(value) if categorical_x_order else value
            if agg == "none" and err != "none":
                raise PlanError("line error bars require an explicit aggregate")
            if agg == "none":
                for gv in groups or [None]:
                    subset = [r for r in used if not group or r[group] == gv]
                    keys = [r[x] for r in subset]
                    if len(set(keys)) != len(keys):
                        raise PlanError("line has repeated x values within a series; specify aggregate explicitly or provide unique ordered observations")
                for gi, gv in enumerate(groups or [None]):
                    subset = sorted([r for r in used if not group or r[group] == gv], key=lambda r: line_x_key(r[x]))
                    ax.plot([r[x] for r in subset], [r[y] for r in subset], color=PALETTE[gi], marker=MARKERS[gi],
                            linestyle=LINESTYLES[gi], markersize=4, label=str(gv) if group else None)
                stats["points_per_series"] = {str(g): sum(1 for r in used if not group or r[group] == g) for g in (groups or ["all"])}
            else:
                recs = aggregate(used, x, y, group, agg, err)
                for gi, gv in enumerate(groups or [""]):
                    rr = sorted([r for r in recs if r["group"] == (gv or "")], key=lambda r: line_x_key(r["x"]))
                    ax.errorbar([r["x"] for r in rr], [r["value"] for r in rr], yerr=[r["error"] for r in rr] if err != "none" else None,
                                color=PALETTE[gi], marker=MARKERS[gi], linestyle=LINESTYLES[gi], capsize=3,
                                markersize=4, label=str(gv) if group else None)
                stats["aggregated_cells"] = recs
                caption_details.append(f"Line connects ordered x after explicit {agg} aggregation. {error_text(err)}")
                save_plot_data(out / "statistics" / f"{fid}_summary.csv", recs, ["x", "group", "value", "n", "sd", "se", "error"])
        elif kind == "bar":
            agg = fig.get("aggregate", "count" if y is None else "mean")
            err = fig.get("error", "none")
            recs = aggregate(used, x, y, group, agg, err)
            series = categories(used, group, fields, cleaning) if group else [""]
            check_group_count(series, fig, export)
            positions = np.arange(len(groups), dtype=float)
            width_bar = 0.8 / len(series)
            for gi, gv in enumerate(series):
                rr = [next((r for r in recs if r["x"] == cat and r["group"] == gv), None) for cat in groups]
                vals = [r["value"] if r else np.nan for r in rr]
                errs = [r["error"] if r and r["error"] is not None else 0 for r in rr]
                bars = ax.bar(positions + (gi - (len(series)-1)/2)*width_bar, vals, width=width_bar*0.92,
                              color=PALETTE[gi], hatch=HATCHES[gi], edgecolor="black", linewidth=0.55,
                              yerr=errs if err != "none" else None, capsize=3, label=str(gv) if group else None)
            ax.set_xticks(positions, groups)
            ax.set_ylim(bottom=0)
            ax.set_ylabel("Count [rows]" if agg == "count" and y is None else f"{agg.capitalize()} of {field_label(fields, y)}")
            stats["aggregated_cells"] = recs
            caption_details.append(f"Bars start at zero. Values are {agg} per displayed category; counts are row counts before any significance testing. {error_text(err)}")
            save_plot_data(out / "statistics" / f"{fid}_summary.csv", recs, ["x", "group", "value", "n", "sd", "se", "error"])
        elif kind in {"box", "violin"}:
            data = [[float(r[y]) for r in used if r[x] == cat] for cat in groups]
            if kind == "violin" and any(len(v) < 2 or np.std(v) == 0 for v in data):
                raise PlanError("violin requires n>=2 and nonconstant values in every category; use box or points instead")
            positions = np.arange(1, len(groups) + 1)
            if kind == "box":
                artists = ax.boxplot(data, positions=positions, patch_artist=True, widths=0.62, showmeans=False,
                                     medianprops={"color": "black", "linewidth": 1.3},
                                     flierprops={"marker": "o", "markersize": 3, "alpha": 0.55})
                for i, patch in enumerate(artists["boxes"]):
                    patch.set_facecolor(PALETTE[i]); patch.set_hatch(HATCHES[i]); patch.set_alpha(0.75)
                caption_details.append("Box: Q1, median, Q3; whiskers extend to observations within 1.5×IQR; points beyond are plotted individually, not deleted.")
            else:
                artists = ax.violinplot(data, positions=positions, widths=0.8, showextrema=False)
                for i, body in enumerate(artists["bodies"]):
                    body.set_facecolor(PALETTE[i]); body.set_hatch(HATCHES[i]); body.set_edgecolor("black"); body.set_alpha(0.65)
                for i, vals in enumerate(data):
                    q1, med, q3 = np.percentile(vals, [25, 50, 75])
                    ax.plot([positions[i]-0.15, positions[i]+0.15], [med, med], color="black", linewidth=1.5)
                    ax.plot([positions[i], positions[i]], [q1, q3], color="black", linewidth=3)
                caption_details.append("Violin: Gaussian kernel density estimated separately per category; black center=median, thick bar=Q1–Q3; density is not a sample-size encoding.")
            ax.set_xticks(positions, [f"{g}\n(n={len(v)})" for g, v in zip(groups, data)])
            stats["category_n"] = {str(g): len(v) for g, v in zip(groups, data)}
        elif kind == "hist":
            vals_all = np.array([float(r[x]) for r in used])
            bins = fig.get("bins", "fd")
            transform = xscale == "log"
            work = np.log10(vals_all) if transform else vals_all
            if isinstance(bins, int):
                if bins < 5 or bins > 100:
                    raise PlanError("hist integer bins must be 5..100")
                edges_work = np.linspace(float(np.min(work)), float(np.max(work)), bins + 1)
                rule = f"{bins} equal-width bins in {'log10' if transform else 'data'} space"
            elif bins == "fd":
                q1, q3 = np.percentile(work, [25, 75])
                iqr = q3 - q1
                width_bin = 2 * iqr / (len(work) ** (1/3))
                if width_bin <= 0 or not math.isfinite(width_bin):
                    count = max(5, min(50, math.ceil(math.sqrt(len(work)))))
                    edges_work = np.linspace(float(np.min(work)), float(np.max(work)), count + 1)
                    rule = f"FD fallback to sqrt(n)={count} bins in {'log10' if transform else 'data'} space"
                else:
                    count = max(5, min(100, math.ceil((np.max(work)-np.min(work))/width_bin)))
                    edges_work = np.linspace(float(np.min(work)), float(np.max(work)), count + 1)
                    rule = f"Freedman–Diaconis width 2×IQR/n^(1/3), clipped to 5..100 bins, in {'log10' if transform else 'data'} space"
            else:
                raise PlanError("hist bins must be integer 5..100 or 'fd'")
            if np.min(work) == np.max(work):
                raise PlanError("hist requires nonconstant x values")
            edges = 10 ** edges_work if transform else edges_work
            density = bool(fig.get("density", False))
            hist_records = []
            for gi, gv in enumerate(groups or [None]):
                vals = np.array([float(r[x]) for r in used if not group or r[group] == gv])
                counts, _ = np.histogram(vals, bins=edges, density=density)
                ax.stairs(counts, edges, color=PALETTE[gi], linestyle=LINESTYLES[gi], linewidth=1.5,
                          label=str(gv) if group else None, fill=not bool(group), alpha=0.32 if not group else 1.0)
                for left, right, value in zip(edges[:-1], edges[1:], counts):
                    hist_records.append({"group": gv or "", "left": left, "right": right, "density" if density else "count": value})
            ax.set_ylabel("Density [1/(" + str(fields[x]["unit"]) + ")]" if density and str(fields[x]["unit"]).lower() != "unitless" else ("Density" if density else "Count [rows]"))
            stats["bins"] = {"rule": rule, "edges": edges.tolist(), "density": density}
            save_plot_data(out / "statistics" / f"{fid}_bins.csv", hist_records, ["group", "left", "right", "density" if density else "count"])
            caption_details.append(f"Histogram {rule}; common edges for all groups; y={'probability density (area sums to one per series)' if density else 'row counts'}; no smoothing.")
        elif kind == "correlation":
            names = fig["fields"]
            method = fig.get("method", "pearson")
            if method not in {"pearson", "spearman"}:
                raise PlanError("correlation method must be pearson or spearman")
            rmat, nmat, warns = correlation(used, names, method)
            cmap = LinearSegmentedColormap.from_list("cb_diverging", ["#2166AC", "#F7F7F7", "#B2182B"])
            cmap.set_bad("#DDDDDD")
            image = ax.imshow(np.ma.masked_invalid(rmat), vmin=-1, vmax=1, cmap=cmap)
            ax.set_xticks(range(len(names)), [fields[n].get("label", n) for n in names], rotation=45, ha="right")
            ax.set_yticks(range(len(names)), [fields[n].get("label", n) for n in names])
            for i in range(len(names)):
                for j in range(len(names)):
                    text = "n<3" if nmat[i,j] < 3 else ("undefined" if not np.isfinite(rmat[i,j]) else f"{rmat[i,j]:.2f}\nn={nmat[i,j]}")
                    text_color = (contrasting_text_color(image.cmap(image.norm(rmat[i,j])))
                                  if np.isfinite(rmat[i,j]) else "#000000")
                    ax.text(j, i, text, ha="center", va="center", color=text_color,
                            fontsize=max(8, plt.rcParams["font.size"]-0.5))
            cbar = figure.colorbar(image, ax=ax, fraction=0.046, pad=0.04)
            cbar.set_label(f"{method.capitalize()} r [-1, 1]")
            ax.grid(False)
            stats.update({"method": method, "coefficients": rmat.tolist(), "pairwise_n": nmat.tolist(), "warnings": warns})
            records = []
            for i, a in enumerate(names):
                for j, b in enumerate(names):
                    records.append({"field_x": a, "field_y": b, "r": rmat[i,j], "n": nmat[i,j]})
            save_plot_data(out / "statistics" / f"{fid}_correlation.csv", records, ["field_x", "field_y", "r", "n"])
            caption_details.append(f"{method.capitalize()} correlation uses pairwise complete numeric rows, minimum n=3; gray/undefined marks constant or insufficient data; color scale fixed to [-1,1]. Correlation is not causation.")

        if kind != "bar" and y:
            ax.set_ylabel(field_label(fields, y))
        if x and kind != "correlation":
            ax.set_xlabel(field_label(fields, x))
        if x and fields.get(x, {}).get("role") == "datetime":
            figure.autofmt_xdate()
        if kind in {"bar", "box", "violin"} and max(len(str(g)) for g in groups) > 12:
            ax.tick_params(axis="x", labelrotation=30)
        if group or kind == "parity":
            ax.legend(frameon=False, fontsize=max(8, plt.rcParams["font.size"]-0.5))
        ax.set_axisbelow(True)
        figure.suptitle(fig["title"], fontsize=plt.rcParams["font.size"]+1.5, fontweight="bold")
        fig_dir = out / "figures"
        fig_dir.mkdir(parents=True, exist_ok=True)
        png, svg = fig_dir / f"{fid}.png", fig_dir / f"{fid}.svg"
        figure.savefig(png, dpi=dpi, facecolor="white", metadata={"Software": f"viz_engine {VERSION}"})
        figure.savefig(svg, facecolor="white", metadata={"Date": None})
    finally:
        plt.close(figure)

    source_name = "source hash recorded in source_evidence.json"
    caption = (f"{fig['title']}. {kind} plot; " +
               (f"fields={', '.join(needed)}; " if needed else "") +
               f"rows after duplicate policy={len(rows)}, plotted={len(used)}, excluded for missing/invalid needed fields={exclusion['excluded_rows']}. "
               f"Missing: numeric values excluded only per plot, never imputed; categorical policy={cleaning['categorical_missing']}. "
               f"Duplicate policy={cleaning['duplicates']['action']} on {cleaning['duplicates'].get('subset') or 'all source columns'}. "
               f"Axes: x={xscale}, y={yscale}; units appear in axis labels. Groups use Okabe–Ito colors plus redundant marker/line/hatch encodings; no human visual approval is implied. " +
               " ".join(caption_details) + f" {source_name}.")
    result = {"id": fid, "type": kind, "title": fig["title"], "fields": needed,
              "x_scale": xscale, "y_scale": yscale, "group": group, "group_levels": groups,
              "rows_after_duplicates": len(rows), "rows_plotted": len(used), **exclusion,
              "caption": caption, "statistics": stats,
              "files": {"png": str(png.relative_to(out)), "svg": str(svg.relative_to(out)),
                        "plot_data": str((out / "plot_data" / f"{fid}.csv").relative_to(out))}}
    save_plot_data(out / "plot_data" / f"{fid}.csv", used, plot_columns)
    (out / "captions").mkdir(parents=True, exist_ok=True)
    (out / "captions" / f"{fid}.txt").write_text(caption + "\n", encoding="utf-8")
    return result


def preflight_figure(record: dict, out: Path, export: dict, figplan: dict) -> dict:
    png = out / record["files"]["png"]
    svg = out / record["files"]["svg"]
    expected_dpi = int(figplan.get("dpi", export.get("dpi", 300)))
    expected_w = float(figplan.get("width_in", export.get("width_in", 3.5)))
    expected_h = float(figplan.get("height_in", export.get("height_in", 2.8)))
    checks: dict[str, Any] = {}
    with Image.open(png) as im:
        im.verify()
    with Image.open(png) as im:
        width_px, height_px = im.size
        dpi_meta = im.info.get("dpi", (None, None))
        checks.update({"png_format": im.format, "png_width_px": width_px, "png_height_px": height_px,
                       "png_dpi_metadata": dpi_meta, "mode": im.mode})
    checks["png_dimensions_pass"] = abs(width_px - round(expected_w*expected_dpi)) <= 2 and abs(height_px - round(expected_h*expected_dpi)) <= 2
    checks["png_dpi_pass"] = bool(dpi_meta[0] and abs(dpi_meta[0]-expected_dpi) < 1)
    text = svg.read_text(encoding="utf-8")
    checks["svg_xml_root_pass"] = "<svg" in text and "</svg>" in text
    checks["svg_nonempty_drawing_pass"] = any(tag in text for tag in ("<path", "<polyline", "<rect", "<image"))
    checks["svg_live_text"] = "<text" in text
    checks["png_sha256"] = sha256(png)
    checks["svg_sha256"] = sha256(svg)
    checks["hashes_are_sha256"] = bool(re.fullmatch(r"[0-9a-f]{64}", checks["png_sha256"]) and re.fullmatch(r"[0-9a-f]{64}", checks["svg_sha256"]))
    checks["axis_contract_pass"] = record["x_scale"] in {"linear", "log"} and record["y_scale"] in {"linear", "log"}
    checks["visual_review"] = "not_performed; automated structure/hash/axis-contract checks only"
    failed = [k for k, v in checks.items() if k.endswith("_pass") and v is False]
    if failed:
        raise PlanError(f"figure {record['id']} output preflight failed: {failed}")
    return checks


def select_font(plan: dict) -> dict:
    export = plan.get("export", {})
    requested = export.get("font")
    candidates = ([requested] if requested else []) + ["Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "Arial Unicode MS", "DejaVu Sans"]
    text = json.dumps(plan, ensure_ascii=False)
    required = {ord(c) for c in text if ord(c) > 127 and not c.isspace()}
    available = {f.name: f.fname for f in font_manager.fontManager.ttflist}
    attempts, best = [], None
    for name in candidates:
        if not name or name not in available:
            attempts.append({"font": name, "status": "not_found"})
            continue
        path = available[name]
        face = ft2font.FT2Font(path)
        missing = sorted(cp for cp in required if face.get_char_index(cp) == 0)
        attempts.append({"font": name, "path": path, "missing_codepoints": len(missing)})
        if not missing:
            best = (name, path)
            break
        if best is None:
            best = None
    if best is None:
        chars = "".join(chr(cp) for cp in sorted(required))[:200]
        raise PlanError(f"no configured/available font covers all non-ASCII characters. Needed sample: {chars!r}; attempts={attempts}. Use an installed font explicitly; no fonts are installed by this skill.")
    plt.rcParams["font.family"] = best[0]
    plt.rcParams["axes.unicode_minus"] = False
    return {"selected": best[0], "path": best[1], "attempts": attempts, "all_plan_glyphs_covered": True,
            "note": "Font coverage check is not a human rendering review; SVG retains live text and requires this font on the viewing system."}


def contract_template(contract: Any) -> dict:
    """Return an output skeleton while retaining every declared contract field."""
    if isinstance(contract, list):
        result = {}
        for item in contract:
            if isinstance(item, str):
                result[item] = None
            elif isinstance(item, dict):
                name = item.get("name", item.get("field", item.get("key")))
                if name:
                    result[name] = None
        return result
    if not isinstance(contract, dict):
        return {}
    if isinstance(contract.get("properties"), dict):
        result = {str(k): None for k in contract["properties"]}
        if isinstance(contract.get("required"), list):
            result.update({str(k): None for k in contract["required"] if isinstance(k, str)})
        return result
    for key in ("fields", "required_fields", "outputs"): 
        value = contract.get(key)
        if isinstance(value, list):
            return contract_template(value)
        if isinstance(value, dict):
            return {str(k): None for k in value}
    if isinstance(contract.get("required"), list) and all(isinstance(k, str) for k in contract["required"]):
        return {str(k): None for k in contract["required"]}
    # A direct field map or a literal result template.  Common JSON type names
    # are descriptors, not literal output values.
    reserved = {"description", "type", "required", "additionalProperties", "$schema", "title"}
    type_names = {"string", "number", "integer", "object", "array", "boolean", "null"}
    return {str(k): (None if (isinstance(v, dict) and ("type" in v or "description" in v)) or
                              (isinstance(v, str) and v.lower() in type_names) else json_value(v))
            for k, v in contract.items() if k not in reserved}


def make_result(case: dict, payload: dict) -> dict:
    case_id = case.get("case_id", case.get("id")) if isinstance(case, dict) else None
    contract = case.get("output_contract", {}) if isinstance(case, dict) else {}
    result = contract_template(contract)
    result.update(payload)
    result["case_id"] = case_id
    result["output_contract"] = json_value(contract)
    declared = set(contract_template(contract))
    result.setdefault("provenance", {})["contract_fields"] = sorted(declared)
    result["provenance"]["unmapped_contract_fields"] = sorted(k for k in declared if result.get(k) is None)
    return result


def run(args: argparse.Namespace) -> int:
    out = Path(args.output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    plan_path = Path(args.plan).resolve()
    case_path = Path(args.case).resolve() if args.case else None
    task_path = Path(args.task).resolve() if args.task else None
    case = read_json(case_path) if case_path else {"case_id": "synthetic-example", "output_contract": {}}
    plan = read_json(plan_path)
    log_path = out / "logs" / "run.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    def log(event: str, **data: Any) -> None:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(json_value({"event": event, "time_utc": dt.datetime.now(dt.timezone.utc).isoformat(), **data}), ensure_ascii=False) + "\n")
    try:
        if not isinstance(plan, dict) or plan.get("version") != "1.0":
            raise PlanError("plan must be an object with version='1.0'")
        if not isinstance(plan.get("figures"), list) or not plan["figures"]:
            raise PlanError("figures must be a non-empty list")
        ids = [safe_id(f.get("id"), "figure") for f in plan["figures"]]
        if len(ids) != len(set(ids)):
            raise PlanError("figure ids must be unique")
        font_info = select_font(plan)
        headers, raw_rows, source = source_and_rows(plan, plan_path, case_path)
        rows, quality, headers = clean_rows(headers, raw_rows, plan)
        export = plan.get("export", {})
        source_hash = source["sha256"]
        log("source_loaded", source=source, raw_rows=len(raw_rows))
        write_json(out / "quality.json", quality)
        write_json(out / "source_evidence.json", source)
        save_plot_data(out / "source_snapshot.csv", raw_rows, ["__source_row__"] + headers)
        save_plot_data(out / "data_clean.csv", rows, ["__source_row__"] + headers)
        resolved = dict(plan)
        resolved["source"] = dict(plan["source"])
        resolved["source"]["resolved_path"] = source["path"]
        resolved["source"]["sha256"] = source_hash
        write_json(out / "plan_resolved.json", resolved)
        figures, failures = [], []
        for fig in plan["figures"]:
            try:
                record = render_figure(fig, rows, plan["fields"], plan["cleaning"], export, out)
                record["preflight"] = preflight_figure(record, out, export, fig)
                figures.append(record)
                log("figure_complete", id=fig["id"], png_sha256=record["preflight"]["png_sha256"], svg_sha256=record["preflight"]["svg_sha256"])
            except Exception as exc:
                failure = {"id": fig.get("id"), "type": fig.get("type"), "status": "failed", "error": str(exc), "error_class": type(exc).__name__}
                failures.append(failure)
                log("figure_failed", **failure)
                log("figure_traceback", id=fig.get("id"), traceback=traceback.format_exc())
        captions = ["# Figure captions", "", "Automated captions; scientific interpretation and human visual review remain the analyst's responsibility.", ""]
        for record in figures:
            captions.extend([f"## {record['id']}", "", record["caption"], ""])
        (out / "captions.md").write_text("\n".join(captions), encoding="utf-8")
        status = "complete" if figures and not failures else ("partial" if figures else "failed")
        payload = {
            "status": status, "summary": f"Generated {len(figures)} figure(s); {len(failures)} failed.",
            "analysis_result": {"figures": figures, "failures": failures, "quality": quality},
            "figures": figures, "quality": quality, "errors": failures,
            "sources": [source] + ([{"path": str(case_path), "sha256": sha256(case_path)}] if case_path else []) + ([{"path": str(task_path), "sha256": sha256(task_path)}] if task_path and task_path.is_file() else []),
            "uncertainty": ["No human visual review or scientific-inference validation was performed.", "Per-plot exclusions and undefined correlations are reported; no imputation or automatic outlier removal was used."],
            "change_records": [{"stage": "duplicates", **quality["duplicate_policy"], "rows_dropped": len(quality["dropped_duplicate_source_rows"])},
                               {"stage": "missing", "policy": "exclude_per_plot", "imputation": False},
                               {"stage": "outliers", "policy": quality["outlier_policy"], "automatic_removal": False}],
            "visual_review": {"status": "not_performed", "automated_preflight_only": True},
            "provenance": {"engine_version": VERSION, "python": sys.version, "platform": platform.platform(),
                           "numpy": np.__version__, "matplotlib": matplotlib.__version__, "pillow": Image.__version__,
                           "plan_path": str(plan_path), "plan_sha256": sha256(plan_path),
                           "engine_sha256": sha256(Path(__file__).resolve()), "font": font_info,
                           "task_path": str(task_path) if task_path else None, "task_sha256": sha256(task_path) if task_path and task_path.is_file() else None},
        }
        result = make_result(case, payload)
        write_json(out / "result.json", result)
        manifest = {"algorithm": "sha256", "files": {}}
        for path in sorted(p for p in out.rglob("*") if p.is_file() and p.name != "manifest.json"):
            manifest["files"][str(path.relative_to(out))] = {"sha256": sha256(path), "bytes": path.stat().st_size}
        write_json(out / "manifest.json", manifest)
        log("run_complete", status=status, figures=len(figures), failures=len(failures))
        # Refresh manifest to include the final log entry; result itself does not
        # contain a self-referential hash.
        for path in sorted(p for p in out.rglob("*") if p.is_file() and p.name != "manifest.json"):
            manifest["files"][str(path.relative_to(out))] = {"sha256": sha256(path), "bytes": path.stat().st_size}
        write_json(out / "manifest.json", manifest)
        print(json.dumps({"status": status, "figures": len(figures), "failures": len(failures), "output": str(out)}, ensure_ascii=False))
        return 0 if status == "complete" else (3 if status == "partial" else 2)
    except Exception as exc:
        log("run_failed", error=str(exc), error_class=type(exc).__name__, traceback=traceback.format_exc())
        payload = {"status": "failed", "summary": str(exc), "analysis_result": None, "figures": [], "errors": [{"error": str(exc), "error_class": type(exc).__name__}],
                   "sources": [], "uncertainty": ["Execution failed before a complete result could be produced."],
                   "change_records": [], "visual_review": {"status": "not_performed"}, "provenance": {"engine_version": VERSION, "plan_path": str(plan_path)}}
        write_json(out / "result.json", make_result(case, payload))
        print(json.dumps({"status": "failed", "error": str(exc), "output": str(out)}, ensure_ascii=False), file=sys.stderr)
        return 2


def inspect(args: argparse.Namespace) -> int:
    root = Path(args.input_dir).resolve()
    output = Path(args.output).resolve()
    records = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in {".csv", ".sqlite", ".sqlite3", ".db"}:
            continue
        item: dict[str, Any] = {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256(path)}
        try:
            if path.suffix.lower() == ".csv":
                with open(path, "r", encoding=args.encoding, newline="") as f:
                    reader = csv.reader(f)
                    item["header"] = next(reader, [])
                    item["sample_rows"] = [next(reader, []) for _ in range(3)]
            else:
                uri = "file:" + path.as_posix().replace("?", "%3f").replace("#", "%23") + "?mode=ro"
                con = sqlite3.connect(uri, uri=True)
                try:
                    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                    item["tables"] = {}
                    for table in tables:
                        safe = table.replace('"', '""')
                        item["tables"][table] = {"columns": [{"name": r[1], "declared_type": r[2]} for r in con.execute(f'PRAGMA table_info("{safe}")')],
                                                 "row_count": con.execute(f'SELECT COUNT(*) FROM "{safe}"').fetchone()[0]}
                finally:
                    con.close()
        except Exception as exc:
            item["error"] = str(exc)
        records.append(item)
    result = {"status": "complete", "input_dir": str(root), "files": records,
              "note": "Discovery only. Read the supplied data dictionary and task text; do not infer units from column names."}
    write_json(output, result)
    print(json.dumps({"status": "complete", "files": len(records), "output": str(output)}, ensure_ascii=False))
    return 0


def init_result(args: argparse.Namespace) -> int:
    case_path = Path(args.case).resolve()
    case = read_json(case_path)
    out = Path(args.output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    payload = {"status": "partial", "summary": args.reason,
               "analysis_result": None, "figures": [],
               "errors": [{"status": "not_run", "reason": args.reason}],
               "sources": [{"path": str(case_path), "sha256": sha256(case_path)}],
               "uncertainty": ["No source analysis or figure generation has completed yet."],
               "change_records": [], "visual_review": {"status": "not_performed"},
               "provenance": {"engine_version": VERSION, "initialized_utc": dt.datetime.now(dt.timezone.utc).isoformat()}}
    write_json(out / "result.json", make_result(case, payload))
    print(json.dumps({"status": "partial", "output": str(out / "result.json")}, ensure_ascii=False))
    return 0


def verify(args: argparse.Namespace) -> int:
    out = Path(args.output).resolve()
    manifest_path = out / "manifest.json"
    if not manifest_path.is_file():
        print(json.dumps({"status": "failed", "error": "manifest.json not found"}))
        return 2
    manifest = read_json(manifest_path)
    mismatches = []
    for name, record in manifest.get("files", {}).items():
        path = out / name
        if not path.is_file():
            mismatches.append({"path": name, "error": "missing"})
            continue
        actual = sha256(path)
        if actual != record.get("sha256") or path.stat().st_size != record.get("bytes"):
            mismatches.append({"path": name, "expected": record.get("sha256"), "actual": actual})
    result_path = out / "result.json"
    if result_path.is_file():
        result = read_json(result_path)
        for figure in result.get("figures", []):
            pre = figure.get("preflight", {})
            for kind in ("png", "svg"):
                path = out / figure["files"][kind]
                key = kind + "_sha256"
                if not path.is_file() or sha256(path) != pre.get(key):
                    mismatches.append({"path": figure["files"][kind], "error": "figure/result hash mismatch"})
    status = "complete" if not mismatches else "failed"
    print(json.dumps({"status": status, "checked_files": len(manifest.get("files", {})), "mismatches": mismatches}, ensure_ascii=False))
    return 0 if status == "complete" else 4


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="execute a validated visualization plan")
    r.add_argument("--plan", required=True)
    r.add_argument("--case", help="original case.json; preserves case_id and output_contract")
    r.add_argument("--task", help="original task.md for hash evidence")
    r.add_argument("--output", required=True)
    r.set_defaults(func=run)
    n = sub.add_parser("init-result", help="save an honest partial result before analysis")
    n.add_argument("--case", required=True)
    n.add_argument("--output", required=True)
    n.add_argument("--reason", default="Inspection in progress; no figures generated yet.")
    n.set_defaults(func=init_result)
    i = sub.add_parser("inspect", help="read-only CSV/SQLite schema discovery")
    i.add_argument("--input-dir", default="/input")
    i.add_argument("--output", required=True)
    i.add_argument("--encoding", default="utf-8-sig")
    i.set_defaults(func=inspect)
    v = sub.add_parser("verify", help="recompute manifest and figure SHA-256 hashes")
    v.add_argument("--output", required=True)
    v.set_defaults(func=verify)
    return p


if __name__ == "__main__":
    parsed = parser().parse_args()
    raise SystemExit(parsed.func(parsed))

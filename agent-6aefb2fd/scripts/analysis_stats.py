#!/usr/bin/env python3
"""Statistics implemented with the Python standard library only.

Distribution functions use classical continued-fraction/series algorithms. They
avoid scipy/pandas while returning finite, inspectable values and explicit
not_estimable states. No diagnostic ever changes the planned primary method.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

from common import PipelineError, csv_text, json_safe, write_json, atomic_write_text


# ---- Probability functions -------------------------------------------------
def regularized_beta(x: float, a: float, b: float) -> float:
    """Regularized incomplete beta I_x(a,b), via a continued fraction."""
    if not (a > 0 and b > 0):
        raise ValueError("Beta parameters must be positive")
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0

    def fraction(aa: float, bb: float, xx: float) -> float:
        qab, qap, qam = aa + bb, aa + 1.0, aa - 1.0
        c = 1.0
        d = 1.0 - qab * xx / qap
        if abs(d) < 1e-300:
            d = 1e-300
        d = 1.0 / d
        h = d
        for m in range(1, 301):
            m2 = 2 * m
            term = m * (bb - m) * xx / ((qam + m2) * (aa + m2))
            d = 1.0 + term * d
            if abs(d) < 1e-300:
                d = 1e-300
            c = 1.0 + term / c
            if abs(c) < 1e-300:
                c = 1e-300
            d = 1.0 / d
            h *= d * c
            term = -(aa + m) * (qab + m) * xx / ((aa + m2) * (qap + m2))
            d = 1.0 + term * d
            if abs(d) < 1e-300:
                d = 1e-300
            c = 1.0 + term / c
            if abs(c) < 1e-300:
                c = 1e-300
            d = 1.0 / d
            delta = d * c
            h *= delta
            if abs(delta - 1.0) < 3e-14:
                return h
        raise ValueError("Incomplete-beta continued fraction did not converge")

    front = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log1p(-x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return front * fraction(a, b, x) / a
    return 1.0 - front * fraction(b, a, 1.0 - x) / b


def t_cdf(value: float, df: float) -> float:
    if df <= 0:
        return math.nan
    if value == 0:
        return 0.5
    tail_half = 0.5 * regularized_beta(df / (df + value * value), df / 2.0, 0.5)
    return 1.0 - tail_half if value > 0 else tail_half


def t_sf(value: float, df: float) -> float:
    return 1.0 - t_cdf(value, df)


def t_ppf(probability: float, df: float) -> float:
    if not 0 < probability < 1 or df <= 0:
        raise ValueError("t quantile requires 0<p<1 and positive df")
    if probability == 0.5:
        return 0.0
    low, high = -1.0, 1.0
    while t_cdf(low, df) > probability and low > -1e8:
        low *= 2
    while t_cdf(high, df) < probability and high < 1e8:
        high *= 2
    for _ in range(120):
        middle = (low + high) / 2
        if t_cdf(middle, df) < probability:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def f_sf(value: float, df1: float, df2: float) -> float:
    if value < 0 or df1 <= 0 or df2 <= 0:
        return math.nan
    if value == 0:
        return 1.0
    return regularized_beta(df2 / (df2 + df1 * value), df2 / 2.0, df1 / 2.0)


def normal_cdf(value: float) -> float:
    return 0.5 * math.erfc(-value / math.sqrt(2.0))


def normal_sf(value: float) -> float:
    return 0.5 * math.erfc(value / math.sqrt(2.0))


def normal_ppf(probability: float) -> float:
    """Acklam's rational approximation; used for QQ reference quantiles."""
    if not 0 < probability < 1:
        raise ValueError("Normal quantile requires 0<p<1")
    a = [-3.969683028665376e1, 2.209460984245205e2, -2.759285104469687e2,
         1.383577518672690e2, -3.066479806614716e1, 2.506628277459239e0]
    b = [-5.447609879822406e1, 1.615858368580409e2, -1.556989798598866e2,
         6.680131188771972e1, -1.328068155288572e1]
    c = [-7.784894002430293e-3, -3.223964580411365e-1, -2.400758277161838e0,
         -2.549732539343734e0, 4.374664141464968e0, 2.938163982698783e0]
    d = [7.784695709041462e-3, 3.224671290700398e-1, 2.445134137142996e0,
         3.754408661907416e0]
    p_low, p_high = 0.02425, 1 - 0.02425
    if probability < p_low:
        q = math.sqrt(-2 * math.log(probability))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if probability > p_high:
        q = math.sqrt(-2 * math.log(1 - probability))
        return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    q = probability - 0.5
    r = q * q
    return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)


def chi_square_sf(value: float, df: float) -> float:
    """Upper chi-square tail using regularized upper incomplete gamma Q."""
    if value < 0 or df <= 0:
        return math.nan
    if value == 0:
        return 1.0
    a, x = df / 2.0, value / 2.0
    if x < a + 1.0:
        # P(a,x) by series; Q = 1-P.
        term = total = 1.0 / a
        n = 0
        for n in range(1, 1001):
            term *= x / (a + n)
            total += term
            if abs(term) < abs(total) * 3e-14:
                break
        else:
            raise ValueError("Gamma series did not converge")
        p = total * math.exp(-x + a * math.log(x) - math.lgamma(a))
        return max(0.0, min(1.0, 1.0 - p))
    # Q(a,x) by Lentz continued fraction.
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / max(abs(b), tiny)
    if b < 0:
        d = 1.0 / tiny
    h = d
    for i in range(1, 1001):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-14:
            break
    else:
        raise ValueError("Gamma continued fraction did not converge")
    q = math.exp(-x + a * math.log(x) - math.lgamma(a)) * h
    return max(0.0, min(1.0, q))


# ---- Data summaries --------------------------------------------------------
def finite_numbers(rows: Iterable[dict[str, Any]], column: str) -> list[float]:
    values: list[float] = []
    for row in rows:
        value = row.get(column)
        if isinstance(value, bool) or value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            values.append(number)
    return values


def quantile(values: list[float], probability: float) -> float | None:
    """Linear (type-7) sample quantile."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * probability
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def sample_sd(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    centre = sum(values) / len(values)
    return math.sqrt(sum((value - centre) ** 2 for value in values) / (len(values) - 1))


def skewness(values: list[float]) -> float | None:
    n = len(values)
    if n < 3:
        return None
    centre = sum(values) / n
    m2 = sum((x - centre) ** 2 for x in values) / n
    m3 = sum((x - centre) ** 3 for x in values) / n
    return m3 / m2 ** 1.5 if m2 > 0 else None


def ranks(values: list[float]) -> list[float]:
    """Average ranks, one-based, with ties receiving their mean rank."""
    ordered = sorted(enumerate(values), key=lambda item: item[1])
    result = [0.0] * len(values)
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and ordered[end][1] == ordered[index][1]:
            end += 1
        average_rank = (index + 1 + end) / 2.0
        for position in range(index, end):
            result[ordered[position][0]] = average_rank
        index = end
    return result


def pearson_values(x: list[float], y: list[float]) -> float | None:
    if len(x) != len(y) or len(x) < 2:
        return None
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sxx = sum((value - mx) ** 2 for value in x)
    syy = sum((value - my) ** 2 for value in y)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / math.sqrt(sxx * syy)


def two_sided_from_cdf(cdf_value: float) -> float:
    return min(1.0, 2.0 * min(cdf_value, 1.0 - cdf_value))


def alternative_p(statistic: float, cdf_value: float, alternative: str) -> float:
    if alternative == "two_sided":
        return two_sided_from_cdf(cdf_value)
    return cdf_value if alternative == "less" else 1.0 - cdf_value


def t_interval(estimate: float, se: float, df: float, level: float, alternative: str) -> dict[str, Any]:
    if not all(math.isfinite(v) for v in (estimate, se, df)) or df <= 0:
        return {"limits": [None, None], "method": "t_distribution", "level": level, "multiplicity_adjusted": False}
    if alternative == "two_sided":
        critical = t_ppf((1 + level) / 2, df)
        limits: list[float | None] = [estimate - critical * se, estimate + critical * se]
        infinite = []
    elif alternative == "greater":
        critical = t_ppf(level, df)
        limits = [estimate - critical * se, None]
        infinite = ["upper"]
    else:
        critical = t_ppf(level, df)
        limits = [None, estimate + critical * se]
        infinite = ["lower"]
    return {"limits": limits, "method": "t_distribution", "level": level,
            "alternative": alternative, "infinite_bounds": infinite, "multiplicity_adjusted": False}


def hedges_g(comp: list[float], ref: list[float]) -> tuple[float | None, float | None]:
    nx, ny = len(comp), len(ref)
    if nx < 2 or ny < 2:
        return None, None
    vx, vy = sample_sd(comp), sample_sd(ref)
    assert vx is not None and vy is not None
    df = nx + ny - 2
    pooled = math.sqrt(((nx - 1) * vx * vx + (ny - 1) * vy * vy) / df)
    if pooled <= 0:
        return None, None
    difference = sum(comp) / nx - sum(ref) / ny
    d = difference / pooled
    correction = 1 - 3 / (4 * (nx + ny) - 9)
    g = correction * d
    variance = correction ** 2 * ((nx + ny) / (nx * ny) + d * d / (2 * df))
    return g, variance


def group_records(rows: list[dict[str, Any]], outcome: str, group: str, levels: list[Any] | None = None) -> dict[str, list[float]]:
    result: dict[str, list[float]] = {}
    for row in rows:
        label_value = row.get(group)
        label = "(missing)" if label_value is None else str(label_value)
        if levels is not None and label not in [str(x) for x in levels]:
            continue
        value = row.get(outcome)
        if value is None or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            result.setdefault(label, []).append(number)
    if levels is not None:
        for level in levels:
            result.setdefault(str(level), [])
    return result


def anova_decomposition(groups: list[list[float]]) -> tuple[float, int, int, float, float, float, float]:
    k = len(groups)
    all_values = [value for group in groups for value in group]
    n = len(all_values)
    grand = sum(all_values) / n
    ss_between = sum(len(group) * (sum(group) / len(group) - grand) ** 2 for group in groups)
    ss_within = sum(sum((value - sum(group) / len(group)) ** 2 for value in group) for group in groups)
    df1, df2 = k - 1, n - k
    ms_between, ms_within = ss_between / df1, ss_within / df2
    f_value = ms_between / ms_within if ms_within > 0 else math.nan
    return f_value, df1, df2, ss_between, ss_within, ms_within, f_sf(f_value, df1, df2)


def levene_diagnostic(groups: dict[str, list[float]]) -> dict[str, Any]:
    usable = [values for values in groups.values() if len(values) >= 2]
    if len(usable) < 2:
        return {"test": "levene_median", "status": "not_estimable", "reason": "At least two groups with n>=2 are required."}
    transformed: list[list[float]] = []
    for values in usable:
        centre = quantile(values, 0.5)
        assert centre is not None
        transformed.append([abs(value - centre) for value in values])
    try:
        f_value, df1, df2, _, _, _, p_value = anova_decomposition(transformed)
        return {"test": "levene_median", "status": "ok", "statistic": f_value,
                "degrees_of_freedom": [df1, df2], "p_value": p_value,
                "note": "Brown-Forsythe diagnostic only; no automatic test switching."}
    except Exception as error:
        return {"test": "levene_median", "status": "not_estimable", "reason": str(error)}


def normality_diagnostic(label: str, values: list[float]) -> dict[str, Any]:
    return {"name": label, "test": "moments_and_planned_qq", "n": len(values),
            "skewness": skewness(values),
            "status": "descriptive_diagnostic",
            "note": "No Shapiro-Wilk claim: scipy is not required. Inspect skewness and any planned QQ figure; diagnostics do not switch methods."}


def base_analysis(analysis: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": analysis["id"], "type": analysis["type"], "status": "not_estimable",
        "rationale": analysis["rationale"], "null_hypothesis": analysis["null_hypothesis"],
        "alternative_hypothesis": analysis["alternative_hypothesis"], "alternative": analysis["alternative"],
        "alpha": analysis["alpha"], "confidence_level": analysis["confidence_level"],
        "family": analysis.get("family"), "sample_sizes": {}, "assumptions": [],
        "estimate": None, "confidence_interval": None, "effect_size": None,
        "test_statistic": None, "degrees_of_freedom": None, "p_value": None,
        "limitations": [], "interpretation": None,
    }


def paired_values(rows: list[dict[str, Any]], analysis: dict[str, Any]) -> tuple[list[float], list[float]]:
    outcome = analysis["outcome"]
    if analysis.get("outcome_2"):
        pairs = []
        for row in rows:
            a, b = row.get(outcome), row.get(analysis["outcome_2"])
            if a is None or b is None:
                continue
            fa, fb = float(a), float(b)
            if math.isfinite(fa) and math.isfinite(fb):
                pairs.append((fa, fb))
        return [x[0] for x in pairs], [x[1] for x in pairs]
    pair_id, condition = analysis["pair_id"], analysis["condition"]
    level_a, level_b = [str(x) for x in analysis["condition_levels"]]
    observed: dict[str, dict[str, float]] = {}
    for row in rows:
        identifier, level, value = row.get(pair_id), row.get(condition), row.get(outcome)
        if identifier is None or level is None or value is None:
            continue
        label = str(level)
        if label not in {level_a, level_b}:
            continue
        key = str(identifier)
        if label in observed.setdefault(key, {}):
            raise ValueError(f"Duplicate pair_id/condition for {key!r}/{label!r}; pairing is ambiguous")
        number = float(value)
        if math.isfinite(number):
            observed[key][label] = number
    complete = [(values[level_a], values[level_b]) for values in observed.values() if level_a in values and level_b in values]
    return [item[0] for item in complete], [item[1] for item in complete]


def run_analysis(rows: list[dict[str, Any]], analysis: dict[str, Any]) -> dict[str, Any]:
    result = base_analysis(analysis)
    kind = analysis["type"]
    level = float(analysis["confidence_level"])
    alternative = analysis["alternative"]
    ci_method = analysis["effect_ci"]["method"]

    if kind in {"independent_t", "mannwhitney"}:
        reference, comparison = analysis["group_levels"]
        groups = group_records(rows, analysis["outcome"], analysis["group"], [reference, comparison])
        ref, comp = groups[str(reference)], groups[str(comparison)]
        result["sample_sizes"] = {"reference": len(ref), "comparison": len(comp)}
        result["labels"] = {"reference": str(reference), "comparison": str(comparison), "direction": "comparison - reference"}
        result["assumptions"] = [normality_diagnostic("reference", ref), normality_diagnostic("comparison", comp),
                                 levene_diagnostic(groups), {"test": "independence", "status": "design_check"}]
        if len(ref) < 2 or len(comp) < 2:
            raise ValueError("Each group requires at least two complete finite observations")
        nx, ny = len(comp), len(ref)
        if kind == "independent_t":
            equal = bool(analysis["equal_variances"])
            mx, my = sum(comp) / nx, sum(ref) / ny
            vx, vy = sample_sd(comp), sample_sd(ref)
            assert vx is not None and vy is not None
            difference = mx - my
            if equal:
                df = nx + ny - 2
                pooled_var = ((nx - 1) * vx * vx + (ny - 1) * vy * vy) / df
                se = math.sqrt(pooled_var * (1 / nx + 1 / ny))
                test_name = "student_independent_t"
            else:
                a, b = vx * vx / nx, vy * vy / ny
                se = math.sqrt(a + b)
                denominator = a * a / (nx - 1) + b * b / (ny - 1)
                df = (a + b) ** 2 / denominator if denominator > 0 else math.nan
                test_name = "welch_independent_t"
            if se == 0 or not math.isfinite(df):
                raise ValueError("Independent t statistic is not estimable with zero standard error or undefined df")
            statistic = difference / se
            cdf_value = t_cdf(statistic, df)
            result.update({"test_name": test_name, "test_statistic": statistic, "degrees_of_freedom": df,
                           "p_value": alternative_p(statistic, cdf_value, alternative),
                           "estimate": {"mean_difference": difference, "mean_reference": my, "mean_comparison": mx,
                                        "unit": analysis.get("unit", "unknown")},
                           "confidence_interval": t_interval(difference, se, df, level, alternative)})
            g, variance = hedges_g(comp, ref)
            interval = [None, None]
            if ci_method == "analytic" and g is not None and variance is not None:
                z = normal_ppf((1 + level) / 2)
                interval = [g - z * math.sqrt(variance), g + z * math.sqrt(variance)]
            result["effect_size"] = {"name": "hedges_g", "value": g, "direction": "comparison - reference",
                                     "ci_method": "normal_approximation" if ci_method == "analytic" else "not_available",
                                     "confidence_interval": interval}
        else:
            combined = ref + comp
            ranked = ranks(combined)
            u_comp = sum(ranked[len(ref):]) - nx * (nx + 1) / 2
            expected = nx * ny / 2
            n = nx + ny
            tie_counts: dict[float, int] = {}
            for value in combined:
                tie_counts[value] = tie_counts.get(value, 0) + 1
            tie_term = sum(count ** 3 - count for count in tie_counts.values())
            variance = nx * ny / 12 * ((n + 1) - tie_term / (n * (n - 1)))
            if variance <= 0:
                raise ValueError("Mann-Whitney variance is zero")
            difference = u_comp - expected
            continuity = (0.5 * (1 if difference > 0 else -1 if difference < 0 else 0)) if alternative == "two_sided" else 0.0
            z = (difference - continuity) / math.sqrt(variance)
            result.update({"test_name": "mann_whitney_normal_tie_corrected", "test_statistic": u_comp,
                           "z_statistic": z, "p_value": alternative_p(z, normal_cdf(z), alternative),
                           "estimate": {"u_comparison": u_comp, "expected_u_under_null": expected,
                                        "median_reference": quantile(ref, 0.5), "median_comparison": quantile(comp, 0.5)},
                           "effect_size": {"name": "rank_biserial_correlation", "value": 2 * u_comp / (nx * ny) - 1,
                                           "direction": "P(comparison>reference)-P(comparison<reference)",
                                           "confidence_interval": [None, None], "ci_method": "not_available"}})
            result["limitations"].append("Normal approximation with tie correction and two-sided continuity correction; no exact/bootstrap CI is claimed.")
            if min(nx, ny) < 20:
                result["limitations"].append("At least one group has n<20; interpret the asymptotic p-value cautiously.")

    elif kind in {"one_sample_t", "paired_t"}:
        if kind == "one_sample_t":
            values = finite_numbers(rows, analysis["outcome"])
            differences = [value - float(analysis["null_value"]) for value in values]
            result["sample_sizes"] = {"n": len(differences)}
            result["labels"] = {"direction": "observed outcome - null_value"}
        else:
            first, second = paired_values(rows, analysis)
            differences = [b - a for a, b in zip(first, second)]
            result["sample_sizes"] = {"pairs": len(differences)}
            result["labels"] = {"direction": "outcome_2 - outcome (wide) or condition_levels[1] - condition_levels[0] (long)"}
        result["assumptions"] = [normality_diagnostic("mean_difference", differences), {"test": "independence_or_pairing", "status": "design_check"}]
        n = len(differences)
        if n < 2:
            raise ValueError("At least two complete observations/pairs are required")
        difference = sum(differences) / n
        sd = sample_sd(differences)
        assert sd is not None
        if sd <= 0:
            raise ValueError("t statistic is not estimable with zero difference SD")
        se = sd / math.sqrt(n)
        statistic = difference / se
        df = n - 1
        result.update({"test_name": kind, "test_statistic": statistic, "degrees_of_freedom": df,
                       "p_value": alternative_p(statistic, t_cdf(statistic, df), alternative),
                       "estimate": {"mean_difference": difference, "sd_difference": sd},
                       "confidence_interval": t_interval(difference, se, df, level, alternative)})
        correction = 1 - 3 / (4 * n - 5)
        g = correction * difference / sd
        variance = correction ** 2 * (1 / n + (difference / sd) ** 2 / (2 * df))
        interval = [None, None]
        if ci_method == "analytic":
            z = normal_ppf((1 + level) / 2)
            interval = [g - z * math.sqrt(variance), g + z * math.sqrt(variance)]
        result["effect_size"] = {"name": "hedges_g_difference", "value": g, "direction": "mean difference / SD",
                                 "ci_method": "normal_approximation" if ci_method == "analytic" else "not_available",
                                 "confidence_interval": interval}

    elif kind in {"one_way_anova", "kruskal"}:
        groups_map = group_records(rows, analysis["outcome"], analysis["group"])
        groups_map = {label: values for label, values in groups_map.items() if values}
        result["sample_sizes"] = groups_map and {label: len(values) for label, values in groups_map.items()} or {}
        result["assumptions"] = [normality_diagnostic(label, values) for label, values in groups_map.items()]
        result["assumptions"] += [levene_diagnostic(groups_map), {"test": "independence", "status": "design_check"}]
        if len(groups_map) < 2 or any(len(values) < 2 for values in groups_map.values()):
            raise ValueError("Omnibus analysis requires at least two groups and n>=2 per group")
        labels = sorted(groups_map)
        groups = [groups_map[label] for label in labels]
        k, n = len(groups), sum(len(group) for group in groups)
        if kind == "one_way_anova":
            if analysis["method"] == "classic":
                statistic, df1, df2, ssb, ssw, msw, p_value = anova_decomposition(groups)
                if not math.isfinite(statistic) or not math.isfinite(p_value):
                    raise ValueError("Classic ANOVA is not estimable with zero within-group variance or undefined tail")
                test_name = "classic_one_way_anova"
            else:
                ns = [len(group) for group in groups]
                means = [sum(group) / len(group) for group in groups]
                variances = [sample_sd(group) ** 2 for group in groups]  # type: ignore[operator]
                if any(variance <= 0 for variance in variances):
                    raise ValueError("Welch ANOVA is not estimable with a zero-variance group")
                weights = [size / variance for size, variance in zip(ns, variances)]
                weight_sum = sum(weights)
                weighted_mean = sum(weight * mean_value for weight, mean_value in zip(weights, means)) / weight_sum
                correction_sum = sum((1 - weight / weight_sum) ** 2 / (size - 1) for weight, size in zip(weights, ns))
                numerator = sum(weight * (mean_value - weighted_mean) ** 2 for weight, mean_value in zip(weights, means)) / (k - 1)
                denominator = 1 + 2 * (k - 2) / (k * k - 1) * correction_sum
                statistic = numerator / denominator
                df1, df2 = k - 1, (k * k - 1) / (3 * correction_sum)
                p_value = f_sf(statistic, df1, df2)
                test_name = "welch_one_way_anova"
                all_values = [value for group in groups for value in group]
                grand = sum(all_values) / n
                ssb = sum(len(group) * (sum(group) / len(group) - grand) ** 2 for group in groups)
                ssw = sum(sum((value - sum(group) / len(group)) ** 2 for value in group) for group in groups)
                msw = ssw / (n - k)
            ss_total = ssb + ssw
            eta = ssb / ss_total if ss_total > 0 else None
            omega = (ssb - (k - 1) * msw) / (ss_total + msw) if ss_total + msw > 0 else None
            result.update({"test_name": test_name, "test_statistic": statistic, "degrees_of_freedom": [df1, df2],
                           "p_value": p_value, "estimate": {"group_means": {label: sum(groups_map[label]) / len(groups_map[label]) for label in labels}},
                           "effect_size": {"name": "eta_squared", "value": eta, "omega_squared": omega,
                                           "confidence_interval": [None, None], "ci_method": "not_available"}})
        else:
            combined = [value for group in groups for value in group]
            ranked = ranks(combined)
            rank_sums: list[float] = []
            offset = 0
            for group in groups:
                rank_sums.append(sum(ranked[offset:offset + len(group)]))
                offset += len(group)
            h_raw = 12 / (n * (n + 1)) * sum(rank_sum ** 2 / len(group) for rank_sum, group in zip(rank_sums, groups)) - 3 * (n + 1)
            tie_counts: dict[float, int] = {}
            for value in combined:
                tie_counts[value] = tie_counts.get(value, 0) + 1
            correction = 1 - sum(count ** 3 - count for count in tie_counts.values()) / (n ** 3 - n)
            h = h_raw / correction if correction > 0 else math.nan
            epsilon = (h - k + 1) / (n - k) if n > k else None
            result.update({"test_name": "kruskal_wallis_chi_square_approximation", "test_statistic": h,
                           "degrees_of_freedom": k - 1, "p_value": chi_square_sf(h, k - 1),
                           "estimate": {"group_medians": {label: quantile(groups_map[label], 0.5) for label in labels},
                                        "tie_correction": correction},
                           "effect_size": {"name": "epsilon_squared", "value": epsilon,
                                           "confidence_interval": [None, None], "ci_method": "not_available",
                                           "note": "Not truncated at zero"}})
            result["limitations"].append("Chi-square asymptotic p-value with tie correction; small groups require caution.")

    elif kind == "chi_square":
        row_name, column_name = analysis["row"], analysis["column"]
        pairs = [(str(row[row_name]), str(row[column_name])) for row in rows
                 if row.get(row_name) is not None and row.get(column_name) is not None]
        row_levels = sorted({pair[0] for pair in pairs})
        column_levels = sorted({pair[1] for pair in pairs})
        if len(row_levels) < 2 or len(column_levels) < 2:
            raise ValueError("Contingency table requires at least two non-empty rows and columns")
        table = [[sum(1 for pair in pairs if pair == (r, c)) for c in column_levels] for r in row_levels]
        row_totals = [sum(line) for line in table]
        column_totals = [sum(table[i][j] for i in range(len(table))) for j in range(len(column_levels))]
        n = sum(row_totals)
        expected = [[row_totals[i] * column_totals[j] / n for j in range(len(column_levels))] for i in range(len(row_levels))]
        statistic = sum((table[i][j] - expected[i][j]) ** 2 / expected[i][j]
                        for i in range(len(table)) for j in range(len(column_levels)) if expected[i][j] > 0)
        df = (len(row_levels) - 1) * (len(column_levels) - 1)
        cramer = math.sqrt(statistic / (n * min(len(row_levels) - 1, len(column_levels) - 1)))
        minimum_expected = min(value for line in expected for value in line)
        result.update({"test_name": "pearson_chi_square_independence", "test_statistic": statistic,
                       "degrees_of_freedom": df, "p_value": chi_square_sf(statistic, df), "sample_sizes": {"n": n},
                       "contingency_table": {"index": row_levels, "columns": column_levels, "values": table},
                       "effect_size": {"name": "cramers_v", "value": cramer, "confidence_interval": [None, None],
                                       "ci_method": "not_available"},
                       "assumptions": [{"test": "expected_cell_counts", "status": "ok" if minimum_expected >= 5 else "warning",
                                        "minimum_expected": minimum_expected,
                                        "cells_expected_below_5": sum(value < 5 for line in expected for value in line)},
                                       {"test": "independence", "status": "design_check"}]})

    elif kind in {"pearson", "spearman"}:
        pairs: list[tuple[float, float]] = []
        for row in rows:
            x, y = row.get(analysis["x"]), row.get(analysis["y"])
            if x is None or y is None:
                continue
            fx, fy = float(x), float(y)
            if math.isfinite(fx) and math.isfinite(fy):
                pairs.append((fx, fy))
        x, y = [pair[0] for pair in pairs], [pair[1] for pair in pairs]
        if len(pairs) < 3:
            raise ValueError("Correlation requires at least three complete pairs")
        coefficient = pearson_values(x, y) if kind == "pearson" else pearson_values(ranks(x), ranks(y))
        if coefficient is None:
            raise ValueError("Correlation is undefined with zero variance")
        coefficient = max(-1.0, min(1.0, coefficient))
        result.update({"test_name": kind + "_correlation", "sample_sizes": {"complete_pairs": len(pairs)},
                       "test_statistic": coefficient,
                       "assumptions": [{"test": "linearity" if kind == "pearson" else "monotonicity", "status": "inspect_scatter"},
                                       {"test": "independence", "status": "design_check"}]})
        if kind == "pearson" and abs(coefficient) < 1:
            statistic = coefficient * math.sqrt((len(pairs) - 2) / (1 - coefficient * coefficient))
            result["degrees_of_freedom"] = len(pairs) - 2
            result["p_value"] = alternative_p(statistic, t_cdf(statistic, len(pairs) - 2), alternative)
            if ci_method == "analytic" and len(pairs) >= 4:
                z = math.atanh(coefficient)
                se = 1 / math.sqrt(len(pairs) - 3)
                critical = normal_ppf((1 + level) / 2)
                result["confidence_interval"] = {"target": "pearson_r", "method": "fisher_z_back_transform",
                                                  "level": level, "limits": [math.tanh(z - critical * se), math.tanh(z + critical * se)],
                                                  "multiplicity_adjusted": False}
        elif kind == "spearman":
            result["p_value"] = None
            result["limitations"].append("No inferential Spearman p-value is emitted by this dependency-free implementation; coefficient and complete-pair n are descriptive.")
        else:
            result["p_value"] = 0.0 if alternative == "two_sided" else (0.0 if (alternative == "greater") == (coefficient > 0) else 1.0)
            result["limitations"].append("Perfect correlation gives a limiting p-value; inspect deterministic structure and zero residual variance.")
        result["effect_size"] = {"name": kind + "_r", "value": coefficient,
                                 "confidence_interval": result["confidence_interval"].get("limits") if result["confidence_interval"] else [None, None],
                                 "ci_method": "fisher_z" if result["confidence_interval"] else "not_available"}

    else:
        raise ValueError(f"Unsupported analysis type: {kind}")

    result["status"] = "ok"
    result["interpretation"] = (
        "Interpret estimate, uncertainty and raw/multiplicity-adjusted p together. "
        "A small p-value does not establish practical or causal importance; a large p-value does not establish equivalence."
    )
    return json_safe(result)


def adjust_pvalues(results: list[dict[str, Any]], plan: dict[str, Any]) -> None:
    families = plan["multiplicity"].get("families", {})
    for result in results:
        result["p_adjusted"] = None
        result["multiplicity"] = {"family": result.get("family"), "method": "none", "family_size": 1}
    for family, method in families.items():
        members = [result for result in results if result.get("family") == family]
        valid = [result for result in members if result.get("p_value") is not None and math.isfinite(float(result["p_value"]))]
        m = len(valid)
        for result in members:
            result["multiplicity"] = {"family": family, "method": method, "family_size": m}
        if method == "none":
            for result in valid:
                result["p_adjusted"] = result["p_value"]
        elif method == "bonferroni":
            for result in valid:
                result["p_adjusted"] = min(1.0, m * float(result["p_value"]))
        elif method == "holm":
            running = 0.0
            for rank, result in enumerate(sorted(valid, key=lambda item: float(item["p_value"]))):
                running = max(running, min(1.0, (m - rank) * float(result["p_value"])))
                result["p_adjusted"] = running
        elif method == "benjamini_hochberg":
            running = 1.0
            for reverse_rank, result in enumerate(sorted(valid, key=lambda item: float(item["p_value"]), reverse=True)):
                original_rank = m - reverse_rank
                running = min(running, float(result["p_value"]) * m / original_rank)
                result["p_adjusted"] = min(1.0, running)
    for result in results:
        result["decision_p_value"] = result["p_adjusted"] if result["p_adjusted"] is not None else result["p_value"]


def descriptive_block(rows: list[dict[str, Any]], block: dict[str, Any], dictionary: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    nested: list[dict[str, Any]] = []
    flat: list[dict[str, Any]] = []
    group_by = block.get("group_by")
    groups: dict[str, list[dict[str, Any]]] = {"__all__": rows}
    if group_by:
        groups = {}
        for row in rows:
            value = row.get(group_by)
            label = "(missing)" if value is None else str(value)
            groups.setdefault(label, []).append(row)
    for group_label, members in groups.items():
        for variable in block["variables"]:
            field = dictionary[variable]
            base = {"variable": variable, "type": field["type"], "unit": field["unit"],
                    "group_by": group_by, "group": None if group_label == "__all__" else group_label,
                    "eligible_rows": len(members)}
            if field["type"] in {"numeric", "integer"}:
                values = finite_numbers(members, variable)
                n = len(values)
                mean_value = sum(values) / n if n else None
                sd = sample_sd(values)
                se = sd / math.sqrt(n) if sd is not None and n else None
                ci = t_interval(mean_value, se, n - 1, float(block.get("confidence_level", 0.95)), "two_sided") if mean_value is not None and se is not None and n >= 2 else None
                summary = {**base, "valid_n": n, "missing_n": len(members) - n, "mean": mean_value,
                           "sample_sd": sd, "standard_error": se, "mean_ci": ci,
                           "median": quantile(values, 0.5), "q1": quantile(values, 0.25), "q3": quantile(values, 0.75),
                           "minimum": min(values) if values else None, "maximum": max(values) if values else None,
                           "iqr": (quantile(values, 0.75) - quantile(values, 0.25)) if values else None,
                           "skewness": skewness(values)}
                nested.append(summary)
                flat.append({**base, "valid_n": n, "missing_n": len(members) - n, "mean": mean_value,
                             "sample_sd": sd, "standard_error": se, "median": summary["median"], "q1": summary["q1"],
                             "q3": summary["q3"], "minimum": summary["minimum"], "maximum": summary["maximum"],
                             "iqr": summary["iqr"], "skewness": summary["skewness"],
                             "mean_ci": ci.get("limits") if ci else None, "levels": None})
            else:
                counts: dict[str, int] = {}
                missing = 0
                for row in members:
                    value = row.get(variable)
                    if value is None:
                        missing += 1
                    else:
                        label = str(value).lower() if isinstance(value, bool) else str(value)
                        counts[label] = counts.get(label, 0) + 1
                levels = [{"level": label, "n": count, "proportion": count / (len(members) - missing) if len(members) > missing else None}
                          for label, count in sorted(counts.items())]
                summary = {**base, "valid_n": len(members) - missing, "missing_n": missing, "levels": levels}
                nested.append(summary)
                flat.append({**base, "valid_n": len(members) - missing, "missing_n": missing, "mean": None,
                             "sample_sd": None, "standard_error": None, "median": None, "q1": None, "q3": None,
                             "minimum": None, "maximum": None, "iqr": None, "skewness": None, "mean_ci": None,
                             "levels": levels})
    return nested, flat


def compute_statistics(rows: list[dict[str, Any]], plan: dict[str, Any], output_dir: Any) -> dict[str, Any]:
    """Compute all planned summaries/analyses and write their tied artifacts."""
    dictionary = {field["name"]: field for field in plan["data_dictionary"]}
    nested_descriptives: list[dict[str, Any]] = []
    flat_descriptives: list[dict[str, Any]] = []
    for block in plan["descriptives"]:
        nested, flat = descriptive_block(rows, block, dictionary)
        nested_descriptives.extend(nested)
        flat_descriptives.extend(flat)
    results: list[dict[str, Any]] = []
    for analysis in plan["analyses"]:
        try:
            result = run_analysis(rows, analysis)
        except Exception as error:
            result = base_analysis(analysis)
            result.update({"status": "not_estimable", "error": {"type": type(error).__name__, "message": str(error)},
                           "limitations": ["The planned analysis could not be estimated; no replacement method or synthetic value was used."]})
            results.append(result)
        else:
            results.append(result)
    adjust_pvalues(results, plan)
    for analysis in plan["analyses"]:
        for result in results:
            if result["id"] == analysis["id"]:
                result["unit"] = dictionary.get(analysis.get("outcome"), {}).get("unit", "1")
                if isinstance(result.get("estimate"), dict) and "mean_difference" in result["estimate"]:
                    result["estimate"]["unit"] = result["unit"]
    document = {
        "schema_version": "1.0", "case_id": plan["case_id"],
        "population": {"included_rows": len(rows), "basis": "cleaned rows with __included == true"},
        "descriptive_statistics": nested_descriptives, "analysis_results": results,
        "method_notes": [
            "All methods and multiplicity families come from the frozen plan; diagnostics never switch methods.",
            "Distribution tails use standard-library incomplete beta/gamma algorithms; no scipy or pandas is used.",
            "Mann-Whitney and Kruskal-Wallis p-values are asymptotic and tie-corrected; no exact-test claim.",
            "Confidence intervals are unadjusted for multiplicity unless explicitly labelled otherwise.",
        ],
    }
    write_json(output_dir / "statistics.json", document)
    descriptive_columns = ["variable", "type", "unit", "group_by", "group", "eligible_rows", "valid_n", "missing_n",
                           "mean", "sample_sd", "standard_error", "median", "q1", "q3", "minimum", "maximum", "iqr",
                           "skewness", "mean_ci", "levels"]
    atomic_write_text(output_dir / "descriptive_statistics.csv", csv_text(descriptive_columns, flat_descriptives))
    inferential_columns = ["id", "type", "test_name", "status", "sample_sizes", "estimate", "test_statistic",
                           "degrees_of_freedom", "p_value", "p_adjusted", "multiplicity", "effect_size",
                           "confidence_interval", "limitations"]
    atomic_write_text(output_dir / "inferential_statistics.csv", csv_text(inferential_columns, results))
    return document

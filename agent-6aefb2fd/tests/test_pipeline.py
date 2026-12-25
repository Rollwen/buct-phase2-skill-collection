#!/usr/bin/env python3
"""Executable integration/unit tests using only invented temporary data.

Run from any directory:
  python tests/test_pipeline.py --work-dir ../validation/test-artifacts
The outputs remain available for inspection. No official data or answers are used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest

SUBMISSION = Path(__file__).resolve().parents[1]
EXAMPLES = SUBMISSION / "examples"
PIPELINE = SUBMISSION / "scripts" / "pipeline.py"
sys.path.insert(0, str(SUBMISSION / "scripts"))
import analysis_stats  # noqa: E402
import stages  # noqa: E402


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PipelineTests(unittest.TestCase):
    root: Path
    paths: dict[str, Path] = {}

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(os.environ.get("PIPELINE_TEST_ROOT", SUBMISSION.parent / "validation" / "test-artifacts")).resolve()
        if cls.root.exists():
            shutil.rmtree(cls.root)
        cls.root.mkdir(parents=True)

    def make_case(self, name: str) -> tuple[Path, Path, Path, Path, Path]:
        directory = self.root / name
        directory.mkdir(parents=True)
        for source in ("synthetic-case.json", "synthetic-plan.json", "synthetic-data.csv", "synthetic-task.md"):
            shutil.copyfile(EXAMPLES / source, directory / source)
        case, plan = directory / "synthetic-case.json", directory / "synthetic-plan.json"
        data, task = directory / "synthetic-data.csv", directory / "synthetic-task.md"
        output = directory / "run"
        self.paths[name] = output
        return case, plan, data, task, output

    def invoke(self, case: Path, plan: Path, data: Path, task: Path, output: Path,
               resume: bool = False, fail_at: str | None = None) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(PIPELINE), "run", "--case", str(case), "--plan", str(plan),
                   "--task", str(task), "--output", str(output)]
        if resume:
            command.append("--resume")
        if fail_at:
            command += ["--fail-at", fail_at]
        environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", MPLBACKEND="Agg")
        return subprocess.run(command, text=True, capture_output=True, env=environment, timeout=120, check=False)

    def test_01_end_to_end_and_resume_skip(self) -> None:
        case, plan, data, task, output = self.make_case("end-to-end")
        completed = self.invoke(case, plan, data, task, output)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["quality"]["row_accounting"]["raw_rows"], 12)
        self.assertEqual(result["quality"]["row_accounting"]["included_rows"], 11)
        self.assertEqual(result["quality"]["figures_generated"], 6)
        for field in result["output_contract"]["fields"]:
            self.assertIn(field, result)
        self.assertEqual(len(list((output / "visualize" / "figures").glob("*.png"))), 6)
        figure_doc = json.loads((output / "visualize" / "figures.json").read_text(encoding="utf-8"))
        qq = next(figure for figure in figure_doc["figures"] if figure["type"] == "qq")
        self.assertEqual(qq["diagnostic_target"], "independent_t_within_group_outcome")
        self.assertEqual(qq["diagnostic_analysis_id"], "primary_welch")
        self.assertEqual(qq["valid_n_by_group"], {"A": 5, "B": 5})
        self.assertEqual(qq["series_summaries"]["A"]["mean"], 27.2)
        self.assertEqual(qq["series_summaries"]["B"]["mean"], 17.0)
        statistics_hash = digest(output / "statistics" / "statistics.json")
        resumed = self.invoke(case, plan, data, task, output, resume=True)
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        second = json.loads((output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual([stage["action"] for stage in second["stages"]], ["skipped"] * 5)
        self.assertTrue(all(stage["skip_validation"]["valid"] for stage in second["stages"]))
        self.assertEqual(digest(output / "statistics" / "statistics.json"), statistics_hash)

    def test_02_failure_location_and_verified_resume(self) -> None:
        case, plan, data, task, output = self.make_case("failure-resume")
        failed = self.invoke(case, plan, data, task, output, fail_at="statistics")
        self.assertEqual(failed.returncode, 2, failed.stdout + failed.stderr)
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failure"]["stage"], "statistics")
        self.assertEqual(result["failure"]["return_code"], 2)
        self.assertEqual(len(result["stages"]), 3)
        self.assertTrue((output / "checkpoints" / "clean.json").is_file())
        self.assertFalse((output / "checkpoints" / "statistics.json").is_file())
        failed_attempt = result["logs"]["current_attempt"]
        resumed = self.invoke(case, plan, data, task, output, resume=True)
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        recovered = json.loads((output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(recovered["status"], "complete")
        self.assertEqual([stage["action"] for stage in recovered["stages"]],
                         ["skipped", "skipped", "executed", "executed", "executed"])
        self.assertTrue((output / "runs" / failed_attempt / "run-manifest.json").is_file())
        old = json.loads((output / "runs" / failed_attempt / "run-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(old["failure"]["stage"], "statistics")

    def test_03_output_tampering_invalidates_downstream(self) -> None:
        case, plan, data, task, output = self.make_case("hash-staleness")
        first = self.invoke(case, plan, data, task, output)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        with (output / "clean" / "cleaned.csv").open("a", encoding="utf-8") as handle:
            handle.write("tampered,row,must,not,be,accepted\n")
        resumed = self.invoke(case, plan, data, task, output, resume=True)
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual([stage["action"] for stage in result["stages"]],
                         ["skipped", "executed", "executed", "executed", "executed"])
        self.assertIn("output hash mismatch", result["stages"][1]["checkpoint_skip_reason"])
        self.assertEqual(result["quality"]["row_accounting"]["cleaned_output_rows"], 12)

    def test_04_sqlite_end_to_end_and_read_only_hash(self) -> None:
        case, plan, data, task, output = self.make_case("sqlite")
        database = data.parent / "synthetic.sqlite"
        connection = sqlite3.connect(database)
        try:
            connection.execute("CREATE TABLE measurements (record_id TEXT, group_label TEXT, outcome REAL, covariate REAL, batch TEXT)")
            with data.open("r", encoding="utf-8-sig") as handle:
                import csv
                for row in csv.DictReader(handle):
                    connection.execute("INSERT INTO measurements VALUES (?,?,?,?,?)",
                                       (row["record_id"], row["group"], float(row["outcome"]) if row["outcome"] not in {".", "NA", ""} else None,
                                        float(row["covariate"]) if row["covariate"] not in {".", "NA", ""} else None, row["batch"]))
            connection.commit()
        finally:
            connection.close()
        plan_doc = json.loads(plan.read_text(encoding="utf-8"))
        plan_doc["source"] = {"type": "sqlite", "path": "synthetic.sqlite",
                              "query": 'SELECT record_id, group_label AS "group", outcome, covariate, batch FROM measurements'}
        plan.write_text(json.dumps(plan_doc, indent=2), encoding="utf-8")
        before = digest(database)
        completed = self.invoke(case, plan, data, task, output)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(digest(database), before)
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["profile"]["source"]["type"], "sqlite")
        self.assertEqual(result["quality"]["row_accounting"]["included_rows"], 11)

    def test_05_contract_and_dangerous_query_fail_closed(self) -> None:
        case, plan, data, task, output = self.make_case("validation")
        case_doc = json.loads(case.read_text(encoding="utf-8"))
        case_doc["output_contract"]["fields"].append("unfamiliar_required_field")
        case.write_text(json.dumps(case_doc), encoding="utf-8")
        environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        invalid = subprocess.run([sys.executable, str(PIPELINE), "validate", "--case", str(case), "--plan", str(plan)],
                                 text=True, capture_output=True, env=environment, check=False)
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("unfamiliar_required_field", invalid.stderr)
        failed = self.invoke(case, plan, data, task, output)
        self.assertEqual(failed.returncode, 2)
        failure_result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(failure_result["unfamiliar_required_field"]["status"], "not_completed")
        case_doc["output_contract"]["fields"].pop()
        case.write_text(json.dumps(case_doc), encoding="utf-8")
        plan_doc = json.loads(plan.read_text(encoding="utf-8"))
        plan_doc["source"] = {"type": "sqlite", "path": "missing.sqlite", "query": "SELECT * FROM x; DROP TABLE x"}
        plan.write_text(json.dumps(plan_doc), encoding="utf-8")
        dangerous = subprocess.run([sys.executable, str(PIPELINE), "validate", "--case", str(case), "--plan", str(plan)],
                                   text=True, capture_output=True, env=environment, check=False)
        self.assertEqual(dangerous.returncode, 2)
        self.assertIn("exactly one statement", dangerous.stderr)

    def test_06_probability_reference_values_and_report_linkage(self) -> None:
        self.assertAlmostEqual(analysis_stats.regularized_beta(0.5, 1, 1), 0.5, places=12)
        self.assertAlmostEqual(analysis_stats.t_cdf(1, 1), 0.75, places=12)
        self.assertAlmostEqual(analysis_stats.chi_square_sf(3.841458820694124, 1), 0.05, places=8)
        self.assertAlmostEqual(analysis_stats.f_sf(1, 2, 3), 0.46475800154489, places=8)
        output = self.paths["end-to-end"]
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        report = (output / "report" / "report.md").read_text(encoding="utf-8")
        for index, analysis in enumerate(result["analysis_results"]):
            self.assertIn(f"statistics/statistics.json#/analysis_results/{index}", report)
            if analysis["p_value"] is not None:
                self.assertIn(format(analysis["p_value"], ".10g"), report)
        self.assertEqual(result["analysis_results"][0]["estimate"]["unit"], "synthetic_unit")
        self.assertAlmostEqual(result["descriptive_statistics"][0]["mean"], 27.2)
        self.assertAlmostEqual(result["descriptive_statistics"][2]["mean"], 17.0)
        self.assertEqual(result["hashes"]["algorithm"], "SHA-256")

    def test_07_paired_qq_uses_complete_pair_differences(self) -> None:
        case, plan, data, task, output = self.make_case("paired-qq")
        data.write_text(
            "subject_id,timepoint,score,site\n"
            "s1,pre,10,x\ns1,post,12,x\n"
            "s2,pre,20,x\ns2,post,23,x\n"
            "s3,pre,30,y\ns3,post,31,y\n"
            "s4,pre,40,y\ns4,post,NA,y\n",
            encoding="utf-8",
        )
        plan_doc = json.loads(plan.read_text(encoding="utf-8"))
        plan_doc["data_dictionary"] = [
            {"name": "subject_id", "type": "text", "role": "pair identifier", "unit": "1", "description": "Synthetic repeated subject key."},
            {"name": "timepoint", "type": "categorical", "role": "paired condition", "unit": "1", "description": "Synthetic pre/post labels."},
            {"name": "score", "type": "numeric", "role": "paired outcome", "unit": "score_point", "description": "Invented score with one missing post value."},
            {"name": "site", "type": "categorical", "role": "descriptive stratum", "unit": "1", "description": "Invented site label."},
        ]
        plan_doc["design"].update({"structure": "paired", "research_question": "What is the synthetic post-minus-pre change?"})
        plan_doc["cleaning"]["duplicates"] = {"policy": "report_only", "reason": "Repeated subject keys are required by the paired design."}
        plan_doc["cleaning"]["outliers"]["variables"] = []
        plan_doc["descriptives"] = [{"variables": ["score"], "group_by": "timepoint", "confidence_level": 0.95}]
        plan_doc["analyses"] = [{
            "id": "primary_paired", "type": "paired_t", "outcome": "score", "pair_id": "subject_id",
            "condition": "timepoint", "condition_levels": ["pre", "post"],
            "rationale": "Frozen paired interface test.", "null_hypothesis": "Mean post-minus-pre difference is zero.",
            "alternative_hypothesis": "Mean difference is not zero.", "alternative": "two_sided",
            "alpha": 0.05, "confidence_level": 0.95, "family": "paired", "effect_ci": {"method": "analytic"},
        }]
        plan_doc["figures"] = [{"id": "score_qq", "type": "qq", "variable": "score", "title": "Paired QQ"}]
        plan_doc["multiplicity"] = {"families": {"paired": "none"}, "rationale": "One synthetic paired test."}
        self.assertEqual(stages._qq_analysis(plan_doc, "score")["id"], "primary_paired")
        plan.write_text(json.dumps(plan_doc, indent=2), encoding="utf-8")
        completed = self.invoke(case, plan, data, task, output)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        figure_doc = json.loads((output / "visualize" / "figures.json").read_text(encoding="utf-8"))
        qq = figure_doc["figures"][0]
        self.assertEqual(qq["diagnostic_target"], "paired_t_complete_pair_differences")
        self.assertEqual(qq["valid_n"], 3)
        summary = qq["series_summaries"]["post - pre score"]
        self.assertEqual(summary["mean"], 2.0)
        self.assertEqual(summary["sample_sd"], 1.0)
        self.assertEqual((summary["minimum"], summary["maximum"]), (1.0, 3.0))
        report = (output / "report" / "report.md").read_text(encoding="utf-8")
        self.assertIn("3 complete-pair post - pre score differences", report)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-dir", default=str(SUBMISSION.parent / "validation" / "test-artifacts"))
    args, remaining = parser.parse_known_args()
    os.environ["PIPELINE_TEST_ROOT"] = str(Path(args.work_dir).resolve())
    started = time.time()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(PipelineTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    summary = {"status": "passed" if result.wasSuccessful() and result.testsRun > 0 else "failed", "tests_run": result.testsRun,
               "failures": len(result.failures), "errors": len(result.errors), "skipped": len(result.skipped),
               "elapsed_seconds": round(time.time() - started, 3), "artifacts": str(Path(args.work_dir).resolve()),
               "notice": "Synthetic tests only; no official case, score, baseline or expected answer."}
    destination = Path(args.work_dir).resolve().parent / "test-results.json"
    destination.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if result.wasSuccessful() and result.testsRun > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

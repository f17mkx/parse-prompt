"""Run a system over a dataset and score it.

    python3 -m evals.run --system regex                      # public gold set
    python3 -m evals.run --system regex --dataset evals/private/cases.jsonl
    python3 -m evals.run --system regex --lib-path ~/other/lib --label regex-other --no-write
    python3 -m evals.run --system regex --check-baseline     # CI gate

Offline, stdlib only, deterministic: the same command prints the same numbers
on every machine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Optional

from .match import DEFAULT_THRESHOLD
from .schema import DIM_NAMES, DIMS, load_cases
from .score import dataset_stats, evaluate
from .systems import regex, trivial

ROOT = Path(__file__).resolve().parent
PUBLIC_DATASET = ROOT / "gold" / "cases.jsonl"
RESULTS_DIR = ROOT / "results"
BASELINE = ROOT / "baseline.json"

# A drop larger than this fails the gate. The offline track is deterministic,
# so the tolerance only absorbs float rounding in the stored baseline.
GATE_TOLERANCE = 0.001

SYSTEMS = ("regex", "oracle", "null", "whole-prompt", "recorded")


def dataset_name(path: Path) -> str:
    # The two shipped datasets get stable names; anything else uses its file stem.
    return {"gold": "public", "private": "private"}.get(path.resolve().parent.name, path.stem)


def is_private(path: Path) -> bool:
    return "private" in path.resolve().parts


def load_recorded(runs: Path, rep: int) -> dict:
    """Predictions of a stored run (see evals.llm): case id -> items, one repetition."""
    path = runs / "results.jsonl" if runs.is_dir() else runs
    predictions = {}
    for line in path.open(encoding="utf-8"):
        if line.strip():
            row = json.loads(line)
            if row["rep"] == rep:
                predictions[row["id"]] = row["items"]
    return predictions


def predict_all(system: str, cases, lib_path: Optional[str]) -> dict:
    if system == "regex":
        return {c.id: regex.predict(c.prompt, lib_path) for c in cases}
    fn = {"oracle": trivial.oracle, "null": trivial.null,
          "whole-prompt": trivial.whole_prompt}[system]
    return {c.id: fn(c) for c in cases}


def gate_metrics(result: dict) -> dict:
    """The numbers the CI gate watches: both headlines and every per-dim F1."""
    metrics = {"extraction_micro_f1": result["extraction"]["micro"]["f1"],
               "detection_macro_f1": result["detection"]["macro_f1"]}
    for dim in DIMS:
        metrics["extraction_f1_%s" % dim] = result["extraction"]["per_dim"][dim]["f1"]
        metrics["detection_f1_%s" % dim] = result["detection"]["per_dim"][dim]["f1"]
    return metrics


def check_baseline(key: str, result: dict, baseline_path: Path) -> list:
    """Return a list of regressions; empty means the gate passes."""
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")).get(key)
    if baseline is None:
        return ["no baseline entry for %s in %s" % (key, baseline_path)]
    current = gate_metrics(result)
    return ["%s: %.4f -> %.4f" % (name, value, current.get(name, 0.0))
            for name, value in sorted(baseline.items())
            if current.get(name, 0.0) < value - GATE_TOLERANCE]


def print_table(label: str, name: str, result: dict) -> None:
    ext, det = result["extraction"], result["detection"]
    print("\n%s on %s (%d cases, match threshold %.1f)" % (label, name, result["n_cases"], result["threshold"]))
    print("%-26s %28s   %28s" % ("", "extraction (items)", "detection (prompt level)"))
    print("%-26s %8s %8s %8s   %8s %8s %8s" % ("dimension", "P", "R", "F1", "P", "R", "F1"))
    for dim in DIMS:
        e, d = ext["per_dim"][dim], det["per_dim"][dim]
        print("%-26s %8.3f %8.3f %8.3f   %8.3f %8.3f %8.3f" % (
            "%s %s" % (dim, DIM_NAMES[dim]), e["precision"], e["recall"], e["f1"],
            d["precision"], d["recall"], d["f1"]))
    m = ext["micro"]
    print("%-26s %8.3f %8.3f %8.3f   %26s" % ("micro (all items)", m["precision"], m["recall"], m["f1"], ""))
    print("extraction micro-F1 %.3f  95%% CI [%.3f, %.3f]" % (m["f1"], ext["micro_f1_ci95"][0], ext["micro_f1_ci95"][1]))
    print("detection  macro-F1 %.3f  95%% CI [%.3f, %.3f]" % (det["macro_f1"], det["macro_f1_ci95"][0], det["macro_f1_ci95"][1]))


def run(system: str, dataset: Path, lib_path: Optional[str] = None,
        label: Optional[str] = None, threshold: float = DEFAULT_THRESHOLD,
        runs: Optional[Path] = None, rep: int = 0) -> dict:
    cases = load_cases(dataset)
    coverage = None
    if system == "recorded":
        predictions = load_recorded(runs, rep)
        # A case without a stored answer is a failed or missing call, not an
        # empty answer. It is left out of the score and counted, so a partial
        # run cannot pass as a full one.
        scored = [c for c in cases if c.id in predictions]
        coverage = {"scored": len(scored), "missing": len(cases) - len(scored), "rep": rep}
        cases = scored
        if not cases:
            raise SystemExit("no stored answers for this dataset in %s" % runs)
    else:
        predictions = predict_all(system, cases, lib_path)
    # Private data never contributes per-case rows to a result file: scores for
    # the private set are published, the cases behind them are not.
    result = evaluate(cases, predictions, threshold, per_case=not is_private(dataset))
    result = {
        "system": label or system,
        "dataset": {"name": dataset_name(dataset),
                    "sha256": hashlib.sha256(dataset.read_bytes()).hexdigest()[:12],
                    "stats": dataset_stats(cases)},
        **result,
    }
    if coverage:
        result["coverage"] = coverage
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Score a parse-prompt system against a gold set.")
    ap.add_argument("--system", choices=SYSTEMS, required=True)
    ap.add_argument("--dataset", default=str(PUBLIC_DATASET))
    ap.add_argument("--lib-path", help="score another checkout of lib/ (regex system only)")
    ap.add_argument("--label", help="name for this run in result files (default: the system name)")
    ap.add_argument("--runs", help="stored run to score (directory or results.jsonl; recorded system only)")
    ap.add_argument("--rep", type=int, default=0, help="which repetition of a stored run to score")
    ap.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    ap.add_argument("--no-write", action="store_true", help="print only, do not write a result file")
    ap.add_argument("--out", help="result file (default: evals/results/<label>__<dataset>.json)")
    ap.add_argument("--check-baseline", action="store_true",
                    help="exit 1 when a score is below evals/baseline.json")
    ap.add_argument("--write-baseline", action="store_true",
                    help="store this run's scores as the new baseline")
    args = ap.parse_args(argv)

    dataset = Path(args.dataset)
    runs = Path(args.runs) if args.runs else None
    if args.system == "recorded":
        if runs is None:
            ap.error("--system recorded needs --runs")
        if not args.label:
            # "model__arm__dataset" -> "model__arm": the dataset is named separately.
            name = (runs if runs.is_dir() else runs.parent).name
            args.label = name.rsplit("__", 1)[0] if name.count("__") >= 2 else name
    result = run(args.system, dataset, args.lib_path, args.label, args.threshold, runs, args.rep)
    if result.get("coverage", {}).get("missing"):
        print("NOTE: %d of the dataset's cases have no stored answer and are not scored"
              % result["coverage"]["missing"])
    label, name = result["system"], result["dataset"]["name"]
    key = "%s@%s" % (label, name)
    print_table(label, name, result)

    if not args.no_write:
        out = Path(args.out) if args.out else RESULTS_DIR / ("%s__%s.json" % (label, name))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        print("\nwrote %s" % out)

    if args.write_baseline:
        data = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
        data[key] = gate_metrics(result)
        BASELINE.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print("baseline updated: %s" % key)

    if args.check_baseline:
        regressions = check_baseline(key, result, BASELINE)
        if regressions:
            print("\nGATE FAILED for %s:\n  %s" % (key, "\n  ".join(regressions)))
            return 1
        print("\ngate passed for %s" % key)
    return 0


if __name__ == "__main__":
    sys.exit(main())

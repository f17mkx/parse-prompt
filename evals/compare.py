"""Compare stored LLM runs with each other and with the regex on the same cases.

    python3 -m evals.compare --preset public        # the published public tables, from committed raw outputs
    python3 -m evals.compare --name arms --dataset evals/gold/cases.jsonl \
        --runs evals/runs/claude-haiku-5-5__thin__public evals/runs/claude-haiku-5-5__full__public

Stored runs often cover different subsets of a dataset (a pilot, a quarter,
ten cases on an expensive model). Scores from different subsets must not be
put side by side, so this command first takes the cases every given run has
an answer for and scores every system on exactly those.

With --sheet (a filled-in segment sheet) each system is also scored against
the second annotator's codes. That is the check for label bias: a system
that agrees with model-drafted gold far more than with an independent human
has learned the first annotator's habits.

Writes aggregates only: evals/results/compare_<name>__<dataset>.json.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Optional

from .run import dataset_name, load_recorded
from .schema import DIMS, load_cases
from .score import evaluate
from .segments import compare_system, read_sheet
from .systems import regex, trivial

ROOT = Path(__file__).resolve().parent

# USD per million tokens: input, output, cache read, cache write (5-minute entry).
# List prices as of 2026-11-03. Used to express recorded token counts as a cost
# per 1,000 prompts; nothing here says what was actually billed.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
}


def label_of(run: Path) -> str:
    name = run.name if run.is_dir() else run.parent.name
    return name.rsplit("__", 1)[0] if name.count("__") >= 2 else name


def usage_of(run: Path, ids: set) -> dict:
    """Tokens and latency of the model under test on the compared cases."""
    path = run / "results.jsonl" if run.is_dir() else run
    rows = [json.loads(l) for l in path.open(encoding="utf-8") if l.strip()]
    rows = [r for r in rows if r["id"] in ids and r["rep"] == 0]
    if not rows:
        return {}
    model = rows[0]["model"]
    tot = {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}
    for r in rows:
        for key in tot:
            tot[key] += r.get("model_usage", {}).get(model, {}).get(key, 0)
    n = len(rows)
    lat = sorted(r["api_ms"] for r in rows if r.get("api_ms") is not None)
    out = {"model": model, "via": rows[0].get("via", "cli"), "calls": n,
           "input_tokens_per_call": round((tot["in"] + tot["cache_read"] + tot["cache_write"]) / n),
           "output_tokens_per_call": round(tot["out"] / n),
           "cached_share_of_input": round(tot["cache_read"] / max(1, tot["in"] + tot["cache_read"] + tot["cache_write"]), 3),
           "median_latency_ms": lat[len(lat) // 2] if lat else None}
    if model in PRICES:
        pin, pout, pread, pwrite = PRICES[model]
        cost = (tot["in"] * pin + tot["out"] * pout + tot["cache_read"] * pread + tot["cache_write"] * pwrite) / 1e6
        out["list_price_usd_per_1000_prompts"] = round(1000 * cost / n, 2)
        # The same tokens with every input token at the full price: what the
        # run would cost if the spec were not cached between calls.
        uncached = ((tot["in"] + tot["cache_read"] + tot["cache_write"]) * pin + tot["out"] * pout) / 1e6
        out["list_price_usd_per_1000_prompts_without_caching"] = round(1000 * uncached / n, 2)
    return out


def guard_of(cases, predictions: dict) -> dict:
    """The regex as a guard behind an LLM: it raises a flag when it sees a
    dimension in the prompt for which the LLM returned nothing. Counted per
    (case, dimension): how many of the LLM's misses a flag would catch, and
    how many flags point at something that is not there."""
    present = missed = caught = false_alarms = 0
    per_dim = {dim: {"present": 0, "missed": 0, "caught": 0, "false_alarms": 0} for dim in DIMS}
    for case in cases:
        gold = {i.dim for i in case.items}
        llm = {i["dim"] for i in predictions[case.id]}
        rx = {i["dim"] for i in regex.predict(case.prompt)}
        for dim in DIMS:
            present += dim in gold
            per_dim[dim]["present"] += dim in gold
            if dim in gold and dim not in llm:
                missed += 1
                caught += dim in rx
                per_dim[dim]["missed"] += 1
                per_dim[dim]["caught"] += dim in rx
            if dim in rx and dim not in llm and dim not in gold:
                false_alarms += 1
                per_dim[dim]["false_alarms"] += 1
    return {"dimension_present": present, "missed_by_llm": missed, "misses_caught_by_guard": caught,
            "false_alarms": false_alarms, "per_dim": per_dim,
            "detection_recall": round(1 - missed / max(1, present), 3),
            "detection_recall_with_guard": round(1 - (missed - caught) / max(1, present), 3)}


def summary(result: dict) -> dict:
    m = result["extraction"]["micro"]
    return {"extraction": {"precision": m["precision"], "recall": m["recall"], "f1": m["f1"],
                           "f1_ci95": result["extraction"]["micro_f1_ci95"]},
            "extraction_f1_per_dim": {d: result["extraction"]["per_dim"][d]["f1"] for d in DIMS},
            "detection_macro_f1": result["detection"]["macro_f1"],
            "detection_recall_per_dim": {d: result["detection"]["per_dim"][d]["recall"] for d in DIMS},
            "predicted_items": result["verbatim"]["predicted_items"],
            "non_verbatim_items": result["verbatim"]["violations"]}


def reps_of(run: Path, ids: set) -> dict:
    """Stored repetitions of a run that cover every compared case: rep -> predictions."""
    path = run / "results.jsonl" if run.is_dir() else run
    by_rep: dict = {}
    for line in path.open(encoding="utf-8"):
        if line.strip():
            row = json.loads(line)
            by_rep.setdefault(row["rep"], {})[row["id"]] = row["items"]
    return {rep: preds for rep, preds in sorted(by_rep.items()) if ids <= set(preds)}


def _spread(values) -> float:
    return round(max(values) - min(values), 4)


def _mean(values) -> float:
    return round(math.fsum(values) / len(values), 4)


def repetitions_of(cases, reps: dict) -> dict:
    """Scores of each stored repetition of one run. The spread between
    repetitions is the noise floor: a difference between two systems that is
    smaller than this is not a difference."""
    f1, recall, guarded, alarms, caught = [], [], [], [], []
    for preds in reps.values():
        res = evaluate(cases, preds, per_case=False)
        g = guard_of(cases, preds)
        f1.append(res["extraction"]["micro"]["f1"])
        recall.append(g["detection_recall"])
        guarded.append(g["detection_recall_with_guard"])
        alarms.append(g["false_alarms"])
        caught.append(g["misses_caught_by_guard"])
    return {"n_reps": len(reps),
            "extraction_f1": f1, "extraction_f1_mean": _mean(f1), "extraction_f1_spread": _spread(f1),
            "detection_recall": recall, "detection_recall_mean": _mean(recall),
            "detection_recall_spread": _spread(recall),
            "detection_recall_with_guard_mean": _mean(guarded),
            "guard_false_alarms_mean": _mean(alarms), "guard_catches_mean": _mean(caught)}


def decisions_of(reps: dict) -> list:
    """Apply the rule that was fixed before the runs: a combination of regex
    and LLM is worth adopting when it raises extraction F1 or the capture rate
    (detection recall) by more than the run-to-run spread."""
    by_arm = {label.split("__")[-1]: r for label, r in reps.items() if r["n_reps"] >= 2}
    rows = []
    for base, combo in (("thin", "thin+hints"), ("full", "full+hints")):
        if base in by_arm and combo in by_arm:
            b, c = by_arm[base], by_arm[combo]
            for metric, key in (("extraction F1", "extraction_f1"), ("detection recall", "detection_recall")):
                gain = round(c[key + "_mean"] - b[key + "_mean"], 4)
                spread = max(b[key + "_spread"], c[key + "_spread"])
                rows.append({"combination": "regex candidates as hints, %s spec" % base, "metric": metric,
                             "without": b[key + "_mean"], "with": c[key + "_mean"], "gain": gain,
                             "run_to_run_spread": spread, "exceeds_spread": gain > spread})
    for arm, r in by_arm.items():
        gain = round(r["detection_recall_with_guard_mean"] - r["detection_recall_mean"], 4)
        flags = r["guard_catches_mean"] + r["guard_false_alarms_mean"]
        rows.append({"combination": "regex as a guard behind %s" % arm, "metric": "detection recall",
                     "without": r["detection_recall_mean"], "with": r["detection_recall_with_guard_mean"],
                     "gain": gain, "run_to_run_spread": r["detection_recall_spread"],
                     "exceeds_spread": gain > r["detection_recall_spread"],
                     "flags_per_run": flags,
                     "share_of_flags_that_are_right": round(r["guard_catches_mean"] / flags, 3) if flags else None})
    return rows


def compare(name: str, dataset: Path, runs: list, sheet: Optional[Path] = None) -> dict:
    cases = load_cases(dataset)
    stored = {label_of(r): load_recorded(r, 0) for r in runs}
    common = set(c.id for c in cases)
    for preds in stored.values():
        common &= set(preds)
    cases = [c for c in cases if c.id in common]
    if not cases:
        raise SystemExit("the given runs share no case of this dataset")

    systems = {"regex": {c.id: regex.predict(c.prompt) for c in cases},
               "whole-prompt": {c.id: trivial.whole_prompt(c) for c in cases}}
    systems.update(stored)
    out = {"name": name, "dataset": dataset_name(dataset), "n_cases": len(cases),
           "n_gold_items": sum(len(c.items) for c in cases),
           "label_sources": {s: sum(1 for c in cases if c.label_source == s)
                             for s in sorted({c.label_source for c in cases})},
           "systems": {}, "usage": {}, "regex_as_guard": {}, "repetitions": {}}
    for label, preds in systems.items():
        out["systems"][label] = summary(evaluate(cases, preds, per_case=False))
    for run in runs:
        label = label_of(run)
        out["usage"][label] = usage_of(run, common)
        out["regex_as_guard"][label] = guard_of(cases, stored[label])
        out["repetitions"][label] = repetitions_of(cases, reps_of(run, common))
    decisions = decisions_of(out["repetitions"])
    if decisions:
        out["decision_rule"] = decisions

    # The same comparison on the cases whose labels a human has checked.
    verified = [c for c in cases if c.label_source in ("human-verified", "verified-twin")]
    if verified and len(verified) < len(cases):
        out["on_verified_cases"] = {"n_cases": len(verified), "systems": {
            label: summary(evaluate(verified, preds, per_case=False)) for label, preds in systems.items()}}

    if sheet:
        second = read_sheet(sheet)
        out["against_second_annotator"] = {}
        for label, preds in systems.items():
            cmp = compare_system(cases, second, preds)
            if cmp["n_cases"]:
                out["against_second_annotator"][label] = {
                    "n_cases": cmp["n_cases"], "n_segments": cmp["n_segments"],
                    "vs_gold_f1": cmp["system_vs_gold"]["f1"],
                    "vs_second_annotator_f1": cmp["system_vs_second_annotator"]["f1"],
                    "gold_vs_second_annotator_f1": cmp["gold_vs_second_annotator"]["f1"]}

    path = ROOT / "results" / ("compare_%s__%s.json" % (name, out["dataset"]))
    path.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print("%s on %s: %d common cases, %d gold items" % (name, out["dataset"], len(cases), out["n_gold_items"]))
    print("%-34s %6s %6s %6s  %s" % ("system", "P", "R", "F1", "detection macro-F1"))
    for label, s in out["systems"].items():
        e = s["extraction"]
        print("%-34s %6.3f %6.3f %6.3f  %.3f" % (label, e["precision"], e["recall"], e["f1"], s["detection_macro_f1"]))
    for label, r in out["repetitions"].items():
        if r["n_reps"] >= 2:
            print("reps      %-24s F1 %s mean %.3f spread %.3f" % (label, r["extraction_f1"], r["extraction_f1_mean"], r["extraction_f1_spread"]))
    for d in out.get("decision_rule", []):
        print("rule      %-38s %-16s gain %+.3f vs spread %.3f -> %s" % (
            d["combination"], d["metric"], d["gain"], d["run_to_run_spread"], "exceeds" if d["exceeds_spread"] else "within noise"))
    for label, s in out.get("against_second_annotator", {}).items():
        print("segments  %-24s vs gold %.3f | vs second annotator %.3f" % (label, s["vs_gold_f1"], s["vs_second_annotator_f1"]))
    print("wrote %s" % path)
    return out


REPO = ROOT.parent
_ARMS = ("thin", "thin+hints", "full", "full+hints")
_HAIKU = "claude-haiku-5-5"
# The comparisons behind the published tables. The public ones run on a clean
# clone from the committed raw outputs; the private ones need evals/private/.
PRESETS = {
    "arms-public": {"name": "arms", "dataset": "evals/gold/cases.jsonl",
                    "runs": ["evals/runs/%s__%s__public" % (_HAIKU, a) for a in _ARMS]},
    "models-public": {"name": "models", "dataset": "evals/gold/cases.jsonl",
                      "runs": ["evals/runs/%s__thin__public" % m
                               for m in (_HAIKU, "claude-sonnet-5-5", "claude-opus-5-5")]},
    "arms-private": {"name": "arms", "dataset": "evals/private/cases.jsonl",
                     "runs": ["evals/private/runs/%s__%s__private" % (_HAIKU, a) for a in _ARMS],
                     "sheet": "evals/private/segment-sheet.md"},
    "context-private": {"name": "context", "dataset": "evals/private/cases.jsonl",
                        "runs": ["evals/private/runs/%s__thin__private" % _HAIKU,
                                 "evals/private/runs/%s__thin+context__private" % _HAIKU],
                        "sheet": "evals/private/segment-sheet.md"},
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Compare stored runs on their common cases.")
    ap.add_argument("--preset", help="one of %s, or 'public' / 'private' for all of a kind" % ", ".join(sorted(PRESETS)))
    ap.add_argument("--name", help="name of this comparison, used in the output file name")
    ap.add_argument("--dataset")
    ap.add_argument("--runs", nargs="+")
    ap.add_argument("--sheet", help="filled-in segment sheet of a second annotator")
    args = ap.parse_args(argv)

    if args.preset:
        keys = [k for k in sorted(PRESETS) if k == args.preset or k.endswith("-" + args.preset)]
        if not keys:
            ap.error("unknown preset %r" % args.preset)
        for key in keys:
            p = PRESETS[key]
            compare(p["name"], REPO / p["dataset"], [REPO / r for r in p["runs"]],
                    REPO / p["sheet"] if p.get("sheet") else None)
            print()
        return 0
    if not (args.name and args.dataset and args.runs):
        ap.error("give --preset, or --name, --dataset and --runs")
    compare(args.name, Path(args.dataset), [Path(r) for r in args.runs], Path(args.sheet) if args.sheet else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())

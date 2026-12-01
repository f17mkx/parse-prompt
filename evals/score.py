"""Scoring: per-dimension precision / recall / F1 on two levels.

Detection  - per (prompt, dimension): did the system notice that the prompt
             contains this dimension at all? No matching rule involved.
Extraction - per item: did it return the right items? Uses evals.match.

Both are reported because they fail differently. A classifier that tags a whole
paragraph with five dimensions detects well and extracts badly; the gap between
the two numbers is the segmentation problem made visible.
"""

from __future__ import annotations

import math
import random
from typing import Dict, List, Sequence

from .match import DEFAULT_THRESHOLD, is_verbatim, match_spans
from .schema import DIMS, Case

SENSITIVITY_THRESHOLDS = (0.3, 0.5, 0.7)
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 0


def prf(tp: int, fp: int, fn: int):
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def _mean(values: Sequence[float]) -> float:
    """Mean with exact summation.

    The builtin sum() adds floats naively up to Python 3.11 and with
    compensation from 3.12 on. The two can differ in the last bit, and a mean
    that sits on a rounding boundary then prints as 0.2799 on one interpreter
    and 0.2798 on another. math.fsum returns the correctly rounded sum on
    every version, so published numbers do not depend on who ran the command.
    """
    return math.fsum(values) / len(values) if values else 0.0


def _r(x: float) -> float:
    # Rounded once, here, so result files and the report are byte-stable.
    return round(x, 4)


def score_case(case: Case, pred_items: Sequence[dict], threshold: float) -> dict:
    """Counts for one case. Returns {"ext": {dim: [tp, fp, fn]}, "det": {...}}."""
    ext, det = {}, {}
    scope_hits = scope_total = 0
    for dim in DIMS:
        gold = [i for i in case.items if i.dim == dim]
        pred = [p for p in pred_items if p.get("dim") == dim]
        pairs = match_spans([p["span"] for p in pred], [g.span for g in gold], threshold)
        tp = len(pairs)
        ext[dim] = [tp, len(pred) - tp, len(gold) - tp]
        det[dim] = [int(bool(gold) and bool(pred)),
                    int(bool(pred) and not gold),
                    int(bool(gold) and not pred)]
        if dim == "4.7":
            for i, j, _ in pairs:
                if gold[j].scope and pred[i].get("scope"):
                    scope_total += 1
                    scope_hits += int(gold[j].scope == pred[i]["scope"])
    violations = sum(1 for p in pred_items if not is_verbatim(case.prompt, p["span"]))
    return {"id": case.id, "ext": ext, "det": det,
            "scope": [scope_hits, scope_total],
            "verbatim": [violations, len(pred_items)]}


def _sum(rows: Sequence[dict], level: str, dim: str) -> List[int]:
    tp = fp = fn = 0
    for row in rows:
        a, b, c = row[level][dim]
        tp, fp, fn = tp + a, fp + b, fn + c
    return [tp, fp, fn]


def extraction_micro_f1(rows: Sequence[dict]) -> float:
    tp = fp = fn = 0
    for dim in DIMS:
        a, b, c = _sum(rows, "ext", dim)
        tp, fp, fn = tp + a, fp + b, fn + c
    return prf(tp, fp, fn)[2]


def detection_macro_f1(rows: Sequence[dict]) -> float:
    """Mean F1 over dimensions. A dimension with neither gold nor predictions
    in the sample is undefined and left out, so it cannot drag the mean to 0
    in a bootstrap resample that happens to miss it."""
    scores = []
    for dim in DIMS:
        tp, fp, fn = _sum(rows, "det", dim)
        if tp + fp + fn:
            scores.append(prf(tp, fp, fn)[2])
    return _mean(scores)


def bootstrap_ci(rows: Sequence[dict], metric, resamples: int = BOOTSTRAP_RESAMPLES,
                 seed: int = BOOTSTRAP_SEED) -> List[float]:
    """95% percentile interval, resampling cases with replacement.

    Cases are the unit, not items: items inside one prompt are not independent.
    Seeded, so the interval is the same on every run.
    """
    if len(rows) < 2:
        return [0.0, 0.0]
    rng = random.Random(seed)
    n = len(rows)
    values = sorted(metric([rows[rng.randrange(n)] for _ in range(n)])
                    for _ in range(resamples))
    return [_r(values[int(0.025 * resamples)]), _r(values[int(0.975 * resamples) - 1])]


def _per_dim(rows: Sequence[dict], level: str) -> dict:
    out = {}
    for dim in DIMS:
        tp, fp, fn = _sum(rows, level, dim)
        p, r, f = prf(tp, fp, fn)
        out[dim] = {"tp": tp, "fp": fp, "fn": fn,
                    "precision": _r(p), "recall": _r(r), "f1": _r(f)}
    return out


def _headline(rows: Sequence[dict]) -> dict:
    return {"n_cases": len(rows),
            "extraction_micro_f1": _r(extraction_micro_f1(rows)),
            "detection_macro_f1": _r(detection_macro_f1(rows))}


def evaluate(cases: Sequence[Case], predictions: Dict[str, Sequence[dict]],
             threshold: float = DEFAULT_THRESHOLD, per_case: bool = True) -> dict:
    """Score a system. `predictions` maps case id -> list of {dim, span[, scope]}."""
    rows = [score_case(c, predictions.get(c.id, []), threshold) for c in cases]

    tp = fp = fn = 0
    for dim in DIMS:
        a, b, c = _sum(rows, "ext", dim)
        tp, fp, fn = tp + a, fp + b, fn + c
    micro_p, micro_r, micro_f = prf(tp, fp, fn)
    ext_per_dim = _per_dim(rows, "ext")

    sensitivity = {}
    for t in SENSITIVITY_THRESHOLDS:
        t_rows = rows if t == threshold else [
            score_case(c, predictions.get(c.id, []), t) for c in cases]
        sensitivity[str(t)] = _r(extraction_micro_f1(t_rows))

    # Subset scores answer "does the number hold where a human checked the
    # labels?" and "is it a German-only or bullets-only effect?".
    by_id = {c.id: c for c in cases}
    subsets = {}
    for name, key in (("label_source", lambda c: c.label_source),
                      ("lang", lambda c: c.lang), ("shape", lambda c: c.shape)):
        for value in sorted({key(c) for c in cases}):
            subset = [r for r in rows if key(by_id[r["id"]]) == value]
            subsets["%s=%s" % (name, value)] = _headline(subset)

    scope_hits = sum(r["scope"][0] for r in rows)
    scope_total = sum(r["scope"][1] for r in rows)
    violations = sum(r["verbatim"][0] for r in rows)
    predicted = sum(r["verbatim"][1] for r in rows)

    result = {
        "threshold": threshold,
        "n_cases": len(rows),
        "extraction": {
            "micro": {"tp": tp, "fp": fp, "fn": fn, "precision": _r(micro_p),
                      "recall": _r(micro_r), "f1": _r(micro_f)},
            "micro_f1_ci95": bootstrap_ci(rows, extraction_micro_f1),
            # From the unrounded per-dimension scores: averaging values that
            # were already rounded can land exactly on a rounding boundary.
            "macro_f1": _r(_mean([prf(*_sum(rows, "ext", dim))[2] for dim in DIMS])),
            "per_dim": ext_per_dim,
        },
        "detection": {
            "macro_f1": _r(detection_macro_f1(rows)),
            "macro_f1_ci95": bootstrap_ci(rows, detection_macro_f1),
            "per_dim": _per_dim(rows, "det"),
        },
        "sensitivity_extraction_micro_f1": sensitivity,
        "subsets": subsets,
        "scope_4_7": {"correct": scope_hits, "scored": scope_total,
                      "accuracy": _r(scope_hits / scope_total) if scope_total else None},
        "verbatim": {"violations": violations, "predicted_items": predicted,
                     "violation_rate": _r(violations / predicted) if predicted else 0.0},
    }
    if per_case:
        # Counts per case, no text: enough to trace a surprising number back to
        # the cases that produced it.
        result["per_case"] = [
            {"id": r["id"],
             "tp": sum(r["ext"][d][0] for d in DIMS),
             "fp": sum(r["ext"][d][1] for d in DIMS),
             "fn": sum(r["ext"][d][2] for d in DIMS)} for r in rows]
    return result


def dataset_stats(cases: Sequence[Case]) -> dict:
    """Prevalence per dimension. Needed to read precision at all: a dimension
    present in every case would make an always-yes detector look perfect."""
    per_dim = {}
    for dim in DIMS:
        items = sum(1 for c in cases for i in c.items if i.dim == dim)
        present = sum(1 for c in cases if any(i.dim == dim for i in c.items))
        per_dim[dim] = {"items": items, "cases_with": present,
                        "cases_without": len(cases) - present}
    return {"n_cases": len(cases),
            "n_items": sum(len(c.items) for c in cases),
            "cases_without_any_item": sum(1 for c in cases if not c.items),
            "per_dim": per_dim,
            "by_lang": {l: sum(1 for c in cases if c.lang == l)
                        for l in sorted({c.lang for c in cases})},
            "by_shape": {s: sum(1 for c in cases if c.shape == s)
                         for s in sorted({c.shape for c in cases})},
            "by_label_source": {s: sum(1 for c in cases if c.label_source == s)
                                for s in sorted({c.label_source for c in cases})}}

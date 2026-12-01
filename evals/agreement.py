"""Second-annotator workflow: blind sheet out, agreement numbers in.

    python3 -m evals.agreement sheet --dataset evals/private/cases.jsonl --n 20 --out evals/private/blind-sheet.md
    python3 -m evals.agreement score --dataset evals/private/cases.jsonl --sheet evals/private/blind-sheet.md

The sheet shows prompts without labels. The second annotator pastes quotes
under each dimension. `score` then treats the sheet as a system and the first
annotator's labels as gold, with the same matcher every other system is scored
with. Two numbers come out:

- item-level F1 between the annotators (the ceiling a system can be expected
  to reach: nobody should beat the agreement between two humans by much),
- Cohen's kappa per dimension on "is this dimension present in the prompt".

Why not kappa on items: kappa needs a fixed set of units both annotators rate.
Items are spans the annotators choose themselves, so only presence per prompt
has such a fixed set.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from .match import token_f1, tokens
from .schema import DIM_NAMES, DIMS, Case, Item, load_cases
from .score import evaluate

SEPARATOR = " || "


def pick(cases, n: int):
    """Deterministic sample spread over shapes, so the sheet is not all one-liners."""
    by_shape = {}
    for case in sorted(cases, key=lambda c: hashlib.sha1(c.id.encode()).hexdigest()):
        by_shape.setdefault(case.shape, []).append(case)
    picked, pools = [], [by_shape[k] for k in sorted(by_shape)]
    while len(picked) < min(n, len(cases)):
        for pool in pools:
            if pool and len(picked) < n:
                picked.append(pool.pop(0))
    return sorted(picked, key=lambda c: c.id)


def write_sheet(cases, out: Path) -> None:
    lines = [
        "# Blind labelling sheet",
        "",
        "Label each prompt without looking at the existing labels. Rules: `evals/LABELING.md`.",
        "Under each dimension, paste the exact quotes from the prompt, separated by `%s`." % SEPARATOR.strip(),
        "Leave a line empty when the prompt has nothing for that dimension.",
        "For 4.7 add the scope after the quote: `quote @small` or `quote @large`.",
        "",
    ]
    for case in cases:
        lines += ["---", "", "## %s" % case.id, "", "```", case.prompt, "```", ""]
        lines += ["%s %s: " % (dim, DIM_NAMES[dim]) for dim in DIMS]
        lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")


def read_sheet(path: Path) -> dict:
    """Parse a filled-in sheet into {case id: [items]}."""
    predictions, current, in_code = {}, None, False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        head = re.match(r"^## (\S+)\s*$", line)
        if head:
            current = head.group(1)
            predictions[current] = []
            continue
        row = re.match(r"^(4\.[1-8]) [^:]+:(.*)$", line)
        if row and current:
            for quote in row.group(2).split(SEPARATOR.strip()):
                quote = quote.strip()
                if not quote:
                    continue
                scope = None
                tagged = re.match(r"^(.*)\s@(small|large)$", quote)
                if tagged:
                    quote, scope = tagged.group(1).strip(), tagged.group(2)
                item = {"dim": row.group(1), "span": quote}
                if scope:
                    item["scope"] = scope
                # The same quote pasted twice under one dimension is one item.
                if not any(e["dim"] == item["dim"] and e["span"] == quote for e in predictions[current]):
                    predictions[current].append(item)
    return predictions


# Coarser category schemes. If two annotators disagree on eight dimensions, the
# next question is whether they disagree about WHAT the items are or only about
# what to CALL them. Scoring the same two label sets under fewer categories
# separates the two. Internally each scheme maps onto existing dimension codes.
SCHEMES = (
    ("all eight dimensions", {d: d for d in DIMS}),
    ("dimension ignored (same spans?)", {d: "4.1" for d in DIMS}),
    ("do now / question / park (4.1, 4.2, 4.6+4.7)", {"4.1": "4.1", "4.2": "4.2", "4.6": "4.6", "4.7": "4.6"}),
)


def under_scheme(cases, second: dict, mapping: dict):
    """Both label sets re-expressed in a coarser scheme, duplicates merged."""
    mapped_cases, mapped_second = [], {}
    for case in cases:
        seen, items = set(), []
        for item in case.items:
            key = (mapping.get(item.dim), item.span)
            if key[0] and key not in seen:
                seen.add(key)
                items.append(Item(key[0], item.span))
        mapped_cases.append(Case(case.id, case.prompt, items, case.lang, case.shape,
                                 [], case.label_source, case.split))
        seen, preds = set(), []
        for item in second[case.id]:
            key = (mapping.get(item["dim"]), item["span"])
            if key[0] and key not in seen:
                seen.add(key)
                preds.append({"dim": key[0], "span": item["span"]})
        mapped_second[case.id] = preds
    return mapped_cases, mapped_second


# Why the draft holds a dimension, in a few words. Shown next to each proposal
# so the second annotator can veto with the rule in view.
REASONS = {
    "4.1": "something to do or decided now",
    "4.2": "a genuine question",
    "4.3": "excludes or displaces something",
    "4.4": "contains a reference",
    "4.5": "uncertainty or risk trigger",
    "4.6": "postponed or a soft idea",
    "4.7": "hedged, needs a check first",
    "4.8": "state statement",
}


def _covers(quote: str, span: str) -> bool:
    """True when a pasted quote contains the span or is about the same passage."""
    span_tokens = tokens(span)
    if not span_tokens:
        return False
    quote_tokens = set(tokens(quote))
    inside = sum(1 for t in span_tokens if t in quote_tokens) / len(span_tokens)
    return inside >= 0.8 or token_f1(quote, span) >= 0.5


def write_veto(cases, second: dict, out: Path) -> int:
    """Adjudication list for a quote sheet: one row per passage the two label
    sets disagree on, with the draft as the proposal. The second annotator
    ticks a row to overrule it. Cheaper than a meeting, and every decision is
    on file.

    References the second annotator did not mark are left out: whether a
    passage contains a path or an ID is not a judgement call.
    """
    short = lambda dims: " ".join(d[2:] for d in sorted(dims)) or "-"
    lines = ["# Veto list for the first annotation round", "",
             "Each row is a passage where your labels and the draft differ. The proposal is what",
             "goes into the gold set. Tick the box to overrule it and write the codes you want",
             "after the arrow. Untouched rows count as accepted.", "",
             "Not listed: references (paths, IDs, names) you did not mark, and extra codes that only",
             "come from one of your longer quotes covering a shorter passage.", "",
             "Codes: 1 requirement, 2 question, 3 rejection, 4 reference, 5 risk, 6 later, 7 maybe, 8 state.", ""]
    rows = 0
    for case in cases:
        if case.id not in second:
            continue
        mine = {}
        for item in case.items:
            mine.setdefault(item.span, set()).add(item.dim)
        block = []
        for span, draft in mine.items():
            yours = {q["dim"] for q in second[case.id] if _covers(q["span"], span)}
            # Listed are judgement calls only: a dimension the draft has and
            # the second annotator does not. Left out: references (mechanical),
            # and extra codes of the second annotator, which mostly come from
            # one long quote that happens to cover a shorter passage.
            missing = draft - yours - {"4.4"}
            if not missing:
                continue
            why = "; ".join("%s = %s" % (d[2:], REASONS[d]) for d in sorted(missing))
            block.append('- [ ] "%s"\n      draft: %s · you: %s · proposal: %s (%s) → '
                         % (span, short(draft), short(yours), short(draft), why))
        for quote in second[case.id]:
            if not any(_covers(quote["span"], span) for span in mine):
                block.append('- [ ] "%s"\n      draft: - · you: %s · proposal: no item (nothing the rulebook labels) → '
                             % (quote["span"], quote["dim"][2:]))
        if block:
            lines += ["## %s" % case.id, ""] + block + [""]
            rows += len(block)
    out.write_text("\n".join(lines), encoding="utf-8")
    return rows


def cohen_kappa(a: list, b: list) -> float:
    n = len(a)
    if not n:
        return 0.0
    observed = sum(1 for x, y in zip(a, b) if x == y) / n
    pa, pb = sum(a) / n, sum(b) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    return (observed - expected) / (1 - expected) if expected < 1 else 1.0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Blind labelling sheet and inter-annotator agreement.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sheet")
    s.add_argument("--dataset", required=True)
    s.add_argument("--n", type=int, default=20)
    s.add_argument("--out", required=True)
    c = sub.add_parser("score")
    c.add_argument("--dataset", required=True)
    c.add_argument("--sheet", required=True)
    c.add_argument("--out", help="write the aggregate numbers (no prompt text) to this JSON file")
    c.add_argument("--who", default="second annotator",
                   help="one-line description of the second annotator, shown in the report")
    v = sub.add_parser("veto")
    v.add_argument("--dataset", required=True)
    v.add_argument("--sheet", required=True)
    v.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    cases = load_cases(args.dataset)
    if args.cmd == "veto":
        rows = write_veto(cases, read_sheet(Path(args.sheet)), Path(args.out))
        print("wrote %d rows to %s" % (rows, args.out))
        return 0
    if args.cmd == "sheet":
        chosen = pick(cases, args.n)
        write_sheet(chosen, Path(args.out))
        print("wrote %d cases to %s" % (len(chosen), args.out))
        return 0

    second = read_sheet(Path(args.sheet))
    labelled = [c for c in cases if c.id in second]
    if not labelled:
        print("no case ids from the sheet found in the dataset")
        return 1
    result = evaluate(labelled, second, per_case=False)
    m = result["extraction"]["micro"]
    print("cases labelled twice: %d" % len(labelled))
    print("item-level agreement (second annotator scored against first): P %.3f  R %.3f  F1 %.3f"
          % (m["precision"], m["recall"], m["f1"]))

    # Kappa alone misleads when nearly every prompt has (or lacks) a dimension:
    # two annotators can agree on 95% of prompts and still get kappa 0, because
    # there is no variation left to agree about. Raw agreement and usage counts
    # are printed next to it for that reason.
    per_dim = {}
    print("\n%-26s %7s %10s %16s %16s %9s" % ("dimension", "kappa", "same y/n", "first: items/pr.", "second: items/pr.", "item F1"))
    for dim in DIMS:
        first = [int(any(i.dim == dim for i in case.items)) for case in labelled]
        other = [int(any(i["dim"] == dim for i in second[case.id])) for case in labelled]
        row = {
            "kappa": round(cohen_kappa(first, other), 3),
            "raw_agreement": round(sum(x == y for x, y in zip(first, other)) / len(labelled), 3),
            "first_items": sum(1 for case in labelled for i in case.items if i.dim == dim),
            "first_prompts": sum(first),
            "second_items": sum(1 for case in labelled for i in second[case.id] if i["dim"] == dim),
            "second_prompts": sum(other),
            "item_f1": result["extraction"]["per_dim"][dim]["f1"],
        }
        per_dim[dim] = row
        print("%-26s %7.3f %9.0f%% %10d / %-3d %12d / %-3d %9.3f" % (
            "%s %s" % (dim, DIM_NAMES[dim]), row["kappa"], 100 * row["raw_agreement"],
            row["first_items"], row["first_prompts"], row["second_items"], row["second_prompts"], row["item_f1"]))

    schemes = []
    print("\nitem-level agreement under coarser schemes:")
    for name, mapping in SCHEMES:
        mc, ms = under_scheme(labelled, second, mapping)
        sm = evaluate(mc, ms, per_case=False)["extraction"]["micro"]
        schemes.append({"scheme": name, "precision": sm["precision"], "recall": sm["recall"], "f1": sm["f1"]})
        print("  %-48s P %.3f  R %.3f  F1 %.3f" % (name, sm["precision"], sm["recall"], sm["f1"]))

    if args.out:
        Path(args.out).write_text(json.dumps({
            "n_cases": len(labelled), "second_annotator": args.who,
            "item_level": {"precision": m["precision"], "recall": m["recall"], "f1": m["f1"]},
            "per_dim": per_dim, "schemes": schemes,
        }, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        print("\nwrote %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Second-annotator round on fixed segments.

    python3 -m evals.segments sheet --dataset evals/private/cases.jsonl --n 20 \
        --exclude-sheet evals/private/blind-sheet.md --out evals/private/segment-sheet.md
    python3 -m evals.segments score --dataset evals/private/cases.jsonl \
        --sheet evals/private/segment-sheet.md --out evals/results/agreement_segments__private.json

Why a second format: in the first round the annotator pasted free quotes. Two
things were then mixed in one number: which dimension a passage belongs to, and
where an item starts and ends. Here the prompt is cut into numbered segments by
a mechanical rule that knows nothing about the labels, and the annotator only
writes dimension codes per segment. Both annotators rate the same fixed units,
so Cohen's kappa is valid at segment level, and span choice is out of the
picture.

The first annotator's side comes from the gold items: every item is projected
onto the segment that holds most of its words.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Sequence, Set

from .agreement import cohen_kappa, pick, read_sheet as read_quote_sheet
from .match import tokens
from .schema import DIM_NAMES, DIMS, Case, load_cases
from .score import prf

# A parenthetical long enough to carry its own item becomes its own segment.
# Short ones such as "(?)" or "(only 2)" stay inside their sentence.
_PAREN = re.compile(r"\([^()]{12,}\)")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.):])\s+")
_SENTENCE_END = re.compile(r"[.!?…]+[\"'”)\]]*$")

LEGEND = """\
Write the codes that apply after `dims:`, separated by spaces. Leave it empty
when nothing applies. Several codes per segment are normal.

  1  Requirement  something to do or treat as decided now. Also: a description
                  of what is wrong, a confirmation ("go ahead"), a slash command
  2  Question     a genuine question, including "..., right?" / "..., oder?"
  3  Rejection    not X, instead of X, first X before Y, skip X
  4  Reference    the segment contains a path, URL, ID, name, date or amount
  5  Risk         a destructive action, "I think / not sure", a contradiction,
                  a warning
  6  Later        explicitly postponed, or a soft idea ("we could", "would be nice")
  7  Maybe        a hedged proposal (evtl, maybe, (?)), a hypothesis, "check if
                  it makes sense". Not when it is postponed: then 6
  8  State        you say what you did or what is true now ("X is done",
                  "I renamed Y")
"""


def _sentences(text: str) -> List[str]:
    """Split at sentence ends, token by token.

    A token ends a sentence when it ends in . ! ? and its stem is an ordinary
    word. Stems with a dot or slash inside ("docs/TODO.md", "z.B.", "v2.0")
    are file names, abbreviations or versions and do not end a sentence.
    """
    out, current = [], []
    for token in text.split():
        current.append(token)
        m = _SENTENCE_END.search(token)
        if not m:
            continue
        stem = token[:m.start()]
        if "." in stem or "/" in stem or stem.isdigit():
            continue
        out.append(" ".join(current))
        current = []
    if current:
        out.append(" ".join(current))
    return out


def split_segments(prompt: str) -> List[str]:
    """Cut a prompt into segments: lines, then long parentheticals, then sentences.

    Purely mechanical and independent of any labels. Fragments with fewer than
    two words are attached to the segment before them.
    """
    segments: List[str] = []
    for line in prompt.splitlines():
        line = _BULLET.sub("", line).strip()
        if not line:
            continue
        chunks, pos = [], 0
        for m in _PAREN.finditer(line):
            chunks.append(line[pos:m.start()])
            chunks.append(m.group(0))
            pos = m.end()
        chunks.append(line[pos:])
        first_of_line, prefix = True, ""
        for chunk in chunks:
            for sentence in _sentences(chunk.strip()):
                if len(tokens(sentence)) < 2:
                    # A stray fragment joins the segment before it on the same
                    # line. At the start of a line it waits for the next
                    # sentence instead: a bullet stays a unit of its own.
                    if first_of_line:
                        prefix += sentence + " "
                    else:
                        segments[-1] += " " + sentence
                    continue
                segments.append(prefix + sentence)
                first_of_line, prefix = False, ""
        if prefix.strip():
            # The whole line was one short fragment ("ja", "P4"). That can be
            # an item of its own, so it stays a segment.
            segments.append(prefix.strip())
    return segments


def project(case: Case, segments: Sequence[str]) -> List[Set[str]]:
    """Dimension set per segment, derived from the case's gold items."""
    return project_items([(i.dim, i.span) for i in case.items], segments)


def project_items(items: Sequence[tuple], segments: Sequence[str]) -> List[Set[str]]:
    """Dimension set per segment for any list of (dimension, span) pairs:
    gold items or a system's output."""
    labels: List[Set[str]] = [set() for _ in segments]
    seg_tokens = [set(tokens(s)) for s in segments]
    for dim, span in items:
        item_tokens = tokens(span)
        if not item_tokens:
            continue
        shares = [sum(1 for t in item_tokens if t in st) / len(item_tokens) for st in seg_tokens]
        best = max(range(len(segments)), key=lambda i: (shares[i], -i)) if segments else None
        for i, share in enumerate(shares):
            # The segment with most of the item's words always gets it; an item
            # that straddles two segments is counted in both halves.
            if i == best or share >= 0.5:
                labels[i].add(dim)
    return labels


def write_sheet(cases: Sequence[Case], out: Path) -> None:
    lines = ["# Segment sheet", "",
             "Each prompt is cut into numbered segments. Do not look at the existing labels.", "",
             "```", LEGEND.rstrip("\n"), "```", ""]
    for case in cases:
        lines += ["---", "", "## %s" % case.id, ""]
        for i, segment in enumerate(split_segments(case.prompt), 1):
            lines += ["[%d] %s" % (i, segment), "    dims: ", ""]
    out.write_text("\n".join(lines), encoding="utf-8")


def parse_codes(text: str) -> Set[str]:
    """'1 4', '4.1, 4.4' and '1,4' all mean {4.1, 4.4}."""
    dims = set()
    for tok in re.findall(r"4\.[1-8]|[1-8]", text):
        dims.add(tok if tok.startswith("4.") else "4." + tok)
    return dims


def read_sheet(path: Path) -> Dict[str, List[Set[str]]]:
    result: Dict[str, List[Set[str]]] = {}
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        head = re.match(r"^## (\S+)\s*$", line)
        if head:
            current = head.group(1)
            result[current] = []
            continue
        row = re.match(r"^\s*dims:(.*)$", line)
        if row and current is not None:
            result[current].append(parse_codes(row.group(1)))
    return result


def score(cases: Sequence[Case], second: Dict[str, List[Set[str]]]) -> dict:
    first_all: List[Set[str]] = []
    second_all: List[Set[str]] = []
    n_cases = 0
    for case in cases:
        if case.id not in second:
            continue
        segments = split_segments(case.prompt)
        if len(segments) != len(second[case.id]):
            # The sheet was edited structurally or the splitter changed since
            # it was written. Comparing shifted rows would be meaningless.
            raise SystemExit("%s: sheet has %d segments, splitter gives %d"
                             % (case.id, len(second[case.id]), len(segments)))
        first_all += project(case, segments)
        second_all += second[case.id]
        n_cases += 1
    if not first_all:
        raise SystemExit("no case ids from the sheet found in the dataset")

    per_dim, tp_all, fp_all, fn_all = {}, 0, 0, 0
    for dim in DIMS:
        a = [int(dim in s) for s in first_all]
        b = [int(dim in s) for s in second_all]
        tp = sum(1 for x, y in zip(a, b) if x and y)
        fp = sum(1 for x, y in zip(a, b) if y and not x)
        fn = sum(1 for x, y in zip(a, b) if x and not y)
        tp_all, fp_all, fn_all = tp_all + tp, fp_all + fp, fn_all + fn
        per_dim[dim] = {"kappa": round(cohen_kappa(a, b), 3),
                        "raw_agreement": round(sum(x == y for x, y in zip(a, b)) / len(a), 3),
                        "first": sum(a), "second": sum(b), "both": tp,
                        "f1": round(prf(tp, fp, fn)[2], 3)}
    p, r, f = prf(tp_all, fp_all, fn_all)
    return {"n_cases": n_cases, "n_segments": len(first_all),
            "label_pairs": {"precision": round(p, 3), "recall": round(r, 3), "f1": round(f, 3)},
            "exact_set_match": round(sum(x == y for x, y in zip(first_all, second_all)) / len(first_all), 3),
            "per_dim": per_dim}


def _pairs_f1(reference: List[Set[str]], predicted: List[Set[str]]) -> dict:
    out, tp_all, fp_all, fn_all = {}, 0, 0, 0
    for dim in DIMS:
        tp = sum(1 for r, q in zip(reference, predicted) if dim in r and dim in q)
        fp = sum(1 for r, q in zip(reference, predicted) if dim not in r and dim in q)
        fn = sum(1 for r, q in zip(reference, predicted) if dim in r and dim not in q)
        tp_all, fp_all, fn_all = tp_all + tp, fp_all + fp, fn_all + fn
        out[dim] = round(prf(tp, fp, fn)[2], 3)
    p, r, f = prf(tp_all, fp_all, fn_all)
    return {"precision": round(p, 3), "recall": round(r, 3), "f1": round(f, 3), "per_dim_f1": out}


def compare_system(cases: Sequence[Case], second: Dict[str, List[Set[str]]], predictions: dict) -> dict:
    """Score one system against two references on the same segments: the gold
    labels and the second annotator's codes.

    This is the check for label bias. Gold drafted by a model can favour a
    model: a system that agrees with the gold far more than with an
    independent human has learned the first annotator's habits, not the task.
    """
    gold_all, human_all, system_all, n = [], [], [], 0
    for case in cases:
        if case.id not in second or case.id not in predictions:
            continue
        segments = split_segments(case.prompt)
        if len(segments) != len(second[case.id]):
            raise SystemExit("%s: sheet has %d segments, splitter gives %d"
                             % (case.id, len(second[case.id]), len(segments)))
        gold_all += project(case, segments)
        human_all += second[case.id]
        system_all += project_items([(i["dim"], i["span"]) for i in predictions[case.id]], segments)
        n += 1
    return {"n_cases": n, "n_segments": len(gold_all),
            "system_vs_gold": _pairs_f1(gold_all, system_all),
            "system_vs_second_annotator": _pairs_f1(human_all, system_all),
            "gold_vs_second_annotator": _pairs_f1(human_all, gold_all)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Second-annotator round on fixed segments.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sheet")
    s.add_argument("--dataset", required=True)
    s.add_argument("--n", type=int, default=20)
    s.add_argument("--exclude-sheet", help="quote sheet of an earlier round; its cases are left out")
    s.add_argument("--max-segments", type=int, default=14,
                   help="cases with more segments are skipped to keep the sheet short")
    s.add_argument("--out", required=True)
    c = sub.add_parser("score")
    c.add_argument("--dataset", required=True)
    c.add_argument("--sheet", required=True)
    c.add_argument("--out")
    c.add_argument("--who", default="second annotator")
    args = ap.parse_args(argv)

    cases = load_cases(args.dataset)
    if args.cmd == "sheet":
        used = set(read_quote_sheet(Path(args.exclude_sheet))) if args.exclude_sheet else set()
        pool = [c for c in cases if c.id not in used
                and 1 <= len(split_segments(c.prompt)) <= args.max_segments]
        chosen = pick(pool, args.n)
        write_sheet(chosen, Path(args.out))
        print("wrote %d cases, %d segments to %s" % (
            len(chosen), sum(len(split_segments(c.prompt)) for c in chosen), args.out))
        return 0

    result = score(cases, read_sheet(Path(args.sheet)))
    result["second_annotator"] = args.who
    lp = result["label_pairs"]
    print("cases: %d, segments: %d" % (result["n_cases"], result["n_segments"]))
    print("agreement on (segment, dimension) labels: P %.3f  R %.3f  F1 %.3f | identical label set on %.0f%% of segments"
          % (lp["precision"], lp["recall"], lp["f1"], 100 * result["exact_set_match"]))
    print("\n%-22s %7s %9s %7s %7s %6s" % ("dimension", "kappa", "same y/n", "first", "second", "both"))
    for dim in DIMS:
        d = result["per_dim"][dim]
        print("%-22s %7.3f %8.0f%% %7d %7d %6d" % (("%s %s" % (dim, DIM_NAMES[dim]))[:22], d["kappa"],
                                                   100 * d["raw_agreement"], d["first"], d["second"], d["both"]))
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print("\nwrote %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

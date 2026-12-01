"""Privacy check: does the public gold set leak text from private prompts?

The public cases are rewritten from real prompts. This script is the mechanical
half of the guarantee that the rewrite removed the real content (the other half
is a human reading the public set once):

1. No word sequence of N tokens (default 8) appears both in a public prompt and
   in any private prompt. Short shared phrases such as "go ahead with" are
   ordinary language; a long shared run means text was copied.
2. No public prompt contains a token from the private-entity list: every path,
   URL, identifier and name that the private labels mark as a context reference
   (dimension 4.4), plus any extra terms given with --deny.

Compared against two private sources when they exist: evals/private/cases.jsonl
and, with --db, every human-typed prompt in the local prompt log.

Local-only. In a public clone there is no private data and the script says so.

    python3 -m evals.leakcheck [--db ~/.parse-prompt/data/routing.db] [--n 8]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .match import tokens
from .sample_private import extract_typed

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "gold" / "cases.jsonl"
PRIVATE = ROOT / "private" / "cases.jsonl"

# Private context references that are ordinary words ("friday", "v2") reveal
# nothing when a public prompt shares them. The allow list lives next to the
# private data, not in this file: listing the terms here would publish them.
ALLOW_FILE = ROOT / "private" / "leak-allow.txt"


def shingles(text: str, n: int) -> set:
    toks = tokens(text)
    return {" ".join(toks[i:i + n]) for i in range(len(toks) - n + 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check the public gold set for private text.")
    ap.add_argument("--db", help="local routing.db; adds every typed prompt to the comparison")
    ap.add_argument("--n", type=int, default=8, help="length of a shared word run that counts as a leak")
    ap.add_argument("--deny", action="append", default=[], help="extra private term (repeatable)")
    ap.add_argument("--also", nargs="*", default=[],
                    help="further public files to check, e.g. the project README")
    args = ap.parse_args(argv)

    public = [json.loads(l) for l in PUBLIC.open(encoding="utf-8")]
    # Rulebook, readme and report are public too and quote example phrases.
    # They are checked like prompts so an example cannot carry private wording.
    for doc in sorted(ROOT.glob("*.md")) + [Path(f) for f in args.also]:
        public.append({"id": str(doc) if doc.parent != ROOT else doc.name,
                       "prompt": doc.read_text(encoding="utf-8")})
    private_texts, deny = [], {d.lower() for d in args.deny}
    allow = set()
    if ALLOW_FILE.exists():
        allow = {l.strip().lower() for l in ALLOW_FILE.read_text(encoding="utf-8").splitlines()
                 if l.strip() and not l.startswith("#")}
    if PRIVATE.exists():
        for line in PRIVATE.open(encoding="utf-8"):
            case = json.loads(line)
            private_texts.append(case["prompt"])
            for item in case["items"]:
                span = item["span"].strip().lower()
                if item["dim"] == "4.4" and span not in allow and len(span) > 2:
                    deny.add(span)
    if args.db:
        conn = sqlite3.connect("file:%s?mode=ro" % Path(args.db).expanduser(), uri=True)
        for (prompt,) in conn.execute("SELECT prompt FROM prompt_classifications"):
            typed = extract_typed(prompt or "")
            if typed:
                private_texts.append(typed)
        conn.close()
    if not private_texts:
        print("no private data found (public clone?) - nothing to compare against")
        return 0

    private_shingles = set()
    for text in private_texts:
        private_shingles |= shingles(text, args.n)

    # An allow entry that is a longer phrase (a product path that documentation
    # legitimately quotes) also clears the word runs it contains.
    allowed_runs = [" ".join(tokens(a)) for a in allow]
    hits = []
    for case in public:
        shared = sorted(run for run in shingles(case["prompt"], args.n) & private_shingles
                        if not any(run in phrase for phrase in allowed_runs))
        low = case["prompt"].lower()
        named = sorted(term for term in deny if term in low)
        if shared or named:
            hits.append((case["id"], shared[:3], named))

    print("compared %d public texts against %d private prompts (%d-token runs, %d private terms)"
          % (len(public), len(private_texts), args.n, len(deny)))
    for cid, shared, named in hits:
        print("LEAK %s  shared runs: %s  private terms: %s" % (cid, shared, named))
    print("leak check: %s" % ("FAILED, %d case(s)" % len(hits) if hits else "clean"))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())

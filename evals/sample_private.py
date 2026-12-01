"""Draw a seeded, stratified sample of human-typed prompts from a local routing.db.

Why this exists: the public gold set is rewritten, so it cannot tell how the
classifier behaves on the prompts a person really types. A private set drawn
from the prompt log closes that gap. This script only produces *candidates*;
a human or a labelling pass decides which ones become eval cases.

The prompt log contains far more than typed prompts: headless `--print` runs,
title and branch-name generators, task notifications, workspace seeds and
harness wrappers all pass through the same UserPromptSubmit hook. They are
filtered here, and the filter counts are printed, because any metric computed
on the unfiltered table mixes machine traffic into the denominator.

Local-only tool. Reads the DB read-only, writes one JSONL file, prints counts.
Never run in CI: there is no routing.db there.

Usage:
    python3 -m evals.sample_private --db ~/.parse-prompt/data/routing.db \
        --out .context/eval-private/candidates.jsonl --n 120
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Optional

# Prompts that a program wrote, not a person. Matched against the start of the
# logged text. These are harness strings, not private data.
MACHINE_PREFIXES = (
    "IMPORTANT: You are running in non-interactive",
    "You are generating a short conversation title",
    "You are generating a git branch name",
    "<task-notification>",
    "[Request interrupted",
)

# Harness blocks wrapped around the typed text. Removed, the remainder is kept.
WRAPPER_BLOCKS = re.compile(
    r"<(system_instruction|system-reminder|task-notification|pasted_content[^>]*)>.*?</\1>",
    re.DOTALL,
)

# Workspace seeds are written by an agent for another agent. They read like
# prompts but are not typed input.
SEED_MARKERS = ("FIRST ACTION", "You are in workspace `", "# Mission")

# Credentials must never enter a dataset, private or not.
SECRET_HINT = re.compile(
    r"(password|passwort|token|api[_-]?key|secret|bearer)\s*[:=]\s*\S{6,}"
    r"|sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}",
    re.IGNORECASE,
)

HARD_MARKERS = {
    "paren_q": re.compile(r"\(\?\)"),
    "hedge": re.compile(r"\b(evtl|eventuell|vielleicht|maybe|perhaps)\b", re.IGNORECASE),
    "defer": re.compile(r"\b(später|spaeter|irgendwann|later|someday|for now)\b", re.IGNORECASE),
    "bullets": re.compile(r"^\s*(?:[-*]|\d+[.):]?)\s+\S", re.MULTILINE),
    "state": re.compile(r"\b(habe|hab|ist jetzt|heißt jetzt|renamed|is done|ist durch|merged|gepullt)\b", re.IGNORECASE),
}


def extract_typed(prompt: str) -> Optional[str]:
    """Return the human-typed part of a logged prompt, or None for machine text."""
    stripped = prompt.lstrip()
    if stripped.startswith(MACHINE_PREFIXES):
        return None
    text = WRAPPER_BLOCKS.sub("", prompt).strip()
    if not text:
        return None
    if any(marker in text for marker in SEED_MARKERS):
        return None
    return text


def length_bucket(text: str) -> str:
    n = len(text)
    if n < 80:
        return "short"
    if n < 400:
        return "medium"
    return "long"


def markers(text: str) -> list:
    return sorted(name for name, rx in HARD_MARKERS.items() if rx.search(text))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True, help="path to routing.db (opened read-only)")
    ap.add_argument("--out", required=True, help="JSONL file for the candidates")
    ap.add_argument("--n", type=int, default=120, help="number of candidates to draw")
    ap.add_argument("--max-chars", type=int, default=1200,
                    help="longer prompts are excluded; the excluded share is printed")
    ap.add_argument("--seed", type=int, default=20261127)
    ap.add_argument("--require-regex",
                    help="only prompts matching this pattern are eligible. Use it to oversample a rare "
                         "phenomenon, and say so wherever the resulting scores are reported: a draw "
                         "selected by wording inflates recall for a system triggered by that wording")
    args = ap.parse_args()

    conn = sqlite3.connect("file:%s?mode=ro" % Path(args.db).expanduser(), uri=True)
    rows = conn.execute("SELECT prompt FROM prompt_classifications ORDER BY id").fetchall()
    conn.close()

    funnel = Counter(total_rows=len(rows))
    seen = set()
    pool = []
    for (prompt,) in rows:
        typed = extract_typed(prompt or "")
        if typed is None:
            funnel["machine_or_seed"] += 1
            continue
        key = re.sub(r"\s+", " ", typed.lower())
        if key in seen:
            funnel["duplicate"] += 1
            continue
        seen.add(key)
        if SECRET_HINT.search(typed):
            funnel["secret_hint"] += 1
            continue
        if len(typed) > args.max_chars:
            funnel["over_length_cap"] += 1
            continue
        if args.require_regex and not re.search(args.require_regex, typed, re.IGNORECASE):
            funnel["not_matching_require_regex"] += 1
            continue
        funnel["eligible"] += 1
        pool.append(typed)

    # Stratify by length x "has a hard marker". Hard-marker prompts are rare in
    # traffic but carry most of the dimensions under test, so every stratum
    # gets an equal share instead of a proportional one. The strata sizes are
    # printed so a reader can see how far the sample is from traffic.
    strata = {}
    for text in pool:
        strata.setdefault((length_bucket(text), bool(markers(text))), []).append(text)

    rng = random.Random(args.seed)
    per_stratum = max(1, args.n // max(1, len(strata)))
    picked = []
    for key in sorted(strata):
        bucket = strata[key][:]
        rng.shuffle(bucket)
        picked.extend((key, t) for t in bucket[:per_stratum])

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for (bucket, hard), text in picked:
            fh.write(json.dumps({
                # Content hash instead of the DB row id: stable across DBs and
                # it does not point back at a session.
                "id": hashlib.sha1(text.encode("utf-8")).hexdigest()[:10],
                "length_bucket": bucket,
                "markers": markers(text),
                "prompt": text,
            }, ensure_ascii=False) + "\n")

    print("funnel:", dict(funnel))
    print("strata (eligible prompts):",
          {"%s/%s" % (b, "hard" if h else "plain"): len(v) for (b, h), v in sorted(strata.items())})
    print("wrote %d candidates to %s" % (len(picked), out))


if __name__ == "__main__":
    main()

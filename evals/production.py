"""What the system did in production, read from local stores. Nothing is called.

    python3 -m evals.production extract --dataset evals/private/cases.jsonl --sessions-db PATH
    python3 -m evals.production score   --dataset evals/private/cases.jsonl
    python3 -m evals.production counts  --sessions-db PATH --routing-db PATH

`extract` looks up each private case in a session store (the SQLite file a
harness keeps of all messages), finds the turn the prompt was typed in and
takes the prompt analysis the agent wrote in that very turn. That analysis is
the real output of the LLM layer: the model of the day, with the whole
conversation in view, already paid for. It also stores the conversation
context of each case for the context arm of the LLM runs.

`score` turns those analyses into items and scores them like any system.
`counts` reports two usage facts as plain counts.

Local-only. Raw material stays under evals/private/; only aggregates are
written to evals/results/.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import List, Optional

from .match import is_verbatim
from .sample_private import SECRET_HINT, extract_typed
from .schema import load_cases
from .score import evaluate
from .systems import regex

ROOT = Path(__file__).resolve().parent
PRIVATE_DIR = ROOT / "private" / "production"
RESULTS = ROOT / "results"

# Section heading of an analysis file -> dimension. Checked in this order;
# the first pattern that matches the heading wins.
SECTIONS = [
    (re.compile(r"implicit|state-mismatch", re.I), "4.8"),
    (re.compile(r"tentative|eval-then-decide|inline-resolved", re.I), "4.7"),
    (re.compile(r"future|deferred", re.I), "4.6"),
    (re.compile(r"risk|ambiguit", re.I), "4.5"),
    (re.compile(r"context ref", re.I), "4.4"),
    (re.compile(r"decision|rejection", re.I), "4.3"),
    (re.compile(r"question", re.I), "4.2"),
    (re.compile(r"requirement", re.I), "4.1"),
]
EMPTY_BULLET = re.compile(r"^(none|keine?|nichts|n/a|-+|\(?leer\)?|\(none\))\b", re.I)
QUOTED = re.compile(r"\"([^\"\n]{3,})\"|„([^“”\"\n]{3,})[“”\"]|»([^«\n]{3,})«|`([^`\n]{2,})`")
ANALYSIS_FILE = re.compile(r"prompt-analysis[-\d]*\.md$")
# Words that label a group of references in an analysis ("Paths: ...") and are
# not references themselves.
REF_LABELS = {"pfade", "paths", "path", "entities", "ids", "entities/ids", "urls", "url", "credentials",
              "secrets", "credentials/secrets", "names", "people", "places", "names/people/places",
              "dates", "date", "amounts", "none", "keine", "n/a"}


def needle(prompt: str) -> str:
    """The longest line of a prompt, shortened: distinctive enough to find the
    message it was typed in."""
    return max(prompt.splitlines(), key=len).strip()[:70]


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _blocks(content: str) -> List[dict]:
    try:
        return json.loads(content).get("message", {}).get("content", []) or []
    except (ValueError, AttributeError):
        return []


def find_turn(db, prompt: str):
    """(session id, time of the prompt, time of the next user message) or None."""
    row = db.execute(
        "SELECT session_id, coalesce(sent_at, created_at) FROM session_messages "
        "WHERE role='user' AND content LIKE ? ESCAPE '\\' ORDER BY 2 LIMIT 1", (_like(needle(prompt)),)).fetchone()
    if not row:
        return None
    sid, ts = row
    nxt = db.execute(
        "SELECT MIN(coalesce(sent_at, created_at)) FROM session_messages "
        "WHERE session_id=? AND role='user' AND coalesce(sent_at, created_at) > ?", (sid, ts)).fetchone()[0]
    return sid, ts, nxt or "9999"


def analysis_in_turn(db, sid: str, ts: str, nxt: str):
    """The analysis text the agent wrote in this turn and the model that wrote it."""
    rows = db.execute(
        "SELECT content FROM session_messages WHERE session_id=? AND role='assistant' "
        "AND coalesce(sent_at, created_at) > ? AND coalesce(sent_at, created_at) < ? "
        "AND content LIKE '%prompt-analysis%' ORDER BY coalesce(sent_at, created_at)", (sid, ts, nxt))
    for (content,) in rows:
        try:
            model = json.loads(content).get("message", {}).get("model")
        except ValueError:
            model = None
        for block in _blocks(content):
            if block.get("type") != "tool_use":
                continue
            inp = block.get("input", {})
            if block.get("name") == "Write" and ANALYSIS_FILE.search(inp.get("file_path", "")):
                return inp.get("content", ""), model
            # Some analyses were written with a shell heredoc instead of the Write tool.
            command = inp.get("command", "")
            if block.get("name") == "Bash" and "prompt-analysis" in command:
                m = re.search(r"(# Prompt Analysis.*?)\n(?:EOF|PA_EOF|MD)\b", command, re.S)
                if m:
                    return m.group(1), model
    return None, None


def context_before(db, sid: str, ts: str, max_prev: int = 3, max_chars: int = 1500,
                   exclude: Optional["re.Pattern"] = None) -> dict:
    """What the agent had in view: the last assistant text and the user's
    previous prompts. Shortened, and dropped if it looks like it holds a
    credential or matches the caller's exclusion pattern (topics that should
    not be stored, such as private finances)."""
    prev_user = []
    for (content,) in db.execute(
            "SELECT content FROM session_messages WHERE session_id=? AND role='user' "
            "AND coalesce(sent_at, created_at) < ? ORDER BY coalesce(sent_at, created_at) DESC LIMIT 8", (sid, ts)):
        typed = extract_typed(content or "")
        if typed and not SECRET_HINT.search(typed):
            prev_user.append(typed[:400])
        if len(prev_user) == max_prev:
            break
    prev_assistant = ""
    for (content,) in db.execute(
            "SELECT content FROM session_messages WHERE session_id=? AND role='assistant' "
            "AND coalesce(sent_at, created_at) < ? AND content LIKE '%\"type\":\"text\"%' "
            "ORDER BY coalesce(sent_at, created_at) DESC LIMIT 5", (sid, ts)):
        texts = [b.get("text", "") for b in _blocks(content) if b.get("type") == "text"]
        text = "\n".join(t for t in texts if t.strip())
        if len(text) > 80:
            # The end of a message is what a user replies to: the open
            # questions, the options, the checklist.
            prev_assistant = text[-max_chars:]
            break
    if SECRET_HINT.search(prev_assistant):
        prev_assistant = ""
    if exclude and exclude.search(" ".join(prev_user) + " " + prev_assistant):
        # All or nothing: a half-removed context would be a different context.
        return {"prev_user": [], "prev_assistant": ""}
    return {"prev_user": list(reversed(prev_user)), "prev_assistant": prev_assistant}


def items_from_analysis(text: str, prompt: str) -> List[dict]:
    """Turn a free-form analysis into items: the section gives the dimension,
    a quote of the prompt inside the bullet gives the span. A bullet without a
    verbatim quote keeps its own wording, which is then counted as non-verbatim."""
    items, dim, seen = [], None, set()

    def add(d, span):
        key = (d, " ".join(span.split()))
        if span.strip() and key not in seen:
            seen.add(key)
            items.append({"dim": d, "span": span.strip()})

    routing = False
    for line in text.splitlines():
        if line.startswith("## "):
            # Newer analyses carry a table "Item | Dim | Route | Action". The
            # agent names the dimension itself there, also for dimensions that
            # have no section of their own in the file.
            routing = bool(re.search(r"item routing", line, re.I))
            dim = None if routing else next((d for rx, d in SECTIONS if rx.search(line)), None)
            continue
        if routing:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if line.lstrip().startswith("|") and len(cells) >= 2 and not set(cells[1]) <= set("-: "):
                for d in re.findall(r"4\.[1-8]", cells[1]):
                    add(d, re.sub(r"[*_`]", "", cells[0]))
            # Older analyses list routed items as headings: ### Item 1 (4.6): "quote"
            m = re.match(r"^###\s+Item\s+\d+\s+\((4\.[1-8])[^)]*\):\s*(.+)$", line)
            if m:
                add(m.group(1), m.group(2).strip().strip('"„“”'))
            continue
        if dim is None or not re.match(r"^\s{0,3}[-*]\s+\S", line):
            continue
        bullet = re.sub(r"^\s*[-*]\s+", "", line).strip()
        if EMPTY_BULLET.match(bullet):
            continue
        quotes = [next(g for g in m.groups() if g) for m in QUOTED.finditer(bullet)]
        verbatim = [q for q in quotes if is_verbatim(prompt, q)]
        if dim == "4.4":
            # Reference bullets list several things, quoted or not. Every
            # fragment that stands in the prompt as written counts as one.
            for q in verbatim:
                add(dim, q)
            for fragment in re.split(r"[|,;]|:\s|\s-\s", re.sub(r"[*_`\"„“”]", "", bullet)):
                fragment = fragment.strip(" .()")
                if (len(fragment) >= 3 and fragment.lower() not in REF_LABELS
                        and is_verbatim(prompt, fragment) and len(fragment.split()) <= 6):
                    add(dim, fragment)
            continue
        if verbatim:
            add(dim, max(verbatim, key=len))
        else:
            add(dim, re.sub(r"[*_`]", "", bullet)[:300])
    return items


def cmd_extract(args) -> int:
    db = sqlite3.connect("file:%s?mode=ro" % Path(args.sessions_db).expanduser(), uri=True)
    cases = load_cases(args.dataset)
    PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    exclude = re.compile(args.exclude_context, re.I) if args.exclude_context else None
    found = with_analysis = 0
    with (PRIVATE_DIR / "analyses.jsonl").open("w", encoding="utf-8") as fa, \
            (PRIVATE_DIR / "context.jsonl").open("w", encoding="utf-8") as fc:
        for case in cases:
            turn = find_turn(db, case.prompt)
            if not turn:
                continue
            found += 1
            sid, ts, nxt = turn
            ctx = context_before(db, sid, ts, exclude=exclude)
            if ctx["prev_user"] or ctx["prev_assistant"]:
                fc.write(json.dumps({"id": case.id, **ctx}, ensure_ascii=False) + "\n")
            text, model = analysis_in_turn(db, sid, ts, nxt)
            if text:
                with_analysis += 1
                fa.write(json.dumps({"id": case.id, "rep": 0, "model": model,
                                     "items": items_from_analysis(text, case.prompt)}, ensure_ascii=False) + "\n")
    print("cases: %d | located in the session store: %d | with an analysis from the same turn: %d"
          % (len(cases), found, with_analysis))
    return 0


def cmd_score(args) -> int:
    cases = load_cases(args.dataset)
    rows = [json.loads(l) for l in (PRIVATE_DIR / "analyses.jsonl").open(encoding="utf-8")]
    predictions = {r["id"]: r["items"] for r in rows}
    scored = [c for c in cases if c.id in predictions]
    result = evaluate(scored, predictions, per_case=False)
    # The regex on exactly the same cases, so the two rows can be compared.
    same = evaluate(scored, {c.id: regex.predict(c.prompt) for c in scored}, per_case=False)
    # Imported here: compare pulls in the run and segment modules, which this
    # module does not otherwise need.
    from .compare import guard_of
    result = {"system": "production", "dataset": {"name": "private"},
              "coverage": {"scored": len(scored), "missing": len(cases) - len(scored)},
              # What a regex check after the analysis would have added.
              "regex_as_guard": guard_of(scored, predictions),
              "regex_on_the_same_cases": {"extraction_micro_f1": same["extraction"]["micro"]["f1"],
                                          "detection_macro_f1": same["detection"]["macro_f1"],
                                          "detection_recall": {d: same["detection"]["per_dim"][d]["recall"]
                                                               for d in same["detection"]["per_dim"]}},
              "written_by": dict(Counter(r.get("model") or "unknown" for r in rows).most_common()),
              **result}
    m = result["extraction"]["micro"]
    print("production analyses: %d of %d cases" % (len(scored), len(cases)))
    print("extraction micro P %.3f R %.3f F1 %.3f %s" % (m["precision"], m["recall"], m["f1"], result["extraction"]["micro_f1_ci95"]))
    print("detection macro-F1 %.3f %s" % (result["detection"]["macro_f1"], result["detection"]["macro_f1_ci95"]))
    print("non-verbatim items: %d of %d" % (result["verbatim"]["violations"], result["verbatim"]["predicted_items"]))
    print("written by:", result["written_by"])
    out = RESULTS / "production__private.json"
    out.write_text(json.dumps(result, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    print("wrote %s" % out)
    return 0


def cmd_counts(args) -> int:
    result = {}
    db = sqlite3.connect("file:%s?mode=ro" % Path(args.sessions_db).expanduser(), uri=True)
    # How often does the agent run the regex classifier when it writes an analysis?
    # Text search over stored tool calls: an estimate, stated as such.
    analyses = classify = 0
    for (content,) in db.execute(
            "SELECT content FROM session_messages WHERE role='assistant' AND content LIKE '%tool_use%' "
            "AND (content LIKE '%# Prompt Analysis%' OR content LIKE '%classify(%' OR content LIKE '%import classify%')"):
        for block in _blocks(content):
            if block.get("type") != "tool_use":
                continue
            inp = block.get("input", {})
            body = inp.get("content", "") + inp.get("command", "")
            if "# Prompt Analysis" in body and "prompt-analysis" in (inp.get("file_path", "") + inp.get("command", "")):
                analyses += 1
            if re.search(r"import classify|parser\.classify\(|=\s*classify\(|in classify\(", inp.get("command", "")):
                classify += 1
    result["classifier_calls"] = {"analyses_written": analyses, "calls_to_classify": classify}
    print("analyses written: %d | calls to classify(): %d" % (analyses, classify))

    if args.routing_db:
        rdb = sqlite3.connect("file:%s?mode=ro" % Path(args.routing_db).expanduser(), uri=True)
        names = dict(rdb.execute("SELECT id, name FROM capabilities"))
        rows = [r for r in rdb.execute(
            "SELECT prompt, used_capability_id, recommended_capability_id FROM prompt_classifications")
            if extract_typed(r[0] or "") is not None]
        used = [r for r in rows if r[1] is not None]
        own = [r for r in used if names.get(r[1]) == "parse-prompt"]
        other = [r for r in used if names.get(r[1]) != "parse-prompt"]
        result["routing"] = {
            "typed_prompts": len(rows), "with_a_recorded_use": len(used),
            # The parser itself runs on every prompt. Counting it as a "use"
            # makes any recommendation of it a hit.
            "use_is_the_parser_itself": len(own),
            "real_uses": len(other),
            "real_uses_matching_the_recommendation": sum(1 for r in other if r[1] == r[2]),
        }
        print("routing:", result["routing"])
    out = RESULTS / "production_counts.json"
    out.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print("wrote %s" % out)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Production evidence from local stores.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--dataset", required=True)
    e.add_argument("--sessions-db", required=True)
    e.add_argument("--exclude-context", help="regex; a conversation context that matches is not stored")
    s = sub.add_parser("score")
    s.add_argument("--dataset", required=True)
    c = sub.add_parser("counts")
    c.add_argument("--sessions-db", required=True)
    c.add_argument("--routing-db")
    args = ap.parse_args(argv)
    return {"extract": cmd_extract, "score": cmd_score, "counts": cmd_counts}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())

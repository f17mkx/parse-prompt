#!/usr/bin/env python3
"""
Route-prompt hook. Runs on UserPromptSubmit.

Reads prompt from stdin, classifies intent + extracts keywords via the shared
routing library at ../lib/routing.py, and logs the prompt.

This hook has one side effect: it writes a prompt_classifications row (the
local prompt log).

Until v2.0.0 it also appended a todo to .context/todos.md whenever the keyword
classifier below returned intent=backlog. That writer is gone: a deferral word
anywhere in a prompt was enough to fire it, and every entry it produced in the
author's setup was a false positive. Deferred ideas are the job of the skill
(dimension 4.6), which reads the sentence instead of matching a word.

It prints nothing. Until 2026-12 it also emitted a systemMessage with ranked
skill/agent candidates from keyword scoring. That output was removed: measured
on the author's own log, almost every recorded "use" was the parser itself,
which runs on every prompt; 49 real uses remained and 12 matched the
recommendation, while the message was injected into every context window.
See evals/REPORT.md ("What the agent wrote in production") for the counts.

The candidates are still computed and stored with each row, so the question
can be re-examined on your own data. The prompt log is also what
`python3 -m evals.sample_private` draws an eval set from.

Adopters: set PARSE_PROMPT_ROOT env var to your install root if it isn't
~/.parse-prompt/ (lib path resolution + default DB location both follow it).
"""

import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

# Resolve the shared lib. Default install root is ~/.parse-prompt/, override
# with PARSE_PROMPT_ROOT env var if you installed elsewhere.
INSTALL_ROOT = Path(os.environ.get("PARSE_PROMPT_ROOT", Path.home() / ".parse-prompt"))
sys.path.insert(0, str(INSTALL_ROOT / "lib"))
import routing  # noqa: E402

DB = routing.DEFAULT_DB


def log_classification(session_id, prompt, intent, keywords, complexity, candidates):
    """Persist row in prompt_classifications for feedback-loop analysis."""
    conn = sqlite3.connect(DB)
    cur = conn.cursor()
    prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()[:16]
    matched = {str(c["id"]): c["score"] for c in candidates}
    recommended = candidates[0]["id"] if candidates else None
    cur.execute("""
        INSERT INTO prompt_classifications
        (session_id, prompt_hash, prompt, intent, keywords_json, complexity,
         matched_capabilities_json, recommended_capability_id, outcome)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unknown')
    """, (session_id, prompt_hash, prompt, intent,
          json.dumps(list(keywords)), complexity,
          json.dumps(matched), recommended))
    conn.commit()
    conn.close()


def main():
    try:
        raw = sys.stdin.read()
    except Exception:
        return

    prompt = raw.strip()
    stdin_session_id = ""
    if prompt.startswith("{"):
        try:
            data = json.loads(prompt)
            prompt = data.get("prompt") or data.get("message") or prompt
            stdin_session_id = data.get("session_id") or data.get("sessionId") or ""
        except Exception:
            pass

    if not prompt or len(prompt) < 5:
        return

    result = routing.route_text(prompt, cwd=os.getcwd())
    intent = result["intent"]
    complexity = result["complexity"]
    keywords = result["keywords"]
    candidates = result["candidates"]

    # Side effect 1: log the prompt with its classification
    session_id = stdin_session_id or os.environ.get("CLAUDE_SESSION_ID", "")
    try:
        log_classification(session_id, prompt, intent, keywords, complexity, candidates)
    except Exception:
        pass  # never break the hook on log failure

    # No output on purpose: the ranked-candidate systemMessage was removed, see
    # the module docstring. A hook that prints nothing adds nothing to the context.

if __name__ == "__main__":
    main()

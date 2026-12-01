"""System under test: an LLM that follows the parse-prompt spec.

The model is called through the Claude Code CLI in headless mode
(`claude -p`), so a run uses whatever login the CLI has and needs no API key.
Each call is one prompt in, one structured list of items out.

Four arms, two switches:

    spec   full  = skills/parse-prompt.md verbatim (what an agent reads)
           thin  = one line per dimension, generated from lib/dimensions.py
    hints  off   = the model sees only the prompt
           on    = the model also sees the regex classifier's output as
                   candidates

`thin` without hints is what happens in production when the agent does not
call classify(); `thin` with hints is what the slimmed-down skill intended.

The wrapper in evals/prompts/wrapper.md states the output format only (exact
quotes, one item per clause, references quoted by themselves). What belongs in
which dimension comes from the spec arm, not from the wrapper.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import List, Optional

from ..schema import DIMS
from . import regex

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "evals" / "prompts" / "wrapper.md"
FULL_SPEC = ROOT / "skills" / "parse-prompt.md"

ARMS = {
    # arm name: (spec, hints)
    "full": ("full", False),
    "thin": ("thin", False),
    "thin+hints": ("thin", True),
    "full+hints": ("full", True),
}

SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "dim": {"type": "string", "enum": list(DIMS)},
            "span": {"type": "string"},
            "scope": {"type": "string", "enum": ["small", "large", "none"]},
        },
        "required": ["dim", "span", "scope"],
        "additionalProperties": False,
    }}},
    "required": ["items"],
    "additionalProperties": False,
}


def thin_spec() -> str:
    """One line per dimension from the library's own metadata, so the thin arm
    cannot drift from what the code says the dimensions are."""
    dims = regex.load_parser().D.DIMENSIONS
    return "## Dimensions\n\n" + "\n".join(
        "- %s %s: %s" % (d["id"], d["title"], d["description"]) for d in dims)


def system_prompt(arm: str) -> str:
    spec, _ = ARMS[arm]
    wrapper = WRAPPER.read_text(encoding="utf-8").strip()
    if spec == "thin":
        return wrapper + "\n\n" + thin_spec() + "\n"
    return (FULL_SPEC.read_text(encoding="utf-8").rstrip()
            + "\n\n---\n\nThe text above is the skill an agent follows in production. "
              "Here you perform only its Step 4 (parse into 8 dimensions). "
              "Ignore every step about reading files, routing, logging or writing reports.\n\n"
            + wrapper + "\n")


def user_message(prompt: str, arm: str, context: Optional[dict] = None) -> str:
    _, hints = ARMS[arm]
    parts = []
    if context:
        # Same information the agent has in production: what the assistant
        # said last and what the user typed before.
        lines = ["<conversation_context>"]
        for earlier in context.get("prev_user", []):
            lines.append("earlier user prompt: " + earlier)
        if context.get("prev_assistant"):
            lines.append("last assistant message (shortened): " + context["prev_assistant"])
        lines.append("</conversation_context>")
        parts.append("\n".join(lines))
    parts.append("<prompt>\n%s\n</prompt>" % prompt)
    if hints:
        candidates = regex.predict(prompt)
        lines = ['<candidates source="regex pre-pass, may be wrong or incomplete">']
        lines += ["%s: %s" % (c["dim"], json.dumps(c["span"], ensure_ascii=False)) for c in candidates]
        lines.append("</candidates>")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def call(prompt: str, arm: str, model: str, effort: str = "low",
         context: Optional[dict] = None, timeout_s: int = 180) -> dict:
    """One headless call. Never raises: failures come back as status != ok,
    so the runner can file them as errors instead of scoring them as answers."""
    cmd = ["claude", "-p", "--model", model, "--effort", effort,
           "--system-prompt", system_prompt(arm),
           "--json-schema", json.dumps(SCHEMA),
           "--tools", "", "--output-format", "json", "--no-session-persistence",
           # Without the user's settings no personal hooks fire. An eval prompt
           # must not end up in a prompt log or trip a workflow hook.
           "--setting-sources", "project,local",
           "--disable-slash-commands", "--strict-mcp-config"]
    env = dict(os.environ)
    # A key in the environment would silently bill the API instead of the login.
    env.pop("ANTHROPIC_API_KEY", None)
    started = time.time()
    # An empty working directory: no project settings, no CLAUDE.md, no repo context.
    with tempfile.TemporaryDirectory(prefix="pp-eval-") as cwd:
        try:
            proc = subprocess.run(cmd, input=user_message(prompt, arm, context), capture_output=True,
                                  text=True, timeout=timeout_s, cwd=cwd, env=env)
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "wall_s": round(time.time() - started, 2)}
    wall = round(time.time() - started, 2)
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"status": "no-json", "wall_s": wall, "stderr": proc.stderr[-300:]}
    structured = out.get("structured_output")
    if out.get("is_error") or not isinstance(structured, dict) or "items" not in structured:
        return {"status": "no-answer", "wall_s": wall, "subtype": out.get("subtype"),
                "stop_reason": out.get("stop_reason")}
    items: List[dict] = []
    for raw in structured["items"]:
        item = {"dim": raw["dim"], "span": raw["span"]}
        if raw["dim"] == "4.7" and raw.get("scope") in ("small", "large"):
            item["scope"] = raw["scope"]
        items.append(item)
    usage = out.get("usage", {})
    return {
        "status": "ok", "items": items, "wall_s": wall,
        "api_ms": out.get("duration_api_ms"), "ttft_ms": out.get("ttft_ms"),
        # Tokens of the model under test only. The CLI makes a small side
        # request with another model per call; it is kept apart below.
        "usage": {k: usage.get(k, 0) for k in ("input_tokens", "output_tokens",
                                               "cache_read_input_tokens", "cache_creation_input_tokens")},
        "model_usage": {m: {"in": u.get("inputTokens", 0), "out": u.get("outputTokens", 0),
                            "cache_read": u.get("cacheReadInputTokens", 0),
                            "cache_write": u.get("cacheCreationInputTokens", 0)}
                        for m, u in out.get("modelUsage", {}).items()},
    }

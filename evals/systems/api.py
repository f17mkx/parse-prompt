"""System under test: the same arms as systems/headless.py, called through the
Anthropic API instead of the Claude Code CLI.

Use this where a clean single request matters (one model, no CLI scaffolding,
billed tokens, true request latency). It costs API credits; the CLI path does
not. Prompts and schema are shared with the CLI path, so the two differ only
in transport.

No fallback model is configured on purpose: if the API served another model,
the score would be attributed to the wrong one. A refusal is recorded as its
own outcome.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Optional

from .headless import SCHEMA, system_prompt, user_message

_client = None


def load_key(key_file: Optional[str]) -> str:
    """API key from a KEY=VALUE file or the environment. The file is parsed,
    never sourced: a dotenv file may hold lines a shell would choke on, and
    sourcing can echo other secrets."""
    if key_file:
        for line in Path(key_file).expanduser().read_text(errors="replace").splitlines():
            m = re.match(r"\s*(?:export\s+)?ANTHROPIC_API_KEY\s*=\s*(.+?)\s*$", line)
            if m:
                return m.group(1).strip("'\"")
        raise SystemExit("no ANTHROPIC_API_KEY line in %s" % key_file)
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("no API key: pass --key-file or set ANTHROPIC_API_KEY")
    return key


def client(key_file: Optional[str] = None):
    global _client
    if _client is None:
        import anthropic  # imported here so the offline track never needs the package
        _client = anthropic.Anthropic(api_key=load_key(key_file))
    return _client


def call(prompt: str, arm: str, model: str, effort: str = "low",
         context: Optional[dict] = None, key_file: Optional[str] = None) -> dict:
    """One API request. Never raises for an API-side failure: the runner files
    those as errors instead of scoring them."""
    import anthropic
    started = time.time()
    try:
        response = client(key_file).messages.create(
            model=model,
            max_tokens=8000,
            # The spec is the stable part of every request; marked for caching.
            # A prefix below the model's minimum simply is not cached.
            system=[{"type": "text", "text": system_prompt(arm), "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user_message(prompt, arm, context)}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
        )
    except anthropic.RateLimitError:
        return {"status": "rate-limit", "wall_s": round(time.time() - started, 2)}
    except anthropic.APIStatusError as exc:
        return {"status": "api-error-%s" % exc.status_code, "wall_s": round(time.time() - started, 2)}
    except anthropic.APIConnectionError:
        return {"status": "connection-error", "wall_s": round(time.time() - started, 2)}
    wall = round(time.time() - started, 2)
    usage = {k: getattr(response.usage, k, 0) or 0 for k in (
        "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
    base = {"wall_s": wall, "api_ms": int(wall * 1000), "usage": usage, "served_model": response.model, "via": "api"}
    if not response.model.startswith(model):
        return {"status": "model-mismatch", **base}
    if response.stop_reason == "refusal":
        return {"status": "refusal", **base}
    if response.stop_reason == "max_tokens":
        return {"status": "truncated", **base}
    try:
        text = next(b.text for b in response.content if b.type == "text")
        raw_items = json.loads(text)["items"]
    except (StopIteration, ValueError, KeyError):
        return {"status": "no-answer", **base}
    items = []
    for raw in raw_items:
        item = {"dim": raw["dim"], "span": raw["span"]}
        if raw["dim"] == "4.7" and raw.get("scope") in ("small", "large"):
            item["scope"] = raw["scope"]
        items.append(item)
    return {"status": "ok", "items": items,
            "model_usage": {model: {"in": usage["input_tokens"], "out": usage["output_tokens"],
                                    "cache_read": usage["cache_read_input_tokens"],
                                    "cache_write": usage["cache_creation_input_tokens"]}},
            **base}

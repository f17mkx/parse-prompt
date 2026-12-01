"""Dataset format, loader and linter for parse-prompt eval cases.

One JSON object per line:

    {"id": "pub-001", "lang": "en", "shape": "prose", "tags": ["defer"],
     "prompt": "...", "items": [{"dim": "4.6", "span": "...", "scope": "small"}],
     "label_source": "model-drafted", "split": "dev"}

Every gold item is anchored to a verbatim span of the prompt. That is the
contract the product itself makes ("quotes verbatim, never paraphrased"), and
it is what lets a deterministic matcher score the output without a judge.

The linter runs on every load. A dataset that does not lint is a broken eval,
so loading fails loudly instead of scoring against bad labels.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

DIMS = ("4.1", "4.2", "4.3", "4.4", "4.5", "4.6", "4.7", "4.8")

DIM_NAMES = {
    "4.1": "Requirements",
    "4.2": "Questions",
    "4.3": "Rejections",
    "4.4": "References",
    "4.5": "Risks / ambiguities",
    "4.6": "Future work",
    "4.7": "Tentative",
    "4.8": "Implicit followups",
}

LANGS = ("de", "en", "mixed")
SHAPES = ("one-liner", "prose", "bullets")
# human-verified: labelled blind by a second person and adjudicated.
# verified-twin:  public rewrite of a human-verified private case. Its labels mirror the
#                 adjudicated ones; nobody has checked the rewritten prompt itself.
LABEL_SOURCES = ("model-drafted", "human-verified", "verified-twin")
SPLITS = ("dev", "test")
SCOPES = ("small", "large")


class DatasetError(ValueError):
    """Raised with every lint problem found, not just the first one."""


@dataclass(frozen=True)
class Item:
    dim: str
    span: str
    scope: Optional[str] = None  # only meaningful for 4.7

    def as_dict(self) -> dict:
        d = {"dim": self.dim, "span": self.span}
        if self.scope:
            d["scope"] = self.scope
        return d


@dataclass
class Case:
    id: str
    prompt: str
    items: List[Item]
    lang: str
    shape: str
    tags: List[str] = field(default_factory=list)
    label_source: str = "model-drafted"
    split: str = "dev"


def squash(text: str) -> str:
    """Collapse whitespace. Gold spans may be written on one line even when the
    prompt wraps; everything else must match character for character."""
    return " ".join(text.split())


def _lint_case(raw: dict, line_no: int, seen_ids: set) -> List[str]:
    problems = []
    cid = raw.get("id")
    where = "line %d (%s)" % (line_no, cid or "no id")
    if not cid or not isinstance(cid, str):
        problems.append("%s: missing id" % where)
    elif cid in seen_ids:
        problems.append("%s: duplicate id" % where)
    prompt = raw.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        problems.append("%s: empty prompt" % where)
        prompt = ""
    for key, allowed in (("lang", LANGS), ("shape", SHAPES),
                         ("label_source", LABEL_SOURCES), ("split", SPLITS)):
        if raw.get(key) not in allowed:
            problems.append("%s: %s must be one of %s" % (where, key, list(allowed)))
    flat_prompt = squash(prompt)
    seen_items = set()
    for item in raw.get("items", []):
        dim, span = item.get("dim"), item.get("span", "")
        if dim not in DIMS:
            problems.append("%s: unknown dimension %r" % (where, dim))
        if not span.strip():
            problems.append("%s: empty span in %s" % (where, dim))
        elif squash(span) not in flat_prompt:
            # The single most common labelling mistake: a paraphrased or
            # typo-corrected quote. It would silently lower every system's score.
            problems.append("%s: span is not verbatim in the prompt: %r" % (where, span[:60]))
        if (dim, squash(span)) in seen_items:
            problems.append("%s: duplicate item %s %r" % (where, dim, span[:40]))
        seen_items.add((dim, squash(span)))
        scope = item.get("scope")
        if scope is not None and (dim != "4.7" or scope not in SCOPES):
            problems.append("%s: scope is only valid on 4.7 and must be small|large" % where)
    return problems


def load_cases(path) -> List[Case]:
    path = Path(path)
    problems: List[str] = []
    cases: List[Case] = []
    seen_ids: set = set()
    with path.open(encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                problems.append("line %d: invalid JSON (%s)" % (line_no, exc))
                continue
            problems.extend(_lint_case(raw, line_no, seen_ids))
            seen_ids.add(raw.get("id"))
            cases.append(Case(
                id=raw.get("id", ""),
                prompt=raw.get("prompt", ""),
                items=[Item(i.get("dim"), i.get("span", ""), i.get("scope"))
                       for i in raw.get("items", [])],
                lang=raw.get("lang", ""),
                shape=raw.get("shape", ""),
                tags=list(raw.get("tags", [])),
                label_source=raw.get("label_source", ""),
                split=raw.get("split", ""),
            ))
    if problems:
        raise DatasetError("%s has %d problem(s):\n  %s" % (path, len(problems), "\n  ".join(problems)))
    if not cases:
        raise DatasetError("%s contains no cases" % path)
    return cases

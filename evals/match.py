"""Deterministic matching of predicted spans against gold spans.

Why token overlap and not an LLM judge: both sides quote the same prompt
verbatim, so "is this the same item?" is a question about character ranges,
not about meaning. A token-overlap rule answers it offline, for free, and
identically on every run, which is what a CI gate needs.

Why token F1 and not containment: the regex classifier returns a whole
sentence or bullet as one item. Under containment that one long span would
"cover" every gold item inside it. Token F1 is symmetric, so a span that is
far too long (or far too short) stops counting as the same item.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import List, Sequence, Tuple

# `(?)` is kept as a token of its own: it is the product's signature marker and
# an item that consists of little else must still be matchable.
_TOKEN = re.compile(r"\(\?\)|\w+", re.UNICODE)

DEFAULT_THRESHOLD = 0.5


def normalise(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def tokens(text: str) -> List[str]:
    return _TOKEN.findall(normalise(text))


def token_f1(pred: str, gold: str) -> float:
    """SQuAD-style F1 over token multisets. 1.0 = same tokens, 0.0 = disjoint."""
    p, g = Counter(tokens(pred)), Counter(tokens(gold))
    if not p or not g:
        return 0.0
    overlap = sum((p & g).values())
    if overlap == 0:
        return 0.0
    precision = overlap / sum(p.values())
    recall = overlap / sum(g.values())
    return 2 * precision * recall / (precision + recall)


def match_spans(pred: Sequence[str], gold: Sequence[str],
                threshold: float = DEFAULT_THRESHOLD) -> List[Tuple[int, int, float]]:
    """One-to-one assignment of predictions to gold items.

    Greedy by descending score. Each prediction and each gold item is used at
    most once, so one long prediction cannot collect credit for several gold
    items, and several near-duplicates cannot all hit the same gold item.
    Ties are broken by index so the result never depends on dict or set order.
    """
    scored = []
    for i, p in enumerate(pred):
        for j, g in enumerate(gold):
            s = token_f1(p, g)
            if s >= threshold:
                scored.append((s, i, j))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))
    used_pred, used_gold, pairs = set(), set(), []
    for s, i, j in scored:
        if i in used_pred or j in used_gold:
            continue
        used_pred.add(i)
        used_gold.add(j)
        pairs.append((i, j, s))
    return pairs


def is_verbatim(prompt: str, span: str) -> bool:
    """True when the span occurs in the prompt, ignoring case and whitespace.

    Used on predictions only. A system that paraphrases breaks the verbatim
    contract; that is reported as its own rate instead of being hidden inside
    a lower F1.
    """
    def flat(t: str) -> str:
        return " ".join(normalise(t).split())
    return flat(span) in flat(prompt)

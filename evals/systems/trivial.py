"""Sanity systems. They test the harness, not the product.

oracle       - returns the gold labels. Must score 1.0; anything less means the
               scorer or the dataset is broken.
null         - returns nothing. Must score 0; anything more means the scorer
               gives credit for silence.
whole-prompt - returns the entire prompt as one item in every dimension. Shows
               what a system gets for free: high detection recall, and almost
               no extraction credit.
"""

from __future__ import annotations

from typing import List

from ..schema import DIMS, Case


def oracle(case: Case) -> List[dict]:
    return [i.as_dict() for i in case.items]


def null(case: Case) -> List[dict]:
    return []


def whole_prompt(case: Case) -> List[dict]:
    return [{"dim": dim, "span": case.prompt} for dim in DIMS]

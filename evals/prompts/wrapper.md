# Task

You are given one prompt that a user typed to an AI coding assistant. Extract its items and assign each to a dimension.

Output contract:

- Every item is an exact quote from the prompt. Copy the characters as they are, typos included. Do not paraphrase, translate, shorten or correct.
- Quote the clause that carries the item, not the whole paragraph. Two actions in one sentence are two items.
- The same quote may appear under several dimensions when several apply.
- For dimension 4.4, quote each reference by itself (the path, URL, identifier or name), not the sentence around it.
- For dimension 4.7, set `scope` to `small` (can be settled within the same turn) or `large` (approach, architecture, a new feature). For every other dimension set `scope` to `none`.
- A prompt may contain no items at all. Return an empty list then.

Do nothing else: no files, no routing, no explanation. Return only the structured result.

"""System under test: the deterministic regex classifier in lib/parser.py.

The adapter turns classify() output into the common prediction format, a list
of {dim, span[, scope]}. It calls the library's real entry point; nothing about
the classification is re-implemented here, otherwise the eval would measure the
adapter instead of the product.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import List, Optional

REPO_LIB = Path(__file__).resolve().parents[2] / "lib"

_loaded = {}  # lib dir -> parser module


def load_parser(lib_path: Optional[str] = None):
    """Import parser.py from a lib directory (default: this repo's lib/).

    `--lib-path` exists so another checkout of the same library can be scored
    against the same gold set, for example a newer unreleased copy.
    """
    lib_dir = Path(lib_path).expanduser().resolve() if lib_path else REPO_LIB
    if lib_dir in _loaded:
        return _loaded[lib_dir]
    if _loaded:
        # parser.py does `import dimensions`, a top-level name. Two libs in one
        # process would share whichever `dimensions` was imported first and the
        # second one would be scored with the wrong patterns.
        raise RuntimeError("one lib per process: already loaded %s" % next(iter(_loaded)))
    spec = importlib.util.spec_from_file_location("pp_eval_parser", lib_dir / "parser.py")
    module = importlib.util.module_from_spec(spec)
    # Must be registered before exec: the module's dataclasses resolve their
    # postponed annotations through sys.modules and fail on Python 3.9 otherwise.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _loaded[lib_dir] = module
    return module


def predict(prompt: str, lib_path: Optional[str] = None) -> List[dict]:
    parser = load_parser(lib_path)
    out, seen = [], set()

    def add(dim, span, scope=None):
        key = (dim, " ".join(span.split()))
        if span.strip() and key not in seen:
            seen.add(key)
            item = {"dim": dim, "span": span}
            if scope:
                item["scope"] = scope
            out.append(item)

    for dim, items in parser.classify(prompt).items():
        for item in items:
            if dim == "4.4":
                # classify() reports context refs as one item per sentence with
                # the concrete refs in metadata. The refs are the content of
                # this dimension, so each one becomes its own prediction.
                for refs in item.metadata.get("refs", {}).values():
                    for ref in refs:
                        add(dim, ref)
            else:
                add(dim, item.verbatim, item.metadata.get("scope") if dim == "4.7" else None)
    return out

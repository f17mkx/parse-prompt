"""Run an LLM arm over a dataset and store the raw outputs.

    python3 -m evals.llm run --arm thin --model claude-haiku-5-5 --split dev --limit 10
    python3 -m evals.llm usage evals/runs/claude-haiku-5-5__thin

Running and scoring are separate on purpose. A run costs model usage and is
not deterministic; its raw outputs are written once to `results.jsonl`.
Scoring reads that file (`python3 -m evals.run --system recorded --runs ...`),
is free, deterministic and can be repeated whenever the gold labels change.

Attempts that produced no answer (timeout, CLI error, refusal) go to
`errors.jsonl`. They are never scored as an empty answer: "the model found
nothing" and "the call failed" are different facts.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .run import PUBLIC_DATASET, dataset_name, is_private
from .schema import load_cases
from .systems import api, headless

ROOT = Path(__file__).resolve().parent


def run_dir(dataset: Path, model: str, arm: str, context: bool) -> Path:
    # Raw outputs quote the prompts, so outputs for private data stay private.
    base = ROOT / "private" / "runs" if is_private(dataset) else ROOT / "runs"
    name = "%s__%s%s" % (model, arm, "+context" if context else "")
    return base / ("%s__%s" % (name, dataset_name(dataset)))


def load_rows(path: Path) -> list:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.open(encoding="utf-8") if line.strip()]


def cmd_run(args) -> int:
    dataset = Path(args.dataset)
    cases = load_cases(dataset)
    if args.split:
        cases = [c for c in cases if c.split == args.split]
    if args.ids:
        # A fixed subset, for example the cases a second annotator has seen.
        wanted = set(args.ids.split(","))
        unknown = wanted - {c.id for c in cases}
        if unknown:
            raise SystemExit("unknown case ids: %s" % sorted(unknown))
        cases = [c for c in cases if c.id in wanted]
    if args.limit:
        cases = cases[:args.limit]
    context = {}
    if args.context:
        context = {row["id"]: row for row in load_rows(Path(args.context))}
        # The context arm is only meaningful on cases that have a context.
        cases = [c for c in cases if c.id in context]
    out = Path(args.out) if args.out else run_dir(dataset, args.model, args.arm, bool(args.context))
    out.mkdir(parents=True, exist_ok=True)
    results, errors = out / "results.jsonl", out / "errors.jsonl"
    done = {(r["id"], r["rep"]) for r in load_rows(results)}
    todo = [(c, rep) for rep in range(args.reps) for c in cases if (c.id, rep) not in done]
    print("%d calls to make (%d already stored) -> %s" % (len(todo), len(done), out))
    for n, (case, rep) in enumerate(todo, 1):
        if args.via == "api":
            answer = api.call(case.prompt, args.arm, args.model, args.effort, context.get(case.id), args.key_file)
        else:
            answer = headless.call(case.prompt, args.arm, args.model, args.effort, context.get(case.id))
        row = {"id": case.id, "rep": rep, "arm": args.arm, "model": args.model, **answer}
        target = results if answer["status"] == "ok" else errors
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print("%3d/%d %s rep %d: %s" % (n, len(todo), case.id, rep,
              "%d items, %.1fs" % (len(answer["items"]), answer["wall_s"]) if answer["status"] == "ok"
              else answer["status"]))
    return 0


def summarise(rows: list) -> dict:
    """Token and time totals of a run, split into the model under test and the
    side requests the CLI makes with other models."""
    def med(values):
        values = sorted(v for v in values if v is not None)
        return values[len(values) // 2] if values else None
    main = {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}
    side = {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}
    for row in rows:
        for model, usage in row.get("model_usage", {}).items():
            bucket = main if model == row["model"] else side
            for key in bucket:
                bucket[key] += usage.get(key, 0)
    return {"calls": len(rows), "model_under_test": main, "side_requests": side,
            "median_api_ms": med([r.get("api_ms") for r in rows]),
            "median_ttft_ms": med([r.get("ttft_ms") for r in rows]),
            "median_wall_s": med([r.get("wall_s") for r in rows]),
            "calls_with_cache_read": sum(1 for r in rows if r.get("usage", {}).get("cache_read_input_tokens", 0) > 0)}


def cmd_usage(args) -> int:
    rows = load_rows(Path(args.dir) / "results.jsonl")
    errors = load_rows(Path(args.dir) / "errors.jsonl")
    print(json.dumps({**summarise(rows), "errors": len(errors)}, indent=1))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run an LLM arm and store its raw outputs.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--arm", choices=sorted(headless.ARMS), required=True)
    r.add_argument("--model", required=True)
    r.add_argument("--effort", default="low")
    r.add_argument("--dataset", default=str(PUBLIC_DATASET))
    r.add_argument("--split", choices=("dev", "test"))
    r.add_argument("--limit", type=int)
    r.add_argument("--ids", help="comma-separated case ids to run")
    r.add_argument("--reps", type=int, default=1)
    r.add_argument("--context", help="JSONL with conversation context per case id")
    r.add_argument("--out")
    r.add_argument("--via", choices=("cli", "api"), default="cli",
                   help="cli = Claude Code headless under its login (no API credits); api = Anthropic API (billed)")
    r.add_argument("--key-file", help="KEY=VALUE file holding ANTHROPIC_API_KEY (api only)")
    u = sub.add_parser("usage")
    u.add_argument("dir")
    args = ap.parse_args(argv)
    return cmd_run(args) if args.cmd == "run" else cmd_usage(args)


if __name__ == "__main__":
    sys.exit(main())

# evals: how well does parse-prompt classify prompts?

A small harness that scores a system against hand-checked gold data and prints precision, recall and F1 per dimension. Offline, standard library only, deterministic.

Results: [REPORT.md](REPORT.md). Labelling rules: [LABELING.md](LABELING.md).

## Run it

```bash
python3 -m evals.run --system regex          # the regex classifier on the public gold set
python3 -m evals.run --system whole-prompt   # a trivial baseline, for scale
python3 -m evals.report                      # regenerate REPORT.md from evals/results/
python3 -m unittest discover -s evals/tests -t .
```

`--system regex` reproduces the public rows of the report on a clean clone. No API key, no network, no dependencies.

Other switches:

| Switch | Use |
|---|---|
| `--dataset PATH` | score another dataset in the same JSONL format |
| `--lib-path DIR` | score another checkout of `lib/` against the same gold data |
| `--threshold X` | match threshold for extraction (default 0.5) |
| `--check-baseline` | exit 1 when a score is below `evals/baseline.json` (the CI gate) |
| `--write-baseline` | accept the current scores as the new baseline |
| `--no-write` | print only |

## What is measured

- **Detection**: per prompt and dimension, did the system notice the dimension at all.
- **Extraction**: did it return the right items. A predicted span and a gold span match when their token F1 is at least 0.5, one-to-one inside each dimension.

A system that tags a whole paragraph with five dimensions detects well and extracts badly. Both numbers are reported so that this is visible.

## Files

| Path | What |
|---|---|
| `gold/cases.jsonl` | public gold set |
| `schema.py` | dataset format and linter (every span must be verbatim in its prompt) |
| `match.py` | token F1 and one-to-one span matching |
| `score.py` | precision / recall / F1, bootstrap intervals, subset scores |
| `systems/regex.py` | adapter over `lib/parser.py::classify` |
| `systems/trivial.py` | oracle, null and whole-prompt sanity systems |
| `run.py` | command line entry point and the regression gate |
| `report.py` | renders `REPORT.md` and the evaluation block in the project README |
| `agreement.py` | blind quote sheet for a second annotator, agreement numbers, veto list for adjudication |
| `segments.py` | second-annotator round on fixed segments: dimension codes per segment, kappa at segment level |
| `systems/headless.py`, `systems/api.py`, `llm.py`, `prompts/` | LLM arms through the Claude Code CLI or the API, stored runs |
| `compare.py` | stored runs and the regex on their common cases, label-bias check against a second annotator |
| `production.py` | production evidence from a local session store |
| `sample_private.py` | draw candidate prompts from your own prompt log |
| `leakcheck.py` | check that a public set shares no text with private prompts |
| `results/`, `baseline.json`, `runs/` | committed scores and raw LLM outputs |

## The gate

CI runs `python3 -m evals.run --system regex --check-baseline` on every pull request. It fails when the extraction micro-F1, the detection macro-F1 or any per-dimension F1 falls below the committed baseline. `evals/tests/test_harness.py::TestGate` proves that it can fail by removing a pattern table.

When a change improves the scores, run with `--write-baseline` and commit the new baseline together with the change.

## Checking the labels with a second annotator

Scores are only as good as the labels. Two formats, both blind:

```bash
# Round 1: free quotes per dimension. Measures categories and span choice together.
python3 -m evals.agreement sheet --dataset DATASET --n 20 --out sheet.md
python3 -m evals.agreement score --dataset DATASET --sheet sheet.md
python3 -m evals.agreement veto  --dataset DATASET --sheet sheet.md --out veto.md   # adjudication list

# Round 2: fixed segments, codes only. Measures categories alone, kappa per dimension at segment level.
python3 -m evals.segments sheet --dataset DATASET --n 20 --exclude-sheet sheet.md --out segments.md
python3 -m evals.segments score --dataset DATASET --sheet segments.md
```

No system should agree with the gold labels much more than a second human does. If one does, check the labels first.

## Measuring an LLM against the same gold data

```bash
python3 -m evals.llm run --arm thin --model claude-haiku-5-5 --reps 2      # stores raw outputs in evals/runs/
python3 -m evals.run --system recorded --runs evals/runs/claude-haiku-5-5__thin__public
python3 -m evals.llm usage evals/runs/claude-haiku-5-5__thin__public        # tokens and latency
```

```bash
python3 -m evals.llm run --arm thin --model claude-sonnet-5-5 --via api --key-file FILE --ids pub-002,pub-009   # billed
python3 -m evals.compare --name arms --dataset evals/gold/cases.jsonl --runs evals/runs/RUN_A evals/runs/RUN_B
```

By default the model is called through the Claude Code CLI in headless mode, so a run uses the CLI's login and needs no API key. `--via api` sends the same prompts through the Anthropic API instead and costs credits. `evals.compare` puts stored runs and the regex side by side on the cases all of them answered; scores from different subsets are never compared. Where a run was repeated (`--reps 2`), it reports the spread between the repetitions; a difference between two systems below that spread is noise.

`python3 -m evals.compare --preset public` regenerates the published LLM tables from the raw outputs in `evals/runs/`. No model is called, so this works on a clean clone and runs in CI. Arms: `full` (the whole skill text) or `thin` (one line per dimension), each with or without the regex output as candidates (`+hints`). Calls run from an empty directory without the user's settings, so personal hooks do not fire. Running costs usage and is not deterministic; scoring the stored outputs is free and repeatable.

## Production evidence

`python3 -m evals.production` reads a local session store and scores the analyses an agent really wrote, without calling a model. See the module docstring. It needs private data and is not part of CI.

## Adding a case

Append one JSON object per line to `gold/cases.jsonl`, following [LABELING.md](LABELING.md). The loader rejects the file if a span is not verbatim in its prompt, an id repeats or a dimension is unknown. Then:

```bash
python3 -m evals.run --system regex --write-baseline
python3 -m evals.report
```

## Building your own private set

The repository's hook logs every prompt to a local `routing.db`. That log is the raw material for an eval set that matches how you really write:

```bash
python3 -m evals.sample_private --db ~/.parse-prompt/data/routing.db --out candidates.jsonl
```

Label the candidates, keep them out of any public repository, and run `python3 -m evals.leakcheck` before publishing a rewritten version.

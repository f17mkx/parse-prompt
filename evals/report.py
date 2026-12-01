"""Render evals/REPORT.md from the result files in evals/results/.

    python3 -m evals.report

The report is generated, never edited by hand: every number in it traces back
to a result file, and every result file to one `python3 -m evals.run` command.
No timestamps or machine paths are written, so the same results always render
to the same bytes.
"""

from __future__ import annotations

import json
from pathlib import Path

from .schema import DIM_NAMES, DIMS

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
REPORT = ROOT / "REPORT.md"

# Systems under test first, harness sanity checks last.
SYSTEMS = ("regex", "whole-prompt", "null", "oracle")
DATASETS = ("public", "private")

SYSTEM_NOTES = {
    "regex": "the deterministic classifier in `lib/parser.py`",
    "whole-prompt": "sanity: the whole prompt as one item in every dimension",
    "null": "sanity: no output",
    "oracle": "sanity: the gold labels themselves",
}

METHOD = """\
## Method

- **Gold data.** Every case is a prompt plus the items a careful reader would
  extract, each item anchored to a verbatim span of the prompt and assigned to
  one of the eight dimensions. Rules: [LABELING.md](LABELING.md), version 2.
- **Two datasets.** `public` (`evals/gold/cases.jsonl`) ships with the repo and
  reproduces every public number. `private` is a sample of real typed prompts
  and is not published; only its aggregate scores appear here. Most public
  cases are rewritten twins of private cases: same language, register,
  structure and trigger wording, different topic and names.
- **Detection** asks, per prompt and dimension, whether the system noticed the
  dimension at all. **Extraction** asks whether it returned the right items:
  predicted and gold spans are matched one-to-one inside each dimension, and a
  pair counts when the token F1 of the two spans is at least the threshold
  (0.5 unless stated).
- **Intervals** are 95% bootstrap intervals over cases (2,000 resamples, fixed
  seed). Cases are the resampling unit because items inside one prompt are not
  independent.
"""

LIMITS = """\
## What these numbers cannot tell you

- **Small sets.** The intervals are wide. Differences of a few points between
  two systems are not evidence of anything.
- **One author.** All private prompts come from one person's workflow, in
  German and English. Another user's phrasing may hit the patterns better or
  worse.
- **Labels were drafted by a language model** following the written rulebook,
  and the one human check so far disagrees with them often (see "Second
  annotator"). Until the two label sets are adjudicated, every score here is
  agreement with one reading of the taxonomy, not with a settled truth.
- **The taxonomy itself is not reproducible in full.** Two annotators agree on
  what to do now, what is a question and what is parked for later. They do not
  agree on rejections, context, risks and implied followups. Scores on those
  four dimensions say little until the definitions are fixed.
- **The private sample is not traffic-weighted.** Prompts were drawn in equal
  shares from length and marker strata, and a part of them was selected by
  deferral wording. Recall on dimension 4.6 is therefore optimistic for the
  regex system, whose triggers are the same words.
- **Prompts longer than 1,200 characters and pasted logs were excluded.**
- **Verbatim matching.** A correct item that a system paraphrases instead of
  quoting counts as wrong. That is the product's own contract, but it means
  the score measures "quoted the right span", not "understood the prompt".
- **Dimensions 4.5 and 4.8 need inference** (what is risky, what follows from a
  stated fact). Their labels are the least certain in the set.
- **The public twins are easier to read than real prompts** wherever rewriting
  smoothed a rough passage. The gap between the public and the private row is
  the size of that effect.
"""


def load(system: str, dataset: str):
    path = RESULTS / ("%s__%s.json" % (system, dataset))
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def f(x) -> str:
    return "n/a" if x is None else "%.3f" % x


def ci(pair) -> str:
    return "[%.3f, %.3f]" % (pair[0], pair[1])


def headline_table(results) -> list:
    lines = ["| System | Dataset | Cases | Extraction micro-F1 | 95% CI | P | R | Detection macro-F1 | 95% CI |",
             "|---|---|---:|---:|---|---:|---:|---:|---|"]
    for system in SYSTEMS:
        for dataset in DATASETS:
            r = results.get((system, dataset))
            if not r:
                continue
            m = r["extraction"]["micro"]
            lines.append("| %s | %s | %d | **%s** | %s | %s | %s | **%s** | %s |" % (
                system, dataset, r["n_cases"], f(m["f1"]), ci(r["extraction"]["micro_f1_ci95"]),
                f(m["precision"]), f(m["recall"]), f(r["detection"]["macro_f1"]),
                ci(r["detection"]["macro_f1_ci95"])))
    return lines


def per_dim_table(r) -> list:
    stats = r["dataset"]["stats"]["per_dim"]
    lines = ["| Dimension | Gold items | Cases with / without | Extraction P | R | F1 | Detection P | R | F1 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for dim in DIMS:
        e, d, s = r["extraction"]["per_dim"][dim], r["detection"]["per_dim"][dim], stats[dim]
        lines.append("| %s %s | %d | %d / %d | %s | %s | %s | %s | %s | %s |" % (
            dim, DIM_NAMES[dim], s["items"], s["cases_with"], s["cases_without"],
            f(e["precision"]), f(e["recall"]), f(e["f1"]),
            f(d["precision"]), f(d["recall"]), f(d["f1"])))
    return lines


def dataset_table(results) -> list:
    lines = ["| Dataset | Cases | Items | No item at all | Languages | Shapes | Label source | Fingerprint |",
             "|---|---:|---:|---:|---|---|---|---|"]
    for dataset in DATASETS:
        r = next((results[k] for k in results if k[1] == dataset), None)
        if not r:
            continue
        s = r["dataset"]["stats"]

        def kv(d):
            return ", ".join("%s %d" % (k, v) for k, v in sorted(d.items()))
        lines.append("| %s | %d | %d | %d | %s | %s | %s | `%s` |" % (
            dataset, s["n_cases"], s["n_items"], s["cases_without_any_item"],
            kv(s["by_lang"]), kv(s["by_shape"]), kv(s["by_label_source"]), r["dataset"]["sha256"]))
    return lines


def sensitivity_table(results) -> list:
    lines = ["| System | Dataset | Threshold 0.3 | 0.5 (headline) | 0.7 (strict) |", "|---|---|---:|---:|---:|"]
    for system in SYSTEMS:
        for dataset in DATASETS:
            r = results.get((system, dataset))
            if r and system not in ("null", "oracle"):
                s = r["sensitivity_extraction_micro_f1"]
                lines.append("| %s | %s | %s | %s | %s |" % (system, dataset, f(s["0.3"]), f(s["0.5"]), f(s["0.7"])))
    return lines


def subset_table(r) -> list:
    lines = ["| Subset | Cases | Extraction micro-F1 | Detection macro-F1 |", "|---|---:|---:|---:|"]
    for name, row in sorted(r["subsets"].items()):
        lines.append("| %s | %d | %s | %s |" % (name, row["n_cases"], f(row["extraction_micro_f1"]),
                                                f(row["detection_macro_f1"])))
    return lines


def agreement_section() -> list:
    path = RESULTS / "agreement__private.json"
    if not path.exists():
        return []
    a = json.loads(path.read_text(encoding="utf-8"))
    it = a["item_level"]
    out = ["## Second annotator", "",
           "%d private cases were labelled a second time, blind, by %s. "
           "The second label set is scored against the first with the same matcher as every system. "
           "The numbers in this section were measured against the labels of rulebook version 1 and are kept as "
           "measured: four cases were relabelled afterwards (rulebook version 2), and recomputing agreement "
           "against labels changed in the light of the second annotation would flatter it."
           % (a["n_cases"], a["second_annotator"]), "",
           "**Item-level agreement: F1 %s** (precision %s, recall %s). "
           "This is the ceiling: a system cannot be expected to agree with the gold labels "
           "more than a second human does." % (f(it["f1"]), f(it["precision"]), f(it["recall"])), "",
           "| Dimension | Kappa (present in prompt) | Same yes/no | First: items / prompts | Second: items / prompts | Item F1 |",
           "|---|---:|---:|---:|---:|---:|"]
    for dim in DIMS:
        r = a["per_dim"][dim]
        out.append("| %s %s | %s | %d%% | %d / %d | %d / %d | %s |" % (
            dim, DIM_NAMES[dim], f(r["kappa"]), round(100 * r["raw_agreement"]),
            r["first_items"], r["first_prompts"], r["second_items"], r["second_prompts"], f(r["item_f1"])))
    out += ["", "Kappa is 0 for 4.1 although both annotators mark it in almost every prompt: "
                "with no variation left, kappa has nothing to measure. Read the yes/no column there.", "",
            "The same two label sets under coarser category schemes:", "",
            "| Scheme | Precision | Recall | F1 |", "|---|---:|---:|---:|"]
    for row in a["schemes"]:
        out.append("| %s | %s | %s | %s |" % (row["scheme"], f(row["precision"]), f(row["recall"]), f(row["f1"])))
    out += ["", "Reading: ignoring the dimension lifts agreement only to about 0.65, so the two annotators "
                "often differ on what counts as an item at all. The first marks every path and identifier as an "
                "item and splits bullets into clauses; the second marks no references and quotes whole bullets. "
                "Restricted to three buckets the agreement is about as high as span choice allows. On the "
                "remaining dimensions the label sets hardly overlap: 4.4 was read as references by one annotator "
                "and as background statements by the other, and 4.5 and 4.8 were not used by the second annotator.", ""]
    return out


def segments_section() -> list:
    path = RESULTS / "agreement_segments__private.json"
    if not path.exists():
        return []
    a = json.loads(path.read_text(encoding="utf-8"))
    lp = a["label_pairs"]
    out = ["## Second annotator, round two (fixed segments)", "",
           "%d further private cases, cut into %d segments by a mechanical rule. The second annotator, %s, wrote "
           "dimension codes per segment; the first annotator's side is the gold items projected onto the same "
           "segments. Measured against the labels as committed before the round." % (
               a["n_cases"], a["n_segments"], a["second_annotator"]), "",
           "**Agreement on (segment, dimension) labels: F1 %s** (precision %s, recall %s). Identical label set on "
           "%d%% of the segments." % (f(lp["f1"]), f(lp["precision"]), f(lp["recall"]),
                                      round(100 * a["exact_set_match"])), "",
           "| Dimension | Kappa (segment level) | Same yes/no | First annotator | Second annotator | Both |",
           "|---|---:|---:|---:|---:|---:|"]
    for dim in DIMS:
        d = a["per_dim"][dim]
        out.append("| %s %s | %s | %d%% | %d | %d | %d |" % (dim, DIM_NAMES[dim], f(d["kappa"]),
                                                            round(100 * d["raw_agreement"]), d["first"], d["second"], d["both"]))
    out += ["",
            "Reading: with fixed segments and a one-line definition per code, questions, future work, references "
            "and requirements reach moderate to substantial agreement (kappa 0.5 to 0.7). Rejections, risks and "
            "tentative ideas do not replicate (kappa around 0): the second annotator marks risk and tentative three "
            "to five times as often as the first. Scores on those three dimensions measure agreement with one "
            "annotator's reading, whatever the system.", ""]
    return out


COMPARISONS = (
    ("arms", "public", "Four arms on Haiku, public twins of the double-annotated cases"),
    ("arms", "private", "Four arms on Haiku, the double-annotated private cases"),
    ("context", "private", "With and without the conversation context, thin arm"),
    ("models", "public", "Three model sizes, thin arm"),
)


def llm_section() -> list:
    files = [(n, d, title, RESULTS / ("compare_%s__%s.json" % (n, d))) for n, d, title in COMPARISONS]
    files = [x for x in files if x[3].exists()]
    if not files:
        return []
    out = ["## LLM systems", "",
           "An LLM gets the prompt and a spec and returns items in a fixed schema. Arms: `full` is the whole skill "
           "text, `thin` one line per dimension; `+hints` adds the regex output as candidates; `+context` adds the "
           "last assistant message and the user's previous prompts. Every table compares all systems on exactly the "
           "same cases and shows the first run. Where a second run exists, the run-to-run spread is given below "
           "the table; a difference between two systems that is smaller than that spread is not a difference. "
           "Reproduce the public tables from the committed raw outputs with `python3 -m evals.compare --preset public`.", ""]
    for name, dataset, title, path in files:
        c = json.loads(path.read_text(encoding="utf-8"))
        sources = ", ".join("%s %d" % (k, v) for k, v in sorted(c["label_sources"].items()))
        out += ["### %s" % title, "",
                "%d cases, %d gold items (%s set; labels: %s)." % (c["n_cases"], c["n_gold_items"], dataset, sources), "",
                "| System | Extraction P | R | F1 | 95% CI | Detection macro-F1 | Items returned | Not verbatim | Output tokens per call | Median latency | List price per 1,000 prompts |",
                "|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|"]
        for label, sysres in c["systems"].items():
            e, u = sysres["extraction"], c["usage"].get(label, {})
            out.append("| %s | %s | %s | **%s** | %s | %s | %d | %d | %s | %s | %s |" % (
                label.replace("__", " / "), f(e["precision"]), f(e["recall"]), f(e["f1"]), ci(e["f1_ci95"]),
                f(sysres["detection_macro_f1"]), sysres["predicted_items"], sysres["non_verbatim_items"],
                u.get("output_tokens_per_call", "-"),
                ("%.1f s (%s)" % (u["median_latency_ms"] / 1000, u["via"])) if u.get("median_latency_ms") else "-",
                ("%.2f USD" % u["list_price_usd_per_1000_prompts"]) if "list_price_usd_per_1000_prompts" in u else "-"))
        out.append("")
        reps = {label: r for label, r in c.get("repetitions", {}).items() if r["n_reps"] >= 2}
        if reps:
            out += ["Run-to-run variation (the same calls made again):", "",
                    "| System | Extraction F1 per run | Mean | Spread | Detection recall per run | Spread |",
                    "|---|---|---:|---:|---|---:|"]
            for label, r in reps.items():
                out.append("| %s | %s | %s | %s | %s | %s |" % (
                    label.replace("__", " / "), ", ".join(f(x) for x in r["extraction_f1"]),
                    f(r["extraction_f1_mean"]), f(r["extraction_f1_spread"]),
                    ", ".join(f(x) for x in r["detection_recall"]), f(r["detection_recall_spread"])))
            out.append("")
        if c.get("decision_rule"):
            out += ["Decision rule, fixed before the runs: a combination of regex and LLM is adopted when it raises "
                    "extraction F1 or the capture rate (detection recall) by more than the run-to-run spread.", "",
                    "| Combination | Metric | Without | With | Gain | Run-to-run spread | Verdict |",
                    "|---|---|---:|---:|---:|---:|---|"]
            for d in c["decision_rule"]:
                verdict = "exceeds the spread" if d["exceeds_spread"] else "within noise"
                if d.get("flags_per_run") is not None:
                    verdict += " (%.1f flags per run, %d%% of them right)" % (
                        d["flags_per_run"], round(100 * (d["share_of_flags_that_are_right"] or 0)))
                out.append("| %s | %s | %s | %s | %+.3f | %s | %s |" % (
                    d["combination"], d["metric"], f(d["without"]), f(d["with"]), d["gain"],
                    f(d["run_to_run_spread"]), verdict))
            out += ["", "The guard rows pass almost by construction: a guard can only add detections, and the rule "
                        "was fixed without a cost term. The share of flags that are right is the other half of the "
                        "picture; it is given in the verdict column and, per dimension, below.", ""]
        cached = [(label, u) for label, u in c["usage"].items()
                  if u.get("list_price_usd_per_1000_prompts_without_caching") and u.get("cached_share_of_input", 0) > 0]
        if cached:
            out += ["Effect of caching the spec, from the recorded tokens: " + "; ".join(
                "%s reads %d%% of its input from cache, %.2f USD per 1,000 prompts instead of %.2f" % (
                    label.replace("__", " / "), round(100 * u["cached_share_of_input"]),
                    u["list_price_usd_per_1000_prompts"], u["list_price_usd_per_1000_prompts_without_caching"])
                for label, u in cached) + ".", ""]
        if c.get("regex_as_guard"):
            out += ["The regex as a guard behind the LLM (a flag when the regex sees a dimension for which the LLM "
                    "returned nothing), counted per case and dimension:", "",
                    "| LLM arm | Dimension present | Missed by the LLM | Misses the guard catches | False alarms | Detection recall | With guard |",
                    "|---|---:|---:|---:|---:|---:|---:|"]
            for label, g in c["regex_as_guard"].items():
                out.append("| %s | %d | %d | %d | %d | %s | %s |" % (
                    label.replace("__", " / "), g["dimension_present"], g["missed_by_llm"], g["misses_caught_by_guard"],
                    g["false_alarms"], f(g["detection_recall"]), f(g["detection_recall_with_guard"])))
            out.append("")
            label, g = next(iter(c["regex_as_guard"].items()))
            parts = ["%s: %d missed, %d caught, %d false alarms" % (dim, d["missed"], d["caught"], d["false_alarms"])
                     for dim, d in g.get("per_dim", {}).items() if d["missed"] or d["false_alarms"]]
            if parts:
                out += ["By dimension for %s: %s." % (label.replace("__", " / "), "; ".join(parts)), ""]
        if "on_verified_cases" in c:
            v = c["on_verified_cases"]
            out += ["On the %d cases whose labels were adjudicated with the second annotator: " % v["n_cases"]
                    + "; ".join("%s %s" % (label.replace("__", " / "), f(r["extraction"]["f1"]))
                                for label, r in v["systems"].items()) + ".", ""]
        if c.get("against_second_annotator"):
            a = c["against_second_annotator"]
            first = next(iter(a.values()))
            out += ["Label-bias check on %d cases (%d segments) of the second round. Each system is scored twice at "
                    "segment level: against the gold labels and against the second annotator's own codes. The two "
                    "annotators agree with each other at %s." % (first["n_cases"], first["n_segments"],
                                                                 f(first["gold_vs_second_annotator_f1"])), "",
                    "| System | Agreement with gold | Agreement with the second annotator |", "|---|---:|---:|"]
            for label, r in a.items():
                out.append("| %s | %s | %s |" % (label.replace("__", " / "), f(r["vs_gold_f1"]), f(r["vs_second_annotator_f1"])))
            out.append("")
    out += ["Latency is not comparable between the two transports: `cli` is the Claude Code command line (two "
            "requests per call and process start-up), `api` a single request. The price column expresses the "
            "recorded tokens of the model under test at list prices of 2026-11-03; CLI runs were not billed.", ""]
    return out


def production_section() -> list:
    path = RESULTS / "production__private.json"
    if not path.exists():
        return []
    r = json.loads(path.read_text(encoding="utf-8"))
    same = r["regex_on_the_same_cases"]
    v = r["verbatim"]
    writers = ", ".join("%s (%d)" % (m, n) for m, n in r["written_by"].items())
    out = ["## What the agent wrote in production", "",
           "For %d of the %d private cases, the prompt analysis that the in-chat agent wrote in the very turn of the "
           "prompt could be recovered from the local session store. This is the real output of the LLM layer, with the "
           "whole conversation in view. Written by: %s." % (r["coverage"]["scored"],
                                                          r["coverage"]["scored"] + r["coverage"]["missing"], writers), "",
           "| Dimension | Present in gold (cases) | Registered by the analysis (recall) | Regex, same cases (recall) | Analysis precision |",
           "|---|---:|---:|---:|---:|"]
    for dim in DIMS:
        d = r["detection"]["per_dim"][dim]
        out.append("| %s %s | %d | %s | %s | %s |" % (dim, DIM_NAMES[dim], d["tp"] + d["fn"], f(d["recall"]),
                                                    f(same["detection_recall"][dim]), f(d["precision"])))
    out += ["",
            "How to read it:", "",
            "- **Recall is the meaningful column.** It says whether the analysis registered the dimension at all "
            "when the prompt contained it. Precision is low for 4.3, 4.5 and 4.7 by construction: those sections of "
            "an analysis hold the agent's own decisions and risks, not only what the user wrote.",
            "- **%d of %d items (%d%%) are not verbatim quotes** of the prompt, although the skill asks for verbatim "
            "quotes. Extraction micro-F1 is therefore %s (regex on the same cases: %s) and says more about quoting "
            "discipline than about understanding." % (v["violations"], v["predicted_items"],
                                                    round(100 * v["violation_rate"]), f(r["extraction"]["micro"]["f1"]),
                                                    f(same["extraction_micro_f1"])),
            "- **Small numbers.** Several dimensions occur in about ten of these cases. A dimension that is not "
            "registered in the analysis file may still have been written to a backlog directly; this table only "
            "looks at the analysis.",
            "- The analyses are free-form files. Sections are mapped to dimensions by their headings and by the "
            "dimension column of the routing table where one exists.", ""]
    g = r.get("regex_as_guard")
    if g:
        flags = g["misses_caught_by_guard"] + g["false_alarms"]
        out += ["**The regex as a guard behind these analyses.** A flag is raised when the regex sees a dimension "
                "in the prompt that the analysis does not register. Detection recall would rise from %s to %s, "
                "with %d flags of which %d are right." % (f(g["detection_recall"]), f(g["detection_recall_with_guard"]),
                                                          flags, g["misses_caught_by_guard"]), "",
                "| Dimension | Present | Missing from the analysis | Guard would catch | False alarms |",
                "|---|---:|---:|---:|---:|"]
        for dim in DIMS:
            d = g["per_dim"][dim]
            out.append("| %s %s | %d | %d | %d | %d |" % (dim, DIM_NAMES[dim], d["present"], d["missed"],
                                                         d["caught"], d["false_alarms"]))
        out += ["", "The gain sits in one place: deferred ideas (4.6), the dimension this project exists for. "
                    "The cases with deferrals were partly selected by the same wording the regex looks for, so the "
                    "catch rate there is optimistic.", ""]
    counts_path = RESULTS / "production_counts.json"
    if counts_path.exists():
        c = json.loads(counts_path.read_text(encoding="utf-8"))
        cc, rt = c["classifier_calls"], c.get("routing")
        out += ["Two usage counts from the same stores:", "",
                "- The agent called the regex classifier in **%d of %d** written analyses (%.1f%%), although the skill "
                "tells it to. In practice the LLM classifies on its own." % (
                    cc["calls_to_classify"], cc["analyses_written"],
                    100 * cc["calls_to_classify"] / max(1, cc["analyses_written"]))]
        if rt:
            out += ["- Capability routing (removed feature): of %d recorded uses on typed prompts, %d were the parser "
                    "itself, which runs on every prompt. %d real uses remain, %d of them matched the recommendation. "
                    "Too few for a rate." % (rt["with_a_recorded_use"], rt["use_is_the_parser_itself"],
                                             rt["real_uses"], rt["real_uses_matching_the_recommendation"])]
        out.append("")
    return out


def render() -> str:
    results = {}
    for system in SYSTEMS:
        for dataset in DATASETS:
            r = load(system, dataset)
            if r:
                results[(system, dataset)] = r
    if not results:
        raise SystemExit("no result files in %s - run `python3 -m evals.run` first" % RESULTS)

    out = ["# parse-prompt evaluation report", "",
           "Generated by `python3 -m evals.report` from the files in `evals/results/`. Do not edit by hand.", "",
           "## Headline", ""]
    out += headline_table(results)
    out += ["", "Systems:", ""]
    out += ["- `%s`: %s" % (s, SYSTEM_NOTES[s]) for s in SYSTEMS if any(k[0] == s for k in results)]
    out += ["", "Reproduce the public rows with `python3 -m evals.run --system <system>`. "
                "The private rows need the private dataset and are reproducible only in the development repository.", ""]

    for dataset in DATASETS:
        r = results.get(("regex", dataset))
        if r:
            out += ["## regex, per dimension (%s set)" % dataset, ""] + per_dim_table(r) + [""]

    out += llm_section()
    out += agreement_section()
    out += segments_section()
    out += production_section()
    out += ["## Datasets", ""] + dataset_table(results) + [""]
    out += ["## Sensitivity to the match threshold", "",
            "Extraction micro-F1 when a predicted span must overlap the gold span more or less strictly. "
            "At 0.5 a prediction up to three times as long as the gold item still matches; at 0.7 it must be "
            "less than twice as long. The drop from 0.5 to 0.7 is the share of hits that are whole sentences "
            "returned for a part of them.", ""]
    out += sensitivity_table(results) + [""]

    for dataset in DATASETS:
        r = results.get(("regex", dataset))
        if r:
            out += ["## regex by subset (%s set)" % dataset, ""] + subset_table(r) + [""]

    out += ["## Other measurements", "",
            "| System | Dataset | Non-verbatim predictions | 4.7 scope accuracy (matched items) |", "|---|---|---:|---:|"]
    for dataset in DATASETS:
        r = results.get(("regex", dataset))
        if r:
            v, sc = r["verbatim"], r["scope_4_7"]
            out.append("| regex | %s | %d of %d | %s (%d of %d) |" % (
                dataset, v["violations"], v["predicted_items"], f(sc["accuracy"]), sc["correct"], sc["scored"]))
    out += ["", METHOD, LIMITS]
    return "\n".join(out).rstrip() + "\n"


README = ROOT.parent / "README.md"
README_START = "<!-- evals:start (generated by `python3 -m evals.report`, do not edit by hand) -->"
README_END = "<!-- evals:end -->"


def _load(name: str):
    path = RESULTS / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def readme_block() -> str:
    """The numbers quoted in the project README, rendered from the same result
    files as this report. Generated so that the README cannot drift from the
    measurement; CI fails when the committed README differs from this output."""
    lines = [README_START, ""]
    rx_pub, rx_prv = load("regex", "public"), load("regex", "private")
    wp_pub = load("whole-prompt", "public")
    lines += ["| System, full gold sets | Cases | Extraction F1 | Detection F1 |", "|---|---:|---:|---:|"]
    if rx_pub:
        lines.append("| Regex classifier (`lib/parser.py`), public set | %d | **%s** | %s |" % (
            rx_pub["n_cases"], f(rx_pub["extraction"]["micro"]["f1"]), f(rx_pub["detection"]["macro_f1"])))
    if rx_prv:
        lines.append("| Regex classifier, real prompts (private set) | %d | **%s** | %s |" % (
            rx_prv["n_cases"], f(rx_prv["extraction"]["micro"]["f1"]), f(rx_prv["detection"]["macro_f1"])))
    if wp_pub:
        lines.append("| Trivial baseline: the whole prompt in every dimension, public set | %d | %s | %s |" % (
            wp_pub["n_cases"], f(wp_pub["extraction"]["micro"]["f1"]), f(wp_pub["detection"]["macro_f1"])))
    lines.append("")

    arms = _load("compare_arms__public.json")
    if arms:
        reps = arms.get("repetitions", {})
        n_reps = min([r["n_reps"] for r in reps.values()] or [1])
        how = "mean of %d runs" % n_reps if n_reps >= 2 else "one run"
        lines += ["| System, the %d public cases every LLM arm was run on | Extraction F1 (%s) | List price per 1,000 prompts |"
                  % (arms["n_cases"], how), "|---|---:|---:|"]
        lines.append("| Regex classifier | %s | free |" % f(arms["systems"]["regex"]["extraction"]["f1"]))
        names = {"thin": "one line per dimension", "thin+hints": "one line per dimension + regex candidates",
                 "full": "full skill text", "full+hints": "full skill text + regex candidates"}
        by_arm = {label.split("__")[-1]: label for label in arms["systems"]}
        for arm in names:
            if arm not in by_arm:
                continue
            label = by_arm[arm]
            sysres = arms["systems"][label]
            r, u = reps.get(label, {}), arms["usage"].get(label, {})
            score = r["extraction_f1_mean"] if r.get("n_reps", 0) >= 2 else sysres["extraction"]["f1"]
            lines.append("| Claude Haiku 5.5, %s | %s | %s |" % (
                names[arm], f(score),
                ("%.2f USD" % u["list_price_usd_per_1000_prompts"]) if "list_price_usd_per_1000_prompts" in u else "-"))
        lines.append("")

    prv = _load("compare_arms__private.json")
    if prv and prv.get("against_second_annotator"):
        a = prv["against_second_annotator"]
        thin = next((v for k, v in a.items() if k.endswith("__thin")), None)
        if thin:
            lines += ["| Agreement with an independent human annotator (%d real prompts, %d segments) | F1 |"
                      % (thin["n_cases"], thin["n_segments"]), "|---|---:|",
                      "| Regex classifier | %s |" % f(a["regex"]["vs_second_annotator_f1"]),
                      "| Claude Haiku 5.5, one line per dimension | %s |" % f(thin["vs_second_annotator_f1"]),
                      "| The first annotator (whose labels are the gold set) | %s |" % f(thin["gold_vs_second_annotator_f1"]),
                      ""]
    lines.append(README_END)
    return "\n".join(lines)


def write_readme() -> bool:
    """Replace the block between the markers. Returns False when the README has
    no markers (then nothing is touched)."""
    if not README.exists():
        return False
    text = README.read_text(encoding="utf-8")
    if README_START not in text or README_END not in text:
        return False
    head, rest = text.split(README_START, 1)
    tail = rest.split(README_END, 1)[1]
    README.write_text(head + readme_block() + tail, encoding="utf-8")
    return True


def main() -> None:
    REPORT.write_text(render(), encoding="utf-8")
    print("wrote %s" % REPORT)
    if write_readme():
        print("updated the evaluation block in %s" % README)


if __name__ == "__main__":
    main()

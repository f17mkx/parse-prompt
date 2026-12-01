"""Tests for the eval harness itself: matcher, scorer, loader, adapter.

An eval that is wrong produces confident numbers that point the wrong way, so
the scorer gets the same treatment as product code. Each test pins one property
a reader of the report relies on.

Run: python3 -m unittest discover -s evals/tests -t .
"""

import json
import tempfile
import unittest
from pathlib import Path

from evals.match import is_verbatim, match_spans, token_f1, tokens
from evals.schema import Case, DatasetError, Item, load_cases
from evals.score import bootstrap_ci, evaluate, extraction_micro_f1, score_case
from evals.systems import regex, trivial


def case(prompt, items, cid="c1", **kw):
    return Case(id=cid, prompt=prompt, items=[Item(*i) for i in items],
                lang=kw.get("lang", "en"), shape=kw.get("shape", "prose"),
                label_source=kw.get("label_source", "model-drafted"), split="dev")


class TestMatch(unittest.TestCase):
    def test_tokens_keep_paren_question_marker(self):
        self.assertEqual(tokens("Ship it (?) now"), ["ship", "it", "(?)", "now"])

    def test_token_f1_ignores_case_punctuation_whitespace(self):
        self.assertEqual(token_f1("Fix the  login-bug!", "fix the login bug"), 1.0)

    def test_token_f1_disjoint_and_empty(self):
        self.assertEqual(token_f1("alpha beta", "gamma delta"), 0.0)
        self.assertEqual(token_f1("", "gamma"), 0.0)

    def test_overlong_span_does_not_match(self):
        # A whole paragraph "contains" the gold item but is not the same item.
        gold = "fix the login bug"
        paragraph = ("we could add a dark theme later and rework the settings page "
                     "and by the way also fix the login bug when you get to it")
        self.assertLess(token_f1(paragraph, gold), 0.5)
        self.assertEqual(match_spans([paragraph], [gold]), [])

    def test_threshold_boundary_is_three_times_the_gold_length(self):
        # Documented property of the 0.5 rule, not an accident: with full
        # recall, a predicted span matches until it is 3x as long as the gold
        # item. A two-item sentence returned whole therefore still matches each
        # half at 0.5 and stops matching at the stricter 0.7. The report shows
        # both thresholds for exactly this reason.
        sentence = "we could add a dark theme later, also fix the login bug"
        self.assertEqual(len(match_spans([sentence], ["fix the login bug"], 0.5)), 1)
        self.assertEqual(len(match_spans([sentence], ["fix the login bug"], 0.7)), 0)

    def test_matching_is_one_to_one(self):
        # One prediction must not collect two gold items, and two near-identical
        # predictions must not both hit the same gold item.
        pairs = match_spans(["fix the login bug"], ["fix the login bug", "fix the login bug now"])
        self.assertEqual(len(pairs), 1)
        pairs = match_spans(["fix the login bug", "fix login bug"], ["fix the login bug"])
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0][0], 0)  # the exact one wins

    def test_matching_is_deterministic_on_ties(self):
        a = match_spans(["add tests", "add tests"], ["add tests", "add tests"])
        self.assertEqual([(i, j) for i, j, _ in a], [(0, 0), (1, 1)])

    def test_is_verbatim(self):
        self.assertTrue(is_verbatim("Please  FIX the\nbug", "fix the bug"))
        self.assertFalse(is_verbatim("Please fix the bug", "repair the bug"))


class TestScore(unittest.TestCase):
    def setUp(self):
        self.cases = [
            # Long enough that neither gold item covers a third of the prompt:
            # below that share a whole-prompt span stops matching at 0.5.
            case("we could add a dark theme later, maybe with a toggle somewhere in the "
                 "settings page for people who prefer it, and separately please also fix the login bug",
                 [("4.6", "we could add a dark theme later"), ("4.1", "fix the login bug")], "a"),
            case("is the deploy done?", [("4.2", "is the deploy done?")], "b"),
            case("ok", [], "c"),
        ]

    def test_oracle_scores_one(self):
        res = evaluate(self.cases, {c.id: trivial.oracle(c) for c in self.cases})
        self.assertEqual(res["extraction"]["micro"]["f1"], 1.0)
        self.assertEqual(res["detection"]["macro_f1"], 1.0)

    def test_null_scores_zero(self):
        res = evaluate(self.cases, {c.id: trivial.null(c) for c in self.cases})
        self.assertEqual(res["extraction"]["micro"]["f1"], 0.0)
        self.assertEqual(res["detection"]["macro_f1"], 0.0)

    def test_whole_prompt_detects_but_does_not_extract(self):
        # The free lunch a lazy system gets: full detection recall, poor
        # precision, and extraction credit only where the prompt IS the item.
        res = evaluate(self.cases, {c.id: trivial.whole_prompt(c) for c in self.cases})
        self.assertEqual(res["detection"]["per_dim"]["4.1"]["recall"], 1.0)
        self.assertLess(res["detection"]["per_dim"]["4.1"]["precision"], 1.0)
        self.assertEqual(res["extraction"]["per_dim"]["4.1"]["tp"], 0)
        self.assertEqual(res["extraction"]["per_dim"]["4.2"]["tp"], 1)

    def test_counts_on_a_known_example(self):
        c = self.cases[0]
        pred = [{"dim": "4.1", "span": "fix the login bug"},        # hit
                {"dim": "4.1", "span": "also something invented"},  # false positive
                {"dim": "4.3", "span": "dark theme"}]               # wrong dimension
        row = score_case(c, pred, 0.5)
        self.assertEqual(row["ext"]["4.1"], [1, 1, 0])
        self.assertEqual(row["ext"]["4.6"], [0, 0, 1])
        self.assertEqual(row["ext"]["4.3"], [0, 1, 0])
        self.assertEqual(row["verbatim"], [1, 3])  # one prediction is not in the prompt

    def test_under_segmentation_is_penalised(self):
        c = case("fix the header and then also repair the footer of the page",
                 [("4.1", "fix the header"), ("4.1", "repair the footer of the page")])
        row = score_case(c, [{"dim": "4.1", "span": c.prompt}], 0.5)
        tp, fp, fn = row["ext"]["4.1"]
        self.assertLessEqual(tp, 1)
        self.assertGreaterEqual(fn, 1)

    def test_scope_accuracy_only_on_matched_tentative_items(self):
        c = case("maybe cache it (?)", [("4.7", "maybe cache it (?)", "small")])
        res = evaluate([c], {"c1": [{"dim": "4.7", "span": "maybe cache it (?)", "scope": "large"}]})
        self.assertEqual(res["scope_4_7"], {"correct": 0, "scored": 1, "accuracy": 0.0})

    def test_bootstrap_is_seeded(self):
        rows = [score_case(c, trivial.whole_prompt(c), 0.5) for c in self.cases]
        self.assertEqual(bootstrap_ci(rows, extraction_micro_f1), bootstrap_ci(rows, extraction_micro_f1))

    def test_subsets_report_verified_cases_separately(self):
        cases = [case("fix a", [("4.1", "fix a")], "v", label_source="human-verified"),
                 case("fix b", [("4.1", "fix b")], "m")]
        res = evaluate(cases, {"v": trivial.oracle(cases[0]), "m": []})
        self.assertEqual(res["subsets"]["label_source=human-verified"]["extraction_micro_f1"], 1.0)
        self.assertEqual(res["subsets"]["label_source=model-drafted"]["extraction_micro_f1"], 0.0)

    def test_per_case_rows_can_be_suppressed(self):
        res = evaluate(self.cases, {}, per_case=False)
        self.assertNotIn("per_case", res)


class TestSchema(unittest.TestCase):
    def _write(self, rows):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8")
        for row in rows:
            tmp.write(json.dumps(row) + "\n")
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink)
        return tmp.name

    def _row(self, **kw):
        row = {"id": "x1", "lang": "en", "shape": "prose", "tags": [], "prompt": "fix the\nlogin bug",
               "items": [{"dim": "4.1", "span": "fix the login bug"}],
               "label_source": "model-drafted", "split": "dev"}
        row.update(kw)
        return row

    def test_valid_case_loads_and_span_may_cross_a_line_break(self):
        cases = load_cases(self._write([self._row()]))
        self.assertEqual(cases[0].items[0].dim, "4.1")

    def test_paraphrased_span_is_rejected(self):
        bad = self._row(items=[{"dim": "4.1", "span": "repair the login bug"}])
        with self.assertRaisesRegex(DatasetError, "not verbatim"):
            load_cases(self._write([bad]))

    def test_all_problems_are_reported_at_once(self):
        rows = [self._row(), self._row(items=[{"dim": "9.9", "span": "fix"}], lang="fr")]
        with self.assertRaises(DatasetError) as ctx:
            load_cases(self._write(rows))
        msg = str(ctx.exception)
        self.assertIn("duplicate id", msg)
        self.assertIn("unknown dimension", msg)
        self.assertIn("lang must be", msg)

    def test_scope_only_on_tentative(self):
        bad = self._row(items=[{"dim": "4.1", "span": "fix the login bug", "scope": "small"}])
        with self.assertRaisesRegex(DatasetError, "scope"):
            load_cases(self._write([bad]))


class TestRegexAdapter(unittest.TestCase):
    def test_adapter_calls_the_real_classifier(self):
        items = regex.predict("we could add a dark theme later, also fix the login bug")
        self.assertIn("4.6", {i["dim"] for i in items})

    def test_context_refs_become_one_item_each(self):
        items = regex.predict("please compare docs/setup.md with https://example.org/guide")
        refs = [i["span"] for i in items if i["dim"] == "4.4"]
        self.assertIn("docs/setup.md", refs)
        self.assertTrue(any(r.startswith("https://example.org") for r in refs))

    def test_predictions_are_verbatim(self):
        prompt = "- rename the table\n- maybe add an index (?)"
        for item in regex.predict(prompt):
            self.assertTrue(is_verbatim(prompt, item["span"]), item)


class TestGate(unittest.TestCase):
    """The regression gate, exercised against the real gold set and the real lib."""

    def test_committed_baseline_reproduces(self):
        # The numbers in the repository must be the numbers the code produces.
        from evals import run
        result = run.run("regex", run.PUBLIC_DATASET)
        self.assertEqual(run.check_baseline("regex@public", result, run.BASELINE), [])

    def test_gate_fails_on_a_broken_classifier(self):
        # Proof that the gate can fail: remove the deferral patterns, the way a
        # careless refactor would, and the 4.6 scores must trip it.
        from evals import run
        patterns = regex.load_parser().D.TRIGGER_PATTERNS_4_6
        saved = dict(patterns)
        patterns.clear()
        try:
            result = run.run("regex", run.PUBLIC_DATASET)
            regressions = run.check_baseline("regex@public", result, run.BASELINE)
        finally:
            patterns.update(saved)
        self.assertTrue(any("4.6" in r for r in regressions), regressions)

    def test_gate_reports_a_missing_baseline_entry(self):
        from evals import run
        result = run.run("null", run.PUBLIC_DATASET)
        self.assertIn("no baseline entry", run.check_baseline("null@public", result, run.BASELINE)[0])


class TestAgreement(unittest.TestCase):
    """The second-annotator numbers are quoted as the ceiling for every system,
    so the sheet parser and the coarse schemes are pinned like the scorer."""

    def _sheet(self, body):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        tmp.write(body)
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink)
        return Path(tmp.name)

    def test_sheet_roundtrip_with_scope_and_duplicate_quote(self):
        from evals.agreement import read_sheet, write_sheet
        c = case("maybe cache it (?) and fix the login bug", [], "s1")
        path = self._sheet("")
        write_sheet([c], path)
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("4.9", text)
        text = text.replace("4.1 Requirements: ", "4.1 Requirements: fix the login bug || fix the login bug")
        text = text.replace("4.7 Tentative: ", "4.7 Tentative: maybe cache it (?) @small")
        path.write_text(text, encoding="utf-8")
        items = read_sheet(path)["s1"]
        # The prompt inside the code fence must not be parsed as labels, the
        # duplicated quote counts once, and the scope tag is split off.
        self.assertEqual(items, [{"dim": "4.1", "span": "fix the login bug"},
                                 {"dim": "4.7", "span": "maybe cache it (?)", "scope": "small"}])

    def test_coarse_scheme_merges_later_and_maybe(self):
        from evals.agreement import SCHEMES, under_scheme
        c = case("maybe add a cache later", [("4.6", "maybe add a cache later")], "k1")
        second = {"k1": [{"dim": "4.7", "span": "maybe add a cache later"}]}
        full = dict(SCHEMES)["all eight dimensions"]
        park = dict(SCHEMES)["do now / question / park (4.1, 4.2, 4.6+4.7)"]
        f1 = lambda m: evaluate(*under_scheme([c], second, m), per_case=False)["extraction"]["micro"]["f1"]
        self.assertEqual(f1(full), 0.0)   # 4.6 vs 4.7: a disagreement in the full scheme
        self.assertEqual(f1(park), 1.0)   # the same item once both mean "park it"

    def test_kappa_is_zero_without_variation(self):
        # Documents why the report prints raw agreement next to kappa.
        from evals.agreement import cohen_kappa
        self.assertEqual(cohen_kappa([1, 1, 1, 1], [1, 1, 1, 0]), 0.0)
        self.assertEqual(cohen_kappa([1, 0, 1, 0], [1, 0, 1, 0]), 1.0)


class TestSegments(unittest.TestCase):
    """Round two of the second annotation rates fixed segments. The splitter
    must be mechanical and stable: if it changes, a filled-in sheet no longer
    lines up with the prompts."""

    def test_file_names_versions_and_abbreviations_do_not_end_a_sentence(self):
        from evals.segments import split_segments
        segs = split_segments("i looked into docs/TODO.md and v2.0 is fine, z.B. the header. Next thing please.")
        self.assertEqual(segs, ["i looked into docs/TODO.md and v2.0 is fine, z.B. the header.", "Next thing please."])

    def test_long_parenthetical_is_its_own_segment_short_one_is_not(self):
        from evals.segments import split_segments
        segs = split_segments("please add the scheduler module (and remember to always do that) thanks a lot")
        self.assertEqual(segs, ["please add the scheduler module", "(and remember to always do that)", "thanks a lot"])
        self.assertEqual(split_segments("the list (only 2) is too short now"), ["the list (only 2) is too short now"])

    def test_the_question_marker_closes_a_segment(self):
        # "(?)" ends a tentative clause even without a full stop after it.
        from evals.segments import split_segments
        self.assertEqual(split_segments("maybe split the file (?) save this for later"),
                         ["maybe split the file (?)", "save this for later"])

    def test_bullets_and_one_word_lines_stay_units(self):
        from evals.segments import split_segments
        self.assertEqual(split_segments("1: sticky Header\n2: no\n- go ahead with step 3"),
                         ["sticky Header", "no", "go ahead with step 3"])
        # a stray fragment at the start of a line waits for its sentence
        self.assertEqual(split_segments(".. please handle it yourself"), [".. please handle it yourself"])

    def test_projection_and_sheet_roundtrip(self):
        from evals.segments import project, read_sheet, score, split_segments, write_sheet
        c = case("all 4 are finished. maybe cache it (?) and fix docs/a.md please",
                 [("4.8", "all 4 are finished"), ("4.7", "maybe cache it (?)", "small"),
                  ("4.1", "fix docs/a.md please"), ("4.4", "docs/a.md")], "g1")
        segs = split_segments(c.prompt)
        self.assertEqual(project(c, segs), [{"4.8"}, {"4.7"}, {"4.1", "4.4"}])
        path = Path(tempfile.mkdtemp()) / "sheet.md"
        write_sheet([c], path)
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("4.8", text.split("## g1")[1])          # no labels leak into the sheet
        # the three accepted ways to write codes: bare digit, dotted, mixed with commas
        for codes in ("8", "4.7", "1, 4"):
            text = text.replace("    dims: \n", "    dims: %s\n" % codes, 1)
        path.write_text(text, encoding="utf-8")
        result = score([c], read_sheet(path))
        self.assertEqual(result["exact_set_match"], 1.0)
        self.assertEqual(result["n_segments"], 3)

    def test_changed_sheet_structure_is_refused(self):
        from evals.segments import score
        c = case("one thing. another thing.", [], "g2")
        with self.assertRaises(SystemExit):
            score([c], {"g2": [set()]})   # one row for two segments

    def test_veto_list_holds_judgement_calls_only(self):
        from evals.agreement import write_veto
        c = case("all 4 are finished, see docs/a.md", [("4.8", "all 4 are finished"), ("4.4", "docs/a.md")], "v1")
        second = {"v1": [{"dim": "4.4", "span": "all 4 are finished"}]}
        path = Path(tempfile.mkdtemp()) / "veto.md"
        rows = write_veto([c], second, path)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(rows, 1)                       # the state statement, not the unmarked reference
        self.assertIn("draft: 8 · you: 4 · proposal: 8", text)


class TestRecordedRuns(unittest.TestCase):
    """LLM runs are stored once and scored offline. A failed call must never
    be scored as an empty answer."""

    def _run_file(self, rows):
        d = Path(tempfile.mkdtemp())
        with (d / "results.jsonl").open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        return d

    def test_missing_cases_are_left_out_and_counted(self):
        from evals import run
        cases = load_cases(run.PUBLIC_DATASET)
        first = cases[0]
        d = self._run_file([{"id": first.id, "rep": 0, "items": [i.as_dict() for i in first.items]}])
        result = run.run("recorded", run.PUBLIC_DATASET, runs=d)
        self.assertEqual(result["coverage"], {"scored": 1, "missing": len(cases) - 1, "rep": 0})
        self.assertEqual(result["n_cases"], 1)
        self.assertEqual(result["extraction"]["micro"]["f1"], 1.0)   # not dragged down by the 77 missing cases

    def test_repetitions_are_scored_separately(self):
        from evals import run
        first = load_cases(run.PUBLIC_DATASET)[0]
        d = self._run_file([{"id": first.id, "rep": 0, "items": [i.as_dict() for i in first.items]},
                            {"id": first.id, "rep": 1, "items": []}])
        self.assertEqual(run.run("recorded", run.PUBLIC_DATASET, runs=d, rep=0)["extraction"]["micro"]["f1"], 1.0)
        self.assertEqual(run.run("recorded", run.PUBLIC_DATASET, runs=d, rep=1)["extraction"]["micro"]["f1"], 0.0)

    def test_arms_differ_only_where_they_should(self):
        from evals.systems import headless
        prompt = "we could add a dark theme later"
        self.assertEqual(headless.user_message(prompt, "thin"), headless.user_message(prompt, "full"))
        self.assertIn("<candidates", headless.user_message(prompt, "thin+hints"))
        self.assertNotIn("<candidates", headless.user_message(prompt, "thin"))
        self.assertIn("4.6 Future Work", headless.system_prompt("thin"))
        self.assertGreater(len(headless.system_prompt("full")), 10 * len(headless.system_prompt("thin")))
        # the output contract is the same text in both specs
        wrapper = headless.WRAPPER.read_text(encoding="utf-8").strip()
        self.assertIn(wrapper, headless.system_prompt("thin"))
        self.assertIn(wrapper, headless.system_prompt("full"))


class TestProductionParser(unittest.TestCase):
    """The production row depends on reading free-form analysis files. The
    mapping from sections to dimensions is pinned here."""

    PROMPT = "we could add a dark theme later, also fix the login bug in docs/login.md (?)"
    ANALYSIS = "\n".join([
        "# Prompt Analysis - 2024-01-01",
        "## Intent",
        "Fix a bug.",
        "## Explicit Requirements (1)",
        '- Fix login ("fix the login bug") - INLINE',
        "## Questions (0)",
        "- none",
        "## Decisions / Rejections (1)",
        "- Keep the old theme for now",
        "## Context References",
        "- **Pfade**: docs/login.md | **Entities/IDs**: none",
        "## Risks / Ambiguities",
        "- keine",
        "## Proposed Plan",
        "1. Fix it.",
        "## Item Routing",
        "| Item | Dim | Route | Action |",
        "|------|-----|-------|--------|",
        "| Dark theme | 4.6 | BACKLOG | add to ideas |",
        "| Login bug | 4.1 | INLINE | fix |",
    ])

    def test_sections_bullets_quotes_and_routing_table(self):
        from evals.production import items_from_analysis
        items = items_from_analysis(self.ANALYSIS, self.PROMPT)
        got = {(i["dim"], i["span"]) for i in items}
        self.assertIn(("4.1", "fix the login bug"), got)           # the verbatim quote inside the bullet is the span
        self.assertIn(("4.4", "docs/login.md"), got)               # unquoted reference found in the prompt
        self.assertIn(("4.6", "Dark theme"), got)                  # dimension taken from the routing table
        self.assertIn(("4.3", "Keep the old theme for now"), got)  # no quote: the bullet's own wording
        self.assertFalse([i for i in items if i["dim"] in ("4.2", "4.5")])   # "none" / "keine" are not items
        self.assertFalse([i for i in items if "Fix it" in i["span"]])        # the plan is not a dimension

    def test_needle_is_the_longest_line(self):
        from evals.production import needle
        self.assertEqual(needle("ok\nplease fix the login bug today"), "please fix the login bug today")


class TestApiAndBiasCheck(unittest.TestCase):
    def test_key_file_is_parsed_not_sourced(self):
        from evals.systems.api import load_key
        tmp = tempfile.NamedTemporaryFile("w", suffix=".env", delete=False, encoding="utf-8")
        # A dotenv file may hold lines a shell cannot source; only the one key line matters.
        tmp.write("NOT A VALID LINE $(echo oops)\nOTHER_TOKEN=abc\nexport ANTHROPIC_API_KEY='sk-test-123'\n")
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink)
        self.assertEqual(load_key(tmp.name), "sk-test-123")

    def test_missing_key_is_a_clear_error(self):
        from evals.systems.api import load_key
        tmp = tempfile.NamedTemporaryFile("w", suffix=".env", delete=False, encoding="utf-8")
        tmp.write("OTHER=1\n")
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink)
        with self.assertRaises(SystemExit):
            load_key(tmp.name)

    def test_system_is_compared_against_both_references(self):
        # Gold says segment 1 is a state statement; the second annotator calls it a requirement.
        # A system that follows the gold agrees fully with the gold and not at all with the human.
        from evals.segments import compare_system
        c = case("all 4 are finished. please fix the header.", [("4.8", "all 4 are finished"), ("4.1", "please fix the header")], "b1")
        second = {"b1": [{"4.1"}, {"4.1"}]}
        result = compare_system([c], second, {"b1": [{"dim": "4.8", "span": "all 4 are finished"},
                                                     {"dim": "4.1", "span": "please fix the header"}]})
        self.assertEqual(result["system_vs_gold"]["f1"], 1.0)
        self.assertLess(result["system_vs_second_annotator"]["f1"], 1.0)
        self.assertEqual(result["gold_vs_second_annotator"], result["system_vs_second_annotator"])


class TestDecisionRuleAndReadme(unittest.TestCase):
    def _rep(self, f1, recall, guarded, alarms, caught):
        spread = lambda v: round(max(v) - min(v), 4)
        mean = lambda v: round(sum(v) / len(v), 4)
        return {"n_reps": len(f1), "extraction_f1": f1, "extraction_f1_mean": mean(f1), "extraction_f1_spread": spread(f1),
                "detection_recall": recall, "detection_recall_mean": mean(recall), "detection_recall_spread": spread(recall),
                "detection_recall_with_guard_mean": mean(guarded), "guard_false_alarms_mean": mean(alarms),
                "guard_catches_mean": mean(caught)}

    def test_a_gain_inside_the_run_to_run_spread_is_noise(self):
        from evals.compare import decisions_of
        reps = {"m__thin": self._rep([0.70, 0.72], [0.90, 0.91], [0.93, 0.94], [12, 12], [3, 3]),
                "m__thin+hints": self._rep([0.72, 0.72], [0.90, 0.90], [0.92, 0.92], [10, 10], [2, 2])}
        rows = {(r["combination"], r["metric"]): r for r in decisions_of(reps)}
        hints = rows[("regex candidates as hints, thin spec", "extraction F1")]
        self.assertAlmostEqual(hints["gain"], 0.01)
        self.assertFalse(hints["exceeds_spread"])           # +0.01 against a spread of 0.02
        guard = rows[("regex as a guard behind thin", "detection recall")]
        self.assertTrue(guard["exceeds_spread"])            # +0.03 against a spread of 0.01
        self.assertEqual(guard["flags_per_run"], 15)
        self.assertEqual(guard["share_of_flags_that_are_right"], 0.2)   # the cost the rule itself does not see

    def test_one_repetition_gives_no_verdict(self):
        from evals.compare import decisions_of
        self.assertEqual(decisions_of({"m__thin": self._rep([0.7], [0.9], [0.93], [12], [3])}), [])

    def test_only_complete_repetitions_count(self):
        from evals.compare import reps_of
        d = Path(tempfile.mkdtemp())
        rows = [{"id": "a", "rep": 0, "items": []}, {"id": "b", "rep": 0, "items": []}, {"id": "a", "rep": 1, "items": []}]
        (d / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        self.assertEqual(sorted(reps_of(d, {"a", "b"})), [0])   # rep 1 lacks case b

    def test_readme_block_is_replaced_between_the_markers_only(self):
        from evals import report
        tmp = Path(tempfile.mkdtemp()) / "README.md"
        tmp.write_text("before\n%s\nstale numbers\n%s\nafter\n" % (report.README_START, report.README_END), encoding="utf-8")
        original, report.README = report.README, tmp
        try:
            self.assertTrue(report.write_readme())
        finally:
            report.README = original
        text = tmp.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("before\n") and text.endswith("\nafter\n"))
        self.assertNotIn("stale numbers", text)
        self.assertIn("Regex classifier", text)

    def test_committed_readme_quotes_the_current_results(self):
        # The numbers in the project README are generated. If this fails, run
        # `python3 -m evals.report` and commit the README.
        from evals import report
        text = report.README.read_text(encoding="utf-8")
        self.assertIn(report.readme_block(), text)


class TestRoutingHookIsSilent(unittest.TestCase):
    def test_hook_logs_the_prompt_and_prints_nothing(self):
        # The capability suggestions were removed after being measured. This
        # keeps them from coming back unnoticed: the hook may log, not speak.
        import sqlite3
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[2]
        work = Path(tempfile.mkdtemp())
        db = work / "routing.db"
        conn = sqlite3.connect(db)
        conn.executescript((root / "data" / "schema.sql").read_text(encoding="utf-8"))
        conn.executescript((root / "data" / "seed-example.sql").read_text(encoding="utf-8"))
        conn.commit()
        conn.close()
        env = {"PATH": "/usr/bin:/bin", "PARSE_PROMPT_ROOT": str(root), "PARSE_PROMPT_DB": str(db),
               "PYTHONDONTWRITEBYTECODE": "1"}
        # cwd is an empty directory: no .git and no .context, so the hook's todo writer stays out of it
        proc = subprocess.run([sys.executable, str(root / "hooks" / "route-prompt.py")],
                              input="please review the frontend timeline and fix the failing test",
                              capture_output=True, text=True, env=env, cwd=str(work))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "")
        conn = sqlite3.connect(db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM prompt_classifications").fetchone()[0], 1)
        conn.close()

    def test_hook_writes_no_todo_file(self):
        # Until v2.0.0 the hook appended a todo to .context/todos.md whenever its
        # keyword classifier saw a deferral word. Every such entry was a false
        # positive in the author's setup, and the README's own example sentence
        # triggered one. The directory below looks like a workspace on purpose:
        # that was the condition under which the writer fired.
        import sqlite3
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[2]
        work = Path(tempfile.mkdtemp())
        (work / ".context").mkdir()
        db = work / "routing.db"
        conn = sqlite3.connect(db)
        conn.executescript((root / "data" / "schema.sql").read_text(encoding="utf-8"))
        conn.commit()
        conn.close()
        env = {"PATH": "/usr/bin:/bin", "PARSE_PROMPT_ROOT": str(root), "PARSE_PROMPT_DB": str(db),
               "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run([sys.executable, str(root / "hooks" / "route-prompt.py")],
                              input="we could add a dark theme later, also fix the login bug",
                              capture_output=True, text=True, env=env, cwd=str(work))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(sorted(x.name for x in (work / ".context").iterdir()), [])
        conn = sqlite3.connect(db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM prompt_classifications").fetchone()[0], 1)
        conn.close()


if __name__ == "__main__":
    unittest.main()

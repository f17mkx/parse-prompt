# Changelog

All notable changes to parse-prompt (called parseprompt until v2.0.0). Newest at top. Follows SemVer: MAJOR for breaking changes, MINOR for backward-compatible additions, PATCH for backward-compatible fixes.

## v2.0.1 - 2027-01-01

Repair: with the example settings of v2.0.0 the tripwire never blocked anything, and there was no error message.

### If you copied `examples/settings.json` before
- Copy the `hooks` block again, and remove `PARSE_PROMPT_ROOT` and `PARSE_PROMPT_DB` from `env` (or set them to absolute paths).

### Changed
- **Behaviour:** passwords, keys and tokens no longer appear in the analysis. `skills/parse-prompt.md` told the agent not to mask them in the quote, and the analysis is copied into the git-tracked session log. The quote still stays word for word, but the value is replaced with `[hidden: what it is]`. The warning stays. Analyses written before this version can still contain values: check your `session-logs/`.
- `lib/parser.py` - printing a `SecurityFlag` no longer shows the matched value. `matched_text` still holds it for callers that need to find and replace it.

### Fixed
- `examples/settings.json` - each hook now sits in the inner `hooks` list that Claude Code expects. Entries without it are ignored silently.
- `examples/settings.json` - `env` no longer sets the install folder to `$HOME/...`. Claude Code passes `env` values on as written, so every hook path pointed nowhere. The default in the commands (`~/.parse-prompt`) is filled in by the shell and is enough. The paths are quoted, so a home folder with a space works.
- `hooks/parse-prompt-tripwire-check.sh` - Bash passes, as the header of the file and `examples/claude-md-example.md` always said. It was missing from the list, so the first `date` or `ls` after every prompt was refused.
- `README.md` - the install section copies the skill. It never did, so `/parse-prompt` was unknown while the hook told the agent to call it.
- `README.md` - the install section says where the settings go, never overwrites an existing `settings.json`, and says that the hook only acts in a project folder.
- `README.md` - the install steps add `.context/` to the project's `.gitignore`. The README called the folder gitignored, but nothing made it so.
- `README.md` - new section "Known limits": what else the hook blocks, and where it stays silent, with the way round it.

### Added
- `tests/test_install.py`, run in CI - copies the example files into an empty home folder and runs the hooks the way Claude Code does: a write without an analysis is blocked, a write with one passes, Bash passes. It fails with the files of v2.0.0.
- A test that runs the install commands of the README in an empty home folder and checks that the skill and the settings are in place and that git ignores the analyses.
- Tests that no hook writes or prints a password from the prompt, and that nothing outside `lib/parser.py` reads the unmasked value. The optional prompt log is the exception: it stores whole prompts (README, "Privacy").

## v2.0.0 - 2026-12-01

First measurement of classification quality. Until now the project had unit tests for its code and no numbers for its behaviour. The measurement removed the capability suggestions and demoted the regex classifier to a baseline. How it got here: `docs/HISTORY.md`.

MAJOR because two things break an existing install: the hook no longer prints suggestions or writes todo entries, and the install directory and environment variables are renamed.

### Migration notes (v1.1.0 -> v2.0.0)
- Move the install: `mv ~/.parseprompt ~/.parse-prompt`, and update the hook paths in your `settings.json` (see `examples/settings.json`).
- Rename the variables: `PARSEPROMPT_ROOT`, `PARSEPROMPT_DB`, `PARSEPROMPT_DOMAIN_MAP` are now `PARSE_PROMPT_ROOT`, `PARSE_PROMPT_DB`, `PARSE_PROMPT_DOMAIN_MAP`. The old names are not read any more.
- `hooks/route-prompt.py` prints nothing and writes no `.context/todos.md`. If you relied on the auto-written todo entries: they are gone, deferred ideas are registered by the skill (dimension 4.6).
- If you added your own entries to the tag maps or path detectors in `lib/dimensions.py`, keep your copy: the shipped entries changed (see "Changed").

### Added
- `evals/` - offline evaluation harness. `python3 -m evals.run --system regex` scores the regex classifier against a gold set and prints precision, recall and F1 per dimension on two levels (detection per prompt, extraction per item) with bootstrap confidence intervals. Standard library only, deterministic.
- `evals/gold/cases.jsonl` - public gold set, 78 cases with 385 labelled items (377 before the relabelling of rulebook versions 2 and 3), German and English. 63 cases are rewritten twins of real prompts, 15 are hand-written traps.
- `evals/LABELING.md` - labelling rules, written so a second person can label the same way.
- LLM measurements (Haiku 5.5 through the CLI, 40 public cases, two runs, plus the same arms once on 40 private cases): extraction micro-F1 0.70 to 0.75 across four arms against 0.29 for the regex, run-to-run spread 0.013 to 0.028; 0.59 against an independent human annotator at segment level, where two humans agree at 0.59. Regex output as candidates for the LLM and conversation context show no gain beyond that spread. The regex as a guard pays in one place, deferred ideas missing from production analyses (5 of 7 caught, 1 false alarm). Ten-case check on Sonnet 5.5 and Opus 5.5 through the API: no gain in F1 over Haiku.
- `evals/REPORT.md` - generated report. First baseline for the regex classifier: extraction micro-F1 0.303 on the public set and 0.287 on a private set of real prompts; detection macro-F1 0.557 and 0.512.
- `evals/agreement.py` - blind labelling sheet for a second annotator, item-level agreement, Cohen's kappa with raw agreement, and agreement under coarser category schemes. First check on 20 cases: F1 0.444 on eight dimensions, 0.637 on three buckets (do now / question / park).
- `evals/sample_private.py`, `evals/leakcheck.py` - build a private eval set from a local prompt log and check that a public rewrite shares no text with it. The leak check also covers the public markdown files next to the gold set (rulebook, readme, report).
- `evals/baseline.json` and a regression gate (`--check-baseline`), wired into CI.

- `evals/segments.py` - second annotation round on fixed segments: the prompt is cut by a mechanical rule, the annotator writes dimension codes per segment, kappa is computed at segment level. `evals.agreement veto` produces an adjudication list for the first round.
- `evals/systems/headless.py`, `evals/llm.py`, `evals/prompts/wrapper.md` - LLM arms run through the Claude Code CLI (`claude -p`), no API key: full or thin spec, with or without the regex output as candidates. Raw outputs are stored once and scored offline with `evals.run --system recorded`.
- `evals/production.py` - production evidence from local stores without calling a model: the analyses the in-chat agent wrote for the private cases (42 of 63 recoverable), how often it calls `classify()` (59 of 2,058 analyses), and capability-routing counts without the parser's self-matches.

- `evals/systems/api.py` - the same LLM arms through the Anthropic API, for small billed checks on other model sizes. `evals.llm run --via api --key-file FILE`.
- `docs/HISTORY.md` - how the project got from a routing brain and a regex classifier to this state, with the mistakes made on the way.
- `evals/compare.py` - scores the regex and stored LLM runs on exactly the cases all of them answered, with tokens, latency and a list-price cost per 1,000 prompts. With a second annotator's segment sheet it also scores every system against that human, as a check for label bias. Reports the run-to-run spread where a run was repeated and applies the decision rule for combining regex and LLM that was fixed before the runs. `--preset public` regenerates the published tables from the committed raw outputs.

### Changed
- `README.md` opens with the evaluation and what the numbers decided, then the tool. Every part is listed with its status (measured, baseline, not evaluated, dropped). New "History" section.
- One name: the install directory is `~/.parse-prompt` and the variables are `PARSE_PROMPT_*`. The repository had been renamed in May, the paths and variables had not.
- `lib/` - the tag maps, path detectors and test fixtures use placeholder names (`clients/acme/`, `/Users/dev/`), and comments no longer refer to the author by name. Two project-specific path detectors without a neutral equivalent are removed, with the one test that covered them (186 lib tests). No trigger pattern changed; the regex baseline is identical on both sets.
- `evals/LABELING.md` is at version 3. Version 3 applies the veto list of the first round and a rule from the second annotator: a question can be implicit (a request to check something). The 20 private cases of the first round are `human-verified`, their public twins `verified-twin`. Regex baseline: 0.298 (public), 0.283 (private), and 0.278 on the human-verified cases.
- `evals/LABELING.md` reached version 2 after the first second-annotator round: 4.4 renamed to "References", 4.5 and 4.8 defined as trigger sentences, a pasted error is one bug report, a deferred hedged idea is 4.6. Four case pairs relabelled; regex baseline is now 0.299 (public) and 0.283 (private).
- `.github/workflows/ci.yml` - CI now runs the lib unit tests, 187 at the time (it only ran the 29 routing smoke tests before), the harness tests, the regression gate and a check that the committed report matches the code.
- `.releaseignore` - `evals/private/`, `docs/BACKLOG.md` and local editor or agent settings never reach the public mirror.

### Removed
- The automatic todo writer in `hooks/route-prompt.py`. It appended an entry to `.context/todos.md` whenever the keyword classifier returned `backlog`; a deferral word anywhere in a prompt was enough, and the README's own example sentence produced one. `docs/ARCHITECTURE.md` described it as one third of a "triple catch"; section 4 now reports what was measured (7 of 10 deferred ideas missing from production analyses). A test keeps the hook from writing files.
- Capability suggestions. `hooks/route-prompt.py` no longer emits a systemMessage with ranked skill/agent candidates, and Step 5.5 of `skills/parse-prompt.md` no longer calls `routing.route_text()` per item; it is now a table the agent fills in itself (item, dimension, route, action). Measured on the author's log: 544 of 593 recorded uses were the parser itself, 12 of the 49 real uses matched the suggestion. The hook still logs every prompt, and `lib/routing.py` stays as a library.

### Fixed
- `README.md` - clone URL (`f17mkx/parse-prompt`), size figures, the example diagram (it showed a routing recommendation and implied the regex splits a sentence into items), and the "routing brain that learns" claim. New section "Evaluation". The numbers in the evaluation block are generated by `python3 -m evals.report`; CI fails when the committed README differs.
- `docs/ARCHITECTURE.md` - sections 3, 6, 7 and 8 describe the routing layer as it is now.
- `evals/score.py` - means use `math.fsum` over unrounded values. The first CI run showed one number differing by 0.0001 between Python 3.9 and 3.12, because the builtin `sum()` changed in 3.12 and the mean sat on a rounding boundary.

## v1.1.0 - 2026-05-13

Architectural refactor: monolithic skill -> thin orchestrator + pure-Python lib layer. Backward-compatible (`route_prompt` / `route_text` public API unchanged, `lib/routing.py` keeps its v1.0.0 signature).

### Added
- `lib/parser.py` (712 lines) - public `classify()` API. Handles bullet/sub-item extraction, 8-dimension assignment, workspace-type detection (`detect_workspace_type` + multi-path `detect_referenced_workspaces`), security-flag detection, parenthetical inserts + dash-comments + tool-output extraction.
- `lib/dimensions.py` (568 lines) - trigger-pattern catalog for 4.1-4.8 (`TRIGGER_PATTERNS_4_X`), tag maps (`TAG_MAPPING_PMB`, `TAG_MAPPING_HA`), workspace-type detectors, format templates for routed items. Single source of truth for "what phrase belongs in what dimension".
- `lib/interpretation.py` (246 lines) - Step 5.5 v2 interpretation generator. Builds per-item context strings of the form `<workspace> <subject-tags> <action-verbs> <referenced-entities>` for downstream routing, so recommendations key off what items mean in context, not just on surface keywords. `ConversationContext` dataclass for hook-side resolution.
- `lib/test_parser.py`, `lib/test_dimensions.py`, `lib/test_interpretation.py` - 187 unit tests covering every dimension, sub-item splitting, parenthetical inserts, dash comments, 4.6-vs-4.7 precedence (Stefan-Decision-Tree), conditional-defer-question detection, security flags, conversation context resolution. Run with `python3 -m unittest lib.test_parser lib.test_dimensions lib.test_interpretation` from repo root.
- `skills/handoff.md` - new skill. Adaptive next-session knowledge-transfer doc (Done-State 30-50 lines, Cliff-Hanger 100-200 lines). Pairs with `/session-log` to survive `/compact` lossy summarization between sessions.

### Changed
- `lib/routing.py` - kept the v1 generic API (env-var-driven `PARSEPROMPT_DOMAIN_MAP`, `db_path` kwarg, substring fallback for `frontend` / `backend` / `infra`). Tests in `tests/test_routing.py` continue to pass against this layer.
- `README.md` - new "What's new in v2.0" section, updated "What's inside" tree to reflect lib/ split, line count corrected to ~3k.

### Conceptual additions (live in the parser, documented for users)
- **Sub-item splitting** at conjunction + imperative-stem boundaries (`, lass uns`, `, but`, `, when`, `, change`). One bullet can hold multiple actions.
- **Parenthetical inserts** + **dash comments** classified separately (Question-Insert / Self-Reference / Contrast / Clarification / Note). Robust against unmatched parens.
- **Tool-output detection** for `[program-name]\s+content` lines pasted into prompts.
- **Conditional-defer-question** for the rare case of 4.6 + 4.7-small-scope co-trigger without `evtl`-disambiguator. Both items kept, with `recommended_action: "ask user if this should become a backlog item"`.
- **4.6-vs-4.7 precedence** explicit Decision-Tree: `evtl + later -> 4.6`, `evtl alone -> 4.7`, tie without disambiguator -> 4.7 (drops are more painful than over-eval).
- **v2-pattern Pre-Check-Wrapper**: `evtl X + (vorher pruefen)` triggers small-scope 4.7 not 4.6, because the parenthetical signals "sanity-check first" not "defer".

### Migration notes (v1.0.0 -> v1.1.0)
- `lib/routing.py` keeps the v1.0.0 generic API (`PARSEPROMPT_DOMAIN_MAP` env var, `db_path` kwarg, substring fallback). If you were importing `routing.route_prompt` or `routing.route_text`, no change needed.
- If you were extending the 8-dim classifier by editing `skills/parse-prompt.md` prose: that approach still works, but the recommended path is now to add trigger patterns to `lib/dimensions.py` and let `lib/parser.py classify()` pick them up. Tests guard against regression.
- If you wrote a custom hook calling the skill via subprocess: the skill is still the entry point; the lib modules are an implementation detail.

### Why MINOR (1.0.0 -> 1.1.0) and not MAJOR
Every change in v1.1.0 is additive:
- New `lib/parser.py`, `lib/dimensions.py`, `lib/interpretation.py` modules - importable but not required by existing call sites.
- New `/handoff` skill - opt-in, doesn't affect existing skills.
- New tests in `lib/test_*.py` - additive coverage, no behavior change.
- `lib/routing.py` API surface unchanged from v1.0.0.

No breaking changes -> MINOR bump.

## v1.0.0 - 2026-04-29

Initial public release.

### Added
- `skills/parse-prompt.md` - 8-dimension prompt parser, runs on every UserPromptSubmit via tripwire.
- `skills/trigger.md` - hand-curated trigger-pattern maintenance companion.
- `skills/session-log.md` - synthesis-append for non-recoverable session knowledge.
- `hooks/parse-prompt-tripwire-write.sh` + `parse-prompt-tripwire-check.sh` - enforce parse-prompt-first discipline by blocking mutating tools until analysis is written.
- `hooks/route-prompt.py` - UserPromptSubmit handler that scores capabilities and writes top-3 recommendations.
- `hooks/route-feedback.py` - PostToolUse handler that adjusts keyword weights when a capability is invoked.
- `hooks/session-log-finalize.sh` - Stop-hook that archives `.context/prompt-analysis-*.md` + plan files into `session-logs/<date>-<topic>/`.
- `hooks/routing-edit-reminder.sh` - reminds the user to re-seed the DB when capabilities change.
- `lib/routing.py` - pure-compute routing library, ~200 lines, no external deps beyond stdlib + sqlite3.
- `data/schema.sql` + `data/seed-example.sql` - bootstrap the routing brain.
- `docs/ARCHITECTURE.md` - single source of truth for routing & persistence layers.
- `docs/INPUT-GRAMMAR-EXAMPLE.md` - the 8-dimension trigger catalog with examples.
- `docs/SESSION-LIFECYCLE.md` - how UserPromptSubmit / PreToolUse / Stop hooks compose.
- `docs/INTEGRATIONS.md` - hook wiring for Claude Code, other harnesses.
- `docs/HOW-TO-CUSTOMIZE.md` - knobs and overrides.
- `examples/settings.json` + `examples/claude-md-example.md` - copy-paste wiring.
- `tools/grammar-corpus-pass.py` - re-runnable CLI for corpus-coverage stats against `zzz-session-logs/*/prompt-analysis*.md`.
- `tests/test_routing.py` - smoke tests for the pre-split routing library.

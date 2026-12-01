# Architecture — Routing & Persistence

**Single source of truth** for: where does what land, which layer triggers when, what persists across sessions, what's advisory vs. blocking. Read this before changing anything in `skills/`, `hooks/`, or `data/`.

---

## TL;DR — the 2 persistence layers

| Layer | Where | Writes? | Reads? | Persistence |
|---|---|---|---|---|
| **L1 parse-prompt skill** | `skills/parse-prompt.md` (auto-hook UserPromptSubmit, then forced by tripwire) | YES — `docs/BACKLOG.md` and equivalents, `.context/prompt-analysis-N.md` | none | git-tracked (BACKLOG / project domain files), gitignored (.context) |
| **L2 prompt-log hook** | `hooks/route-prompt.py` (auto-hook, fires after the tripwire) | YES — `routing.db` `prompt_classifications` row | YES — `capabilities`, `capability_keywords` (candidates are stored with the row, not shown) | SQLite, gitignored |

Optional L3 (project-specific): if your workspace has a project-specific status DB or domain DB (e.g. a per-project SQLite that's rebuilt by an ingest step from BACKLOG.md / PRs / ADRs), parse-prompt's writes to BACKLOG.md feed into it via your ingest pipeline. parse-prompt itself doesn't ship an L3 — see `docs/examples/` for a worked case study.

**The leak this architecture is meant to close**: an idea like "we could do X later" used to persist nowhere. It is now the job of L1 (4.6 dimension → BACKLOG ## Future). A pre-commit audit (see INTEGRATIONS.md for the `/ship`-style pattern) is the second net. How well L1 does this is measured, see section 4.

---

## 1. Hook order (UserPromptSubmit)

Recommended ordering in your harness's settings (e.g. `examples/settings.json`):

```
1. parse-prompt-tripwire-write.sh   # writes .context/.parse-prompt-tripwire (forces /parse-prompt before any Write/Edit)
2. <your custom UserPromptSubmit hooks here, if any>
3. route-prompt.py                  # classifies intent and logs the prompt to routing.db. Prints nothing, writes no other file.
```

**PreToolUse hooks**:

```
1. parse-prompt-tripwire-check.sh   (matcher: *)
2. routing-edit-reminder.sh         (matcher: Edit|Write — fires advisory message on routing-infrastructure file edits)
```

**Stop hooks**:

```
1. route-feedback.py                # processes current session + catches up older pending sessions (gracefully no-ops if SESSION_DB_PATH not set)
2. session-log-finalize.sh
```

The `/parse-prompt` skill itself is invoked manually by the agent in response to the tripwire (skill-as-imperative), NOT auto-hooked. So L1 routing happens later in the same turn, after the tripwire forces it.

## 2. parse-prompt 8-dimension parse → routing targets

| Dimension | Catches | Generic target | Stays in prompt-analysis only? |
|---|---|---|---|
| 4.1 Requirements | imperative verbs ("do", "ship", "change"…) + "should" | `docs/BACKLOG.md` | no, routed |
| 4.2 Questions | direct + implicit + clarification | — | yes |
| 4.3 Rejections | "not X", "instead Z" | — (exception: architectural rejections may become draft ADRs in projects that use ADRs) | yes |
| 4.4 Context Refs | paths, URLs, entity IDs, dates, prices | — | yes |
| 4.5 Risks/Ambiguities | unclear refs, conflicts, destructive actions | — | yes |
| 4.6 Future Work | "later", "we could", "would be nice", "for inspiration", "maybe" | `docs/BACKLOG.md ## Ideas` (or `## Future` / `## Someday` per project convention) | no, routed |
| 4.7 Tentative-Action | "eventuell", "(?)", "deep dive", "evaluate" | `docs/BACKLOG.md ## Tentative` | no, routed |
| 4.8 Implicit Followups | "X is done", "I renamed Y", state changes | `docs/BACKLOG.md ## Tomorrow` (with `[implicit-followup]` tag) | no, routed |

Dimension 4.6 was added after the team realized "deferral" was leaking — soft suggestions without a clear imperative were neither requirements (4.1) nor rejections (4.3), and the original parser had no bucket for them. 4.7 (Tentative) and 4.8 (Implicit) followed for the same reason: each closes a class of "user-said-something-meaningful-but-actionable-only-on-second-look" that the original 5 dimensions missed.

## 3. routing.db — what it actually does

**Status (2026-12): capability suggestions were tried, measured and dropped.** The hook used to score every prompt against the capability keywords and emit the top candidates as a systemMessage, and a Stop hook adjusted keyword weights from what was then invoked. Measured on the author's own log (typed prompts only): of 593 recorded uses, 544 were the parser itself, which runs on every prompt and therefore "confirmed" any recommendation of it. 49 real uses remained, 12 of them matched the recommendation. The suggestions were injected into every context window for that. The output was removed; the hook now only logs. Numbers: `evals/REPORT.md`, section "What the agent wrote in production".

What remains and why: the **prompt log** (`prompt_classifications`) is the raw material for an eval set that matches how you really write (`python3 -m evals.sample_private`). The scoring code in `lib/routing.py` and the feedback hook are still there as a library to experiment with; nothing in the default flow reads their output.

**Schema** (`data/schema.sql` for the full DDL):

- `capabilities`: every skill + agent indexed by name + keywords
- `capability_keywords`: weighted keyword → capability mapping (used for scoring)
- `prompt_classifications`: per-prompt log w/ intent, complexity, candidates, outcome
- `routes` / `route_chain` / `route_modifiers`: optional advanced tables for multi-step pipelines (intentionally empty in the seed example — adopters fill in their own)

**Intent classifier** (`hooks/route-prompt.py` → `lib/routing.py` INTENTS, first-match-wins):

```
backlog → ship → confirm → sync → spawn → resume → audit → fix → batch → plan → draft → docs → investigate → meta → design
```

`backlog` is at position 1 deliberately so deferral signals win when both `backlog` and a broader pattern (`audit`, `plan`, etc.) match. The regex catches the obvious cases: `later|someday|nicht jetzt|for now|next release|wir könnten|we could|would be nice|wäre eine Idee|for inspiration|to draw from|i like the idea|maybe we|vielleicht|backlog|remember|merk|add to|speichere`.

**No action layer.** Until v2.0.0 the hook appended a todo entry to `.context/todos.md` whenever the classifier returned `backlog`. A deferral word anywhere in a prompt was enough ("we could add a dark theme later, also fix the login bug" produced one), and every entry it wrote in the author's setup was a false positive. The writer was removed; the intent class is still stored with each logged prompt.

## 4. Deferred ideas: what catches them, measured

Soft suggestions ("we could do X later") used to evaporate: no imperative, so not a requirement; no "no", so not a rejection. Dimension 4.6 exists for them.

- **L1, the skill.** The agent registers the idea as 4.6 and routes it to `docs/BACKLOG.md ## Future / ## Someday / ## Ideas`.
- **Optional, a pre-commit audit** (see INTEGRATIONS.md): cross-checks `.context/prompt-analysis*.md` and `.context/todos.md` against the tracked diff before a commit. Advisory, not a block.

This document used to call the combination with the hook's todo writer a "triple catch" where "any one prevents the leak". The evaluation does not support that. In 42 analyses that agents wrote in real sessions, 7 of 10 deferred ideas were missing from the analysis (`evals/REPORT.md`, "What the agent wrote in production"). The regex patterns for 4.6 would have flagged 5 of those 7 at one false alarm, which makes a narrow check after the analysis the one promising addition. It is not built.

## 5. `.context/todos.md` — the workspace-local todo store

**What it is**: a known file pattern, written by you or by the agent. `session-log-finalize.sh` mirrors it to `session-logs/<date>-<topic>/todos.md` at session end. No hook writes to it.

**Pros**:

- Workspace-local, gitignored — no commit pressure for in-flight todos
- Auto-archived at session end alongside `notes.md` and `prompt-analysis-*.md`
- Complement to `notes.md` (which is the skill-invocation log, not the todo list)
- Survives across turns within a session, distinct from in-conversation TaskCreate (which evaporates after session)

**Distinction from in-conversation task tools**: those are in-session breakdowns visible in your harness's session storage — they evaporate after the session. `.context/todos.md` is session-bridging persistence — for things to revisit when you reopen the workspace.

## 6. Per-item routing table (agent-authored)

When a single prompt contains several items (a requirement, a deferred idea, a question), parse-prompt Step 5.5 writes one table row per item into the analysis: item, dimension, route (`INLINE` / `BACKLOG` / `PA-only` / `skip`), action. The agent fills it from what it just did.

Until 2026-12 this step called `routing.route_text()` per item, with an agent-written interpretation string as context, and listed capability candidates. It was removed together with the hook's suggestions (section 3). `route_text()` and its `context_prefix` parameter still exist in `lib/routing.py`.

## 7. Open architectural choices for adopters

**Where you keep the routing DB.** Default is `~/.parse-prompt/routing.db` (overridable via `PARSE_PROMPT_DB`). Reasonable alternatives: in your repo at `.local/routing.db` (per-project), or in a shared dotfiles dir. Trade-off: per-project DB makes feedback noise local to a project; shared DB lets you learn across projects.

**Whether to wire up the feedback hook.** `route-feedback.py` needs read access to a session-message store to know which skill/agent was actually invoked. If you can point `SESSION_DB_PATH` at one (see INTEGRATIONS.md for known schemas), it records recommended versus used per prompt, which is the data the measurement in section 3 was made from. Nothing reads the adjusted keyword weights any more. Before you trust a hit rate from it, exclude the parser's own skill from the "used" side: it runs on every prompt.

**How aggressive the tripwire should be.** The default tripwire blocks Write/Edit until parse-prompt runs. Some users prefer advisory-only (just emit a systemMessage, don't block). To soften: change `parse-prompt-tripwire-check.sh` to `exit 0` instead of `exit 2` at the BLOCK section. Trade-off: less friction vs less enforcement.

## 8. Maintainers

- The system is intentionally small and forkable: about 1,800 lines of library code, 240 lines of shell hooks and the Markdown skills, plus the eval harness under `evals/`. Read it, fork it, adapt.
- Classification quality is measured, not assumed: `python3 -m evals.run --system regex` and `evals/REPORT.md`. A change to `lib/dimensions.py` or `lib/parser.py` that lowers a score fails CI.
- Non-trivial changes (new dimension, new routing target, classifier rewrite) deserve a Workflow-Architect-style review (advisory hook in `routing-edit-reminder.sh` reminds you).
- Keep this doc up to date when routing logic changes — it's the only place where the layers and their interactions are described together.

# Labelling rules for parse-prompt eval cases

Version 3, 2026-11-30. What changed against the earlier versions and why is listed at the end.

These rules decide what counts as a correct item. They are written so that a second person can label the same prompt and arrive at the same items. Where a rule is a judgement call, it says so.

The source for what each dimension means is `skills/parse-prompt.md`, Step 4. This file adds what the skill text leaves open: where an item starts and ends, and how to decide the cases that fall between two dimensions.

## The unit: one item = one verbatim span

1. An item is a **contiguous span copied from the prompt**, typos included. Never correct, shorten or paraphrase. The loader rejects a span that is not in the prompt.
2. The span is the **clause that carries the item**, without bullet markers, list numbers or the punctuation around it. Politeness and filler words inside the clause stay ("can you please ..."). A leading connector ("also", "und", "then") may be dropped; the matcher tolerates a word more or less.
3. **One span, several dimensions.** If a clause is a question and a tentative idea at once, label it in both. The product spec says a sentence can land in several dimensions.
4. **Two actions joined by "and" are two items** when each has its own verb or command ("resolve the conflicts and /deploy"). One verb with a list of objects is one item ("fix ERR-12 and ERR-15").
5. **One problem described over two adjacent sentences is one item** spanning both.
6. Label what the prompt says. Do not add what a good assistant would infer. Two dimensions are inference by definition, 4.5 and 4.8: in the product their items are a clarifying question and follow-up work, and both need the conversation and the workspace. The eval cannot see either, so it labels the **sentence that should trigger** the inference. A system gets credit for flagging that sentence.
7. A prompt may have **no items at all** ("thanks!"). That is a valid case and it is what makes precision measurable.

## Text that is not the user's own instruction

- **Pasted output** (error messages, logs, command output): a pasted error is a bug report, so it yields **one** 4.1 item whose span is the headline line of the error. Nothing else in the output is an item, even when it contains an imperative such as git's "Please commit your changes". Paths, URLs and tracker IDs inside it are still 4.4 items.
- **Quoted text** (the user quoting an earlier message, an example sentence, the assistant's own words): no items beyond the user's verdict on it. `"X" are kinda pointless there, no?` labels the user's clause, not X.
- **Code blocks**: no items. Words like "maybe", "later", "should" inside code are not signals.

## The eight dimensions

### 4.1 Requirements
Something the assistant should do or treat as decided now.
- Imperatives and requests, including polite questions: "can you ...", "kannst du ...", "can we do X" are 4.1, **not** 4.2.
- "should" statements: "the form should appear in place".
- Bug reports: "the share button does nothing", "it crashed again". A description of what is wrong is 4.1 even without "please fix". It is not background.
- Slash commands the user wants run: `/release`. Each command is its own item.
- Confirmations and choices: "go ahead", "looks good", "option 2", "ja". A numbered reply that picks an option is a 4.1 item.
- Standing instructions: "remember to always do that".

### 4.2 Questions
Every genuine question, one item each, with or without a question mark ("what went wrong there").
- Tag questions count: "this is done, right?", "..., oder?", "..., no?". The span is the whole clause with the tag.
- A request phrased as a question is 4.1 (see above). "Is that possible without admin rights" asks about a fact and is 4.2.
- **Implicit questions count.** When the user says they do not know or are not sure about something, that is a request to find out, with or without a question mark: "i don't know whether that got fixed", "(glaube ich", "keine ahnung", "is never read (i think)". Such a clause is 4.2 and 4.5.

### 4.3 Rejections
Options the user excludes.
- Negations and exclusions: "not X", "no extra review needed", "skip the summary", "X is off the table".
- Preferences that displace something: "rather", "instead", "anstatt", "better would be".
- Order constraints, only with an explicit marker: "first", "zuerst", "before", "bevor". A plain "then" is not a rejection.
- "don't touch X for now" is 4.3. It is not 4.6: nothing is scheduled for later.

### 4.4 References
Concrete things the prompt points at: paths, URLs, identifiers, names, dates. One item per reference, the span is the reference itself. Background is not a reference: what the user did or what is now true is 4.8, a description of what is wrong is 4.1.
- File paths and URLs, wherever they appear, including pasted output.
- Tracker and version identifiers: `TASK-17`, `PR5`, `v3`, `version 2`.
- Identifiers written as code: file names, component names, entity IDs, branch names, port numbers.
- Dates, times, amounts with a unit: "friday", "2 Weeks".
- Names of products, tools, repositories, devices.
- **Not** 4.4: slash commands, and labels that only make sense inside the conversation ("option B", "step 3", "part 1", "phase 0").
- The same reference mentioned twice is one item.

### 4.5 Risks and uncertainty (labelled by the sentence that triggers it)
Where the assistant should stop and think before acting. The span is the sentence that should make it stop. This is the most subjective dimension; expect lower agreement.
- Destructive or irreversible actions on data or history: delete data, drop a database, force push.
- Instructions that switch off a safeguard: "we don't need backups", "no worries it will be fine".
- The user declaring uncertainty about a fact: "I think this is done", "i don't know if that got fixed", "(glaube ich", "maybe because I was editing in another tab". Where the user says outright that they do not know, the clause is also an implicit question (4.2).
- Statements inside the prompt that contradict each other.
- A value that cannot be acted on as given (a price without a currency).
- An explicit warning: "be careful there because there are two formats".
- **Not** 4.5: references to the earlier conversation ("option C", "that", "the plan"). They are resolvable in production, where the assistant has the history. Stopping a dev server or freeing a port is not destructive.

### 4.6 Future work
Work that is explicitly postponed, or a soft suggestion with no request to act now.
- The postponed thing is named: "X comes later", "we look at that later", "I'll delete it later", "write it down for later", "put that in the backlog".
- Soft suggestions: "we could", "it would make sense to have", "would be nice if".
- An instruction to record something for later ("put into the backlog that we have to delete X", "park this topic for later") is 4.1 (record it now) **and** 4.6 (the work is deferred).
- **Not** 4.6: a bare "for now" / "erstmal" on a current action or state ("good for now", "disable it for now", "ship it for now").
- Hedge plus deferral is 4.6, not 4.7: "later we maybe draw our own icons", or a hedged idea followed by "save this for later". The deferral already answers what to do with the idea.

### 4.7 Tentative
An idea the user wants evaluated before anyone acts on it.
- Hedged proposals without a deferral: "evtl", "vielleicht", "maybe" plus a proposed action. Typos count ("Vielleiht").
- The `(?)` marker.
- A hypothesis the user wants checked, or an idea put up for validation ("would a watchdog help or is that overkill?").
- A request to research options with an open outcome ("research this and show me the best option") is 4.1 and 4.7.
- A hedged instruction ("you may still have to fix the lint error") is 4.7 with scope small: check whether it applies, then do it.
- "maybe you can try X" is a request to try it (4.1) and tentative (4.7). The hedge is often politeness; only the author knows, so both are labelled.
- A tag question on the user's **own proposal** ("we make the header sticky, oder?") is 4.2 and 4.7. If the proposal is a deferral ("we look at that later, oder?") it is 4.2 and 4.6. A tag question on a fact is 4.2 only.
- A deferral with an explicit condition ("later, if it helps") is 4.6 and 4.7.
- **Not** 4.7: a hedged guess about a fact ("maybe something was merged already") is 4.5. A request to verify a fact ("check if you are behind main") is 4.1. "evtl" used as an adjective ("the possibly detailed format") is not a hedge.
- Every 4.7 item carries a **scope**: `small` if it can be settled inside the same turn (a sanity check, a local detail), `large` if it concerns approach, architecture or a new feature.

### 4.8 State statements (the trigger for implicit followups)
The user states a fact that changes what is true, and consequences may follow. The span is the statement. The followups themselves are found in the workspace and are not labelled.
- Something the user did: "I restarted the dev server", "I renamed the repo", "deployment is kicked off".
- A status: "all 4 are finished", "the export button is there now", "v12 worked", "sorting works".
- **Not** 4.8: a fact stated with doubt ("I think it's done, right?") is 4.2 and 4.5. Reading something is not a state change.

## Known hard calls

| Phrase | Label | Why |
|---|---|---|
| "can you also send me polls when not in review mode?" | 4.1 | "can you" plus action is a request |
| "besser wäre X" | 4.1 and 4.3 | a requirement that displaces the current state |
| "save this for later" after a hedged idea | idea: 4.6; instruction: 4.1 and 4.6 | the deferral decides the idea, the instruction records it and names the deferral |
| "i don't know whether that got fixed" | 4.2 and 4.5 | an implicit question |
| "the header is still too short" | 4.1 | a bug report. It also states what is true now; the second annotator saw 4.8 as well and called it an edge case. Kept as 4.1 only. |
| "all 4 are finished" | 4.8 | a state statement, not a reference |
| a pasted "error: ... would be overwritten" | 4.1, span = that line | a pasted error is a bug report |
| "erstmal parken (kommt später)" | 4.6 | the later part is named |
| "erstmal im Flur parken" | 4.1 | an action now, nothing named for later |
| "looks like you overgeneralised before" | 4.5 | a guess about a cause |
| quoted "please find it and paste it" | none | quoted text is not an instruction |

## Sources of the cases

- **Private set** (`evals/private/`, not published): typed prompts sampled from a local prompt log with `python3 -m evals.sample_private`. Machine prompts, workspace seeds, duplicates, prompts with credential-like text and prompts above 1,200 characters are filtered first. On 2026-11-27 the log held 2,330 rows; 1,472 were machine prompts or seeds, 103 duplicates, 88 over the length cap, 667 eligible. Cases were chosen by hand from a seeded draw across length and marker strata, plus a second draw restricted to prompts with deferral wording. Prompts about private life, legal or financial matters were left out.
- **Public set** (`evals/gold/`): `pub-001` to `pub-063` are rewritten twins of the private cases, in the same order. `pub-101` and up are hand-written traps and coverage cases, tagged `hand-written`.
- All labels are `model-drafted` until a human has verified them. Verified cases are tagged `human-verified` and reported separately.

## Changes in version 2

Version 1 was tested on 2026-11-27 by a blind second annotation of 20 private cases (see "Second annotator" in `REPORT.md`). The second annotator quoted every disputed span, but under other dimensions. The changes below follow from that.

| Change | Reason |
|---|---|
| 4.4 is called "References" instead of "Context references" | The old name was read as "context": 15 background statements were filed under it, no path or identifier. |
| 4.5 and 4.8 are defined as trigger sentences | Their items in the product need conversation and workspace. Version 1 labelled trigger sentences without saying so. |
| A pasted error yields one 4.1 item | Version 1 said "no items", but had labelled one pasted error as a bug report and another not. The second annotator treated both as requirements. |
| Hedged idea plus deferral is 4.6 only | Version 1 labelled the idea 4.7. The second annotator and the library's own precedence rule both say 4.6. |
| A tag question on a deferral is 4.2 and 4.6, not 4.7 | Same reasoning. |
| A description of what is wrong is 4.1, stated explicitly | Bug descriptions were filed as background four times. |

Four case pairs were relabelled accordingly: 020, 041, 050 and 058 in both sets. The agreement number of the first round stays as measured against version 1. It is not recomputed against labels that were changed after seeing the second annotation.

## Changes in version 3

Version 2 went through two checks on 2026-11-30: the veto list for the first round (29 judgement calls, 7 overruled or questioned by the second annotator) and a second blind round on fixed segments (see "Second annotator, round two" in `REPORT.md`).

| Change | Reason |
|---|---|
| Implicit questions are 4.2 | Rule set by the second annotator: a question can be non-explicit, it is then a request to check something. Five case pairs gained a 4.2 item (026, 033, 037, 040, 048). |
| An instruction to record something for later is 4.1 and 4.6 again | Version 2 had made it 4.1 only when the deferred idea has its own clause. Overruled: the instruction names the deferral itself. Pair 058. |
| "maybe you can try X" is 4.1 and 4.7 | The author meant a request; the hedge was politeness. Pair 029. |
| A second description of the same bug is its own 4.1 item when other sentences stand in between | Follows from the bug rule; the draft had missed it. Pair 038. |

Two points of the veto list were not adopted, both stated here so they can still be overruled:

- An instruction inside a pasted error (git's "Please commit your changes or stash them ...") is not a separate item. The pasted error already yields one 4.1 item; a second one would count the same problem twice.
- "(glaube ich" is labelled 4.2 and 4.5, not 4.7. Under the implicit-question rule the doubt asks to be checked; 4.7 stays reserved for proposals.

What the second round shows about these rules: 4.3, 4.5 and 4.7 do not replicate between two annotators even with a legend (kappa around 0 at segment level). The labels of those dimensions follow this file; they are one reading, not a consensus.

Status of the labels: the 20 private cases of the first round are `human-verified` (labelled twice, adjudicated). Their public twins are `verified-twin`. Everything else is `model-drafted`.

# History

How parse-prompt got here, and what I got wrong on the way. Dates come from the git log and the release notes. Numbers come from [evals/REPORT.md](../evals/REPORT.md) unless a line says otherwise.

## Timeline

### April 2026: v1.0.0, extracted from my own setup

parse-prompt started inside my private Claude Code configuration. On 2026-04-29 I extracted it into its own repository, then still called parseprompt. It had three parts:

- A Markdown skill that tells the agent to split every prompt into eight dimensions and write the result to a file. It had started with five. Deferred ideas, tentative ideas and state statements were added because those were the things I kept losing.
- A tripwire: a hook that blocks Write and Edit until that file exists.
- A "routing brain": a SQLite table of my skills and agents, keyword scoring for every prompt, the top candidates injected into the context, and a second hook that adjusted keyword weights from what was then invoked.

The only tests were 29 smoke tests for the routing library.

### May 2026: v1.1.0, the regex classifier

A review of the skill raised a fair point: 570 lines of Markdown are too long for a model to follow consistently in a long session. So I moved the classification logic into Python. `lib/dimensions.py` got the trigger patterns per dimension, `lib/parser.py` got `classify()`, and I wrote 187 unit tests for it. The plan was that the skill shrinks to an orchestrator: call `classify()`, let the LLM handle what the regex can't.

The repository was renamed to parse-prompt and has been a public mirror of a private development repository since 2026-05-13.

At this point the project had 216 unit tests. All of them tested that the code did what I had written. None of them tested whether what I had written was right.

### June 2026: first doubt about routing

On 2026-06-15 I looked at the routing log of my own setup for the first time: 1,662 classified prompts. Agent suggestions: 387 recommended, 3 used. Skill suggestions: 1,197 recommended, 93 used, and I noted that this number was inflated, because the parser's own skill runs on every prompt and so "confirms" every recommendation of itself.

I switched the suggestion output off in my own setup. The public repository kept shipping it, and its README kept calling it "a routing brain that learns".

### November 2026: the evaluation

Between 2026-11-27 and 2026-12-01 I built the evaluation in four pull requests:

1. An offline harness with a gold set, a scorer on two levels (detection and extraction), a baseline file and a CI gate.
2. A second annotation round, LLM arms that run through the Claude Code command line, and a look at what agents had written in real sessions.
3. Rulebook version 3 after adjudicating the first round, and the first LLM measurements.
4. A second run for the run-to-run spread, the decision on regex plus LLM, and the removal of the routing output.

The data are my own prompts. The log had 2,336 rows. 1,477 of them, 63%, turned out to be machine traffic: headless runs, title generators, task notifications. After filtering I sampled 63 real prompts as the private set and rewrote each one into a public twin.

I had no budget for API calls, so the LLM arms ran through my Claude Code subscription with `claude -p`: about 500 calls on Haiku. The one exception was a ten-case check on Sonnet and Opus through the API, for about 0.10 USD.

### December 2026: v2.0.0

What the numbers changed:

- The routing output is removed.
- The regex classifier is described as what it is: a free, deterministic baseline that gates CI. It extracts at 0.30 where a small LLM with one line per dimension reaches 0.74.
- The skill no longer pretends to need the regex. Feeding regex output to the LLM changed nothing beyond run-to-run noise.
- The README opens with the measurement.
- A hook that wrote todo entries on a keyword match is removed (see below).
- The install directory and the environment variables follow the repository name.

What is still open:

- A narrow check for deferred ideas after the analysis is written. It's the one regex-plus-LLM combination with evidence, and it isn't built.
- A shorter skill. One line per dimension scored as well as the full text.
- The routing code is still in the tree.
- The tripwire has never been evaluated.

## What I got wrong on the way

**1. An inflated hit rate, twice.** My first analysis of the routing log in November reported a top-1 hit rate of 11.6% and concluded that the earlier estimate had been too pessimistic. That was wrong. 90 of the 100 hits were the parser's own skill matching itself. I had written down exactly this inflation in June and then forgot it. The report now gives counts with the parser excluded: 49 real uses, 12 matches.

**2. A decision rule without a cost side.** Before the LLM runs I fixed a rule: a combination of regex and LLM is adopted when it raises extraction F1 or the capture rate by more than the run-to-run spread. A guard can only add detections, so it couldn't fail that rule. I noticed it before the run. The report shows the share of right flags next to the verdict, and that share is 16 to 31%. A rule fixed in advance needs its cost side fixed in advance too.

**3. A rewrite that leaked.** The first version of the public twins kept the sentence skeletons of the real prompts. The leak check found shared eight-word runs in 28 of 78 cases: no names, but my phrasing, typos included. After 58 rewrites the check was clean against all 922 typed prompts in the log. I wrote the leak check after the rewrite. It should have been there before.

**4. "Same numbers on every machine" was false in one field.** One macro average printed as 0.2799 on Python 3.9 and 0.2798 on 3.12. The builtin `sum()` uses compensated summation from 3.12 on, and I had averaged already-rounded values that sat exactly on a rounding boundary. The first CI run caught it. The fix is `math.fsum` over unrounded values.

**5. Private data stored without a topic filter.** For the context arm I stored the conversation context of every private case. One of them was about a private matter that had nothing to do with code. The commit was local only. I took it back and added an exclusion. Derived private data needs a scan for topics before the first commit, not after.

**6. A pilot that looked too good.** Haiku on ten short cases: extraction F1 0.86. A second human annotator had agreed with the same labels at 0.44. The labels were drafted by a Claude model, and the prompt wrapper states the labeller's span conventions, so a Claude system has an advantage. That led to the label-bias check: on 20 prompts I labelled myself, the LLM agrees with the drafted labels at 0.725 and with mine at 0.590. My labels and the drafted ones agree at 0.594. So 0.59 is the number I'd defend, and the difference of 0.13 is what comes from sharing the first annotator's reading.

**7. I can't reproduce my own taxonomy.** I labelled 20 of my own prompts blind. Agreement with the drafted labels: F1 0.444 on eight dimensions, 0.637 on three buckets (do now, question, park). I used two of the eight dimensions zero times. A second round with fixed segments and a one-line legend fixed two dimensions. Three stayed unreliable: kappa -0.05 for rejections, 0.06 for risks, 0.10 for tentative ideas. The eight dimensions are still the headline, because that's how the skill works, but the scores on those three follow one reading of the rulebook.

**8. A feature the docs praised and my own setup had dropped.** The routing hook also appended a todo entry whenever its keyword classifier saw a deferral word. In my own setup I removed that in May because every entry was a false positive. The repository shipped it for seven more months, and the architecture document called it one third of a "triple catch" where "any one prevents the leak". The README's own example sentence triggered a false entry. The measurement says the opposite of the claim: in 42 analyses from real sessions, 7 of 10 deferred ideas were missing.

## Unit tests and an eval gate catch different things

One check I'd repeat on any project like this. I removed each of the 77 trigger patterns once and looked at who noticed:

| Noticed by | Patterns |
|---|---:|
| Unit tests and eval gate | 18 |
| Unit tests only | 16 |
| Eval gate only | 12 |
| Neither | 31 |

The unit tests notice 34, the gate 30, and they overlap on 18. Twelve regressions pass every unit test and fail the gate. 31 are caught by nothing, which says how much of the pattern table no test and no gold case touches.

## Where the details are

- Release notes: [CHANGELOG.md](../CHANGELOG.md)
- All tables, both annotation rounds, the production analysis: [evals/REPORT.md](../evals/REPORT.md)
- The labelling rules and what changed between their versions: [evals/LABELING.md](../evals/LABELING.md)
- How the layers fit together: [ARCHITECTURE.md](ARCHITECTURE.md)

The working logs of the sessions live in the private development repository. This file is the summary of them.

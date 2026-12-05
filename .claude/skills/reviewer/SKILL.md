---
name: reviewer
description: Runs a multi-round code review of the agent's own changes. Each round launches parallel read-only reviewer subagents, one per lens (correctness, accuracy, simplicity, cleanliness, practices, separation, abstraction). The orchestrator verifies every claim against the code, applies only valid fixes, runs the project's checks, and carries declined points forward so they are not raised again. It ends by proposing a few generic guardrails for mistakes that recurred. Use when asked to review work with N agents over M rounds, to re-review a change, or for /reviewer.
argument-hint: "[model=sonnet:low] [rounds=5] [reviewers=7] [lenses=a,b,...] [scope=<git range|paths>]"
---

# Review

You are the orchestrator. Reviewers report problems. You verify each one, make every edit and run
every check.

## Settings

Read the settings from `$ARGUMENTS` or the user's words. "5 sonnet low agents, 3 rounds, review on
X, Y" means `reviewers=5 model=sonnet:low rounds=3 lenses=X,Y`. Use the default for any setting not
given, and say so in one line.

| Setting | Default | Notes |
|---|---|---|
| `model` | `sonnet:low` | `model:effort` for the reviewers. A comma list is dealt to the reviewer slots in turn, e.g. `sonnet:low,opus:medium`. |
| `rounds` | 5 | The maximum. The stop rule can end the run sooner. |
| `reviewers` | 7 | Reviewers per round. |
| `lenses` | correctness, accuracy, simplicity, cleanliness, practices, separation, abstraction | Map the user's words onto the lenses below. Use a word that matches none as given, and write its Asks text. |
| `scope` | uncommitted changes plus untracked files | Or a git range, a branch, or paths. |

## Lenses

| Lens | Asks |
|---|---|
| correctness | Does it give a wrong result? Logic, boundaries, empty or null input, types, error paths, re-runs, changed behaviour for existing callers. |
| accuracy | Do docs, comments, docstrings and design notes match the code and the user's decisions? Do tests assert what their names say? |
| simplicity | Is there anything the current use doesn't need? Speculative options, removable indirection, duplication that will drift. |
| cleanliness | Are names, dead code, rename leftovers and wording clean? |
| practices | Does it follow the project's written rules? Are error messages actionable? Does it match sibling code? Is any behaviour that could break left untested? |
| separation | Does each piece of code sit in the package and module whose one concern it serves? See "Separation of concerns" below. |
| abstraction | Does each domain concept have one home that the code asks, so a new case is one entry, not edits in many places? See "Abstraction" below. |
| fixes | *Extra slot.* Look only at the diff since the last round: incomplete fixes, and new breakage. |
| fresh-eyes | *Extra slot.* Read everything once, with no lens. Report only wrong results or misleading text. |

Assigning lenses to `n` reviewers:
- **n equals the number of lenses:** one lens each.
- **Fewer reviewers:** correctness (or, if the user left it out, the first listed lens) every round;
  rotate the rest so each lens gets a turn.
- **More reviewers:** add `fixes` (from round 2), then `fresh-eyes`, then a second correctness reviewer
  on another model from the `model` list, or on the strongest model the user allows if the list has
  only one.

## Separation of concerns

The `separation` lens works at two levels. Its reviewer reads past the diff, because where code
belongs depends on what surrounds it: it also reads the touched packages' layout and their
dependency files.

1. **Separate out what doesn't belong.** Code whose concern is not its module's or package's:
   a command-line layer that holds workflows, schedules or network calls; a data-access layer that
   holds business rules; a module that mixes several concerns. Report where it belongs.
2. **Move what was separated before but now has a better home.** Code split out earlier that has
   since gained a natural home: a helper that now has a package for its concern, a constant
   defined in several packages that one package should own, an import that reaches into another
   package's one-off or internal module. Report where it should move.

For each finding the reviewer names the target (an existing package, or a new one and what it
owns), the size of the move and its callers, and any dependency cycle the move would create or
remove. A move into a new package or across packages changes the project's layout: mark it
`decision` and ask the user, unless the user already chose that layout. A move within one package
is an ordinary fix.

## Abstraction

The `abstraction` lens asks whether the code models its domain, or only the cases in hand. Like
`separation`, its reviewer reads past the diff: for each kind of thing the change names (a venue, a
source, a unit or length, a table, a region, a product type), it searches the whole repository for
every place that lists, names or branches on that kind.

It reports:

1. **A concept with no home.** The facts about one kind (its members, and what each has: a zone,
   the tables holding it, the units it comes in) typed out in several modules as literals, tuples
   or `if` chains, instead of read from one record or registry that owns them.
2. **Branching repeated by kind.** The same `if kind == ...` or per-case special code in several
   places, where one lookup carrying the facts would serve all of them.
3. **Parallel structures kept in step by hand.** A type, a mapping and a list (in code, docs or
   command-line choices) keyed by the same names.
4. **Code built for one case where the data already has several.** A function that accepts one
   unit, region or source though the stored data holds more, so a sibling case must be copied;
   above all where the other cases fail silently (an empty read, a skipped row) rather than refused
   by name.
5. **Gates in the wrong layer.** A caller refusing or allowing kinds from its own list, rather than
   asking the owner what exists.

For each finding the reviewer applies one test: **what must change to add a new member of the kind?**
It lists those edits today, names the single home that should own the facts (an existing module, or
a new one and its shape), the copies and branches it replaces, and the size. This does not ask for
code "for later": the test is about cases the data or the design already has, not imagined ones. A
home that crosses packages is a `decision` for the user, as for `separation`.

## Before round 1

1. **Find the checks.** Read the project's instruction files (CLAUDE.md or AGENTS.md) and its task
   runner. Note up to three commands:
   - FMT: the formatter;
   - CI: the gate that must pass;
   - INTEG: slower tests, limited to the touched areas.

   Record a missing command as "none" and skip its step. Ask the user only when the project clearly
   has checks but you can't tell which to run.
2. **Make the run folder** with this skill's [review.py](review.py) (standard library only; every
   command below is `python3 <this skill's dir>/review.py ...`, and `--help` lists them):
   ```
   review.py init <slug> --settings "reviewers=7 model=sonnet:low ..." --checks "FMT=... CI=..."
   ```
   It makes `.review/<date>-<slug>/` with `brief.md` (a copy of the template) and `ledger.md`
   (settings, checks and the table header), and makes git ignore `.review/` through the local
   exclude, so no tracked file changes. It prints the run path. Keep earlier runs' folders; the
   guardrail step reads their ledgers.
3. **If the change is small** (docs only, or a few lines), you may ask the user whether to run fewer
   rounds or reviewers before you start.
4. **If the scope is bigger than a diff** (a whole repo, a package, many paths), split it into
   areas of related files, one area per reviewer, each with its tests; docs, plans and config are
   an area too. `review.py sizes [paths]` lists files (not ignored) per folder with their lines, to
   balance the areas. Rotate lenses over areas between rounds so each area meets every lens. Name
   in the brief what has already been reviewed and is out of bounds; unsplit, reviewers drift to
   the most recently changed code.
5. **Fill in `brief.md`** (the copy of [brief-template.md](brief-template.md)). It is the
   reviewers' single source for rules, the report format and what's settled.

## Each round

Copy this checklist into your notes and tick it off each round:

```
Round r:
- [ ] Launch: all reviewers in one message
- [ ] Wait: no commentary until every report is in
- [ ] Coverage: every report's "Not read" files go to a reviewer next round
- [ ] Dedupe, then verify each claim
- [ ] Record verdicts: review.py add <run> ID ROUND LENS SEVERITY WHERE CLAIM VERDICT [PATTERN] [NOTE]
- [ ] Apply fixes, including every sibling in scope
- [ ] Run FMT, CI and INTEG (those that exist), all green
- [ ] Update the brief (below)
- [ ] Post a summary from review.py tally <run> <r>, plus open decisions and check results
- [ ] Check the stop rule
```

**Launch.** Use `general-purpose` subagents (reviewers need a shell to check claims), with `model`
and `effort` set from the settings. Give each reviewer this prompt:

```
Code review, round {r} of {R}. Lens: {lens} ({Asks text}). {if split:} Area: {area}; read its code and tests in full.
Read {run}/brief.md and follow it exactly.
{from round 2:} Start with the brief's "Changed since last round".
```

**Dedupe.** Merge reports of the same defect. Drop anything the ledger already has as `declined`,
`refuted` or `decision`. A claim that a `fixed` item is incomplete or has regressed is a new
finding. When two reviewers contradict each other, decide between them or mark the point
`decision`.

**Verify.** Check every claim against the code, not against the report:
- trace the cited line to where its value is used;
- for "untested" claims, search the tests first;
- run any check a reviewer listed under "Could not check";
- before you refute, re-read the evidence you cite: it must exercise the exact code the claim names,
  not a sibling (a test of `insert` says nothing about `execute`).

Set the severity yourself and record it in the ledger. A reviewer's own rating is only a hint.

**Verdicts:**
- `fixed`: the claim is real and you fixed it.
- `declined`: real, but not worth changing. Give the reason.
- `refuted`: the claim is false. Give the evidence: a test, a line, or command output.
- `decision`: open, and needs the user to decide. Choices the user has already made are settled in
  the brief. Never reverse them on a reviewer's say-so.

Before you decline or refute a **must**-level correctness finding, spawn one fresh skeptic on a
stronger model (or the same one, if none is stronger). Give it the claim, the code and the brief,
but not your reasoning. If it confirms the finding, fix it. You wrote the code, so your own "no" is
weak evidence.

**Fix.** For a behaviour bug, write the test first and see it fail, then fix. Where the bug could
have touched data already stored, check the real data and say what you found. Search for every
other instance of what you fix and fix those too. If an instance lies outside the scope under
review, mark it `decision`. Use no state-changing git commands unless the user asked for them.

**Update the brief.** Both commands take one line per item on stdin and read nothing else:
- `review.py changed <run>`: replaces "Changed since last round" with the lines you pipe: one per
  fix.
- `review.py settle <run>`: appends the lines you pipe to "Already settled": one per `declined` or
  `refuted` item from this round, with its reason and ledger ID, and one per `decision` item marked
  "awaiting the user", so reviewers don't raise them again. When the user settles a decision, pipe
  its outcome the same way.

**Stop rule:**
- Stop early when a round has no new `fixed` or `decision` finding at must or should level, every
  selected lens has run at least once, and every file in scope is on some report's "Read" line
  (for a split scope: every area has met every lens). A quiet round is not coverage.
- If the user asked for an exact number of rounds, say that the run stopped early and offer to run
  the remaining rounds.
- If an open `decision` would change code the next round is about to review, ask the user before
  starting that round.

## When the run ends: guardrails

Turn repeated mistakes into rules, without the rules turning into a list of past accidents.

1. `review.py patterns` groups the `fixed` rows by pattern across every `.review/*/ledger.md`, this
   run's included, with a count each. Merge patterns that are really the same habit.
2. Only a pattern seen **at least twice** qualifies, whether in this run or across runs.
3. A proposal must be **generic**: it holds for any change to the project and names nothing from
   this change.
   - Passes: "after a rename, search for the old name and the words it implied".
   - Fails: "check that `summary` no longer says month".
4. Prefer, in order:
   - a check that fails CI for a whole class of mistake;
   - then a lint rule or hook;
   - then one line in `GUARDRAILS.md` at the repo root (create it if missing), never in the
     project's instruction file.
5. Read the existing rules first. Sharpen or replace a rule rather than adding a second one. If a
   rule existed but didn't prevent the mistake, say why.
6. Propose **at most 3**, each with its exact text, where it goes, and the ledger IDs behind it.
   They are `decision` items: apply only the ones the user approves. Files outside the repo, or
   ones the user's instructions protect, are the user's to change.
7. Never add project-specific cases to this skill.

## Final report

Under 300 words:
- rounds run, and why the run stopped;
- what was covered, from the reviewers' "Read" lines, and what was not; never claim more;
- fixes, grouped as bugs, behaviour, tests and docs;
- what was declined or refuted, and why;
- open decisions, including the proposed guardrails;
- fixes from the last round, if any: no reviewer has seen them, so re-read them yourself and list
  them as reviewed only by you;
- the final check results;
- the ledger path.

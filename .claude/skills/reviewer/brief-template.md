# Review brief: {change name}

<!-- Filled once per run by the orchestrator. Keep it under about 80 lines, and never paste a
secret. -->

## The change

- Repo {path}, branch `{branch}`. Scope: {the uncommitted changes (`git diff` plus untracked files)
  | a git range | paths}.
- Read first: {the project's instruction file} and `GUARDRAILS.md` (if it exists), then {the
  design note or plan, if any}. The decisions recorded there are settled.
- What it does: {2-4 sentences}.
- Key files: {path: role, one line each; include a sibling to compare against, if there is one}.
- {if the scope is split:} Areas: {letter: paths, one line each}. Already reviewed, out of bounds:
  {paths}.

## Facts already verified

- {a fact a reviewer couldn't check cheaply} ({its source})

## How to check a claim

- Allowed: {the unit-test or lint command}; scratch scripts in {temp dir}, run with {the project's
  interpreter}; reading {data paths}.
- Not allowed: editing files, changing git state, {anything that writes to shared state}, and
  reading {secret paths}.

## What to report

Report only real problems in the scope (for a diff: ones it introduces or makes worse). Don't
report:
- anything a linter, formatter or type checker catches;
- style preferences;
- general wishes the project's rules don't ask for;
- anything under "Already settled".

Severity:
- **must**: a wrong result, lost or corrupted data, or a broken project rule.
- **should**: a misleading doc or comment, a real behaviour left untested, or a kind whose facts
  are typed out in several places, so that a new member takes edits in many places or fails
  silently.
- **nit**: everything else.

## Report format: at most 300 words

If nothing reaches must or should level, start with `Nothing to fix.`, then list at most 3 nits, one
line each.

Otherwise, list findings most severe first:

```
[must|should|nit] path:line: what is wrong
  Fails when: the inputs or state, and the wrong result
  Fix: the smallest change
  Checked by: ran <command> | read <path:line>
  Pattern: <the general habit behind the mistake, naming nothing from this change> (omit if none)
```

Optional at the end:
- `Could not check:` claims you couldn't settle, and what would settle them.

Always last, even after `Nothing to fix.`:
- `Read: <every file you read in full>`
- `Not read: <files in your scope you skipped or only skimmed>` (or `none`)

## Changed since last round

- (round 1: nothing yet)

## Already settled (do not raise again)

- {point}: {reason or evidence} ({ledger ID})

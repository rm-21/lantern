# CLAUDE.md

Working rules for AI agents in this repository. Kept short because it is read every session.

## Where to look first

- **What Lantern is, every decision, and the build order:** [DESIGN.md](DESIGN.md). Read the parts
  your work touches before starting. Its decisions are settled; propose a change to it rather than
  working around it.
- **Rules learned from reviews:** [GUARDRAILS.md](GUARDRAILS.md).

## Process

- Never work directly on `main`. Use a branch.
- Commit only when the user asks. `/ship-pr` commits, opens the PR and merges.
- Build for the use case in hand, not for ones that may come: no code, option or abstraction "for
  later". Create a module or folder when work on it starts, not before.
- `just fmt` then `just ci` after every code change. Do not hand over work that fails `just ci`.
- When behaviour changes, update DESIGN.md (and README.md if commands change) in the same change.

## Hard rules

- **This repo is public.** No secrets, tokens, real hostnames, domains or personal details, in code,
  tests, fixtures or docs. Use `example.com`, `<domain>` and RFC 5737 addresses.
- **Servers listen on `127.0.0.1` only**, in development and in tests.
- **Nothing in Lantern calls a model** (DESIGN.md §1).
- **Do not install machine tools** (`uv`, `just`, `node`, anything via apt or snap). Ask.
- Deployment lives in dotfiles, not here. Say what should change there; don't edit it.

## Code conventions

- Python 3.14. Fully typed; no `Any`. PEP 695 syntax for aliases (`type X = ...`) and generics.
- Datetimes are always time-zone aware, stored in UTC. Naive datetimes are a lint error.
- Public modules, classes and functions have Google-style docstrings.
- Dependencies point one way (DESIGN.md §11): `cli` and `service` use the rest; `check` and `site`
  read through `space` and never import each other; `check` has no network; only
  `forge/github.py` talks to GitHub; nothing imports `cli` or `service`, except `cli` importing
  `service` to start it.
- One home per concept: ids, paths, pages and heading slugs live in `space.py` and are used by both
  the checker and the renderer. Never re-implement one.
- Error messages say exactly what to fix (file, line, rule, the fix).
- `uv add` / `uv run`, never `pip`.
- A suppression (`# noqa`, `# ty: ignore`) names its rule and says why.

## justfile

It is the list of entry points, not a place for logic. Add a recipe only if a person, a timer or CI
runs it repeatedly, keep it to a line or two that calls a tool, and give it a one-line description.

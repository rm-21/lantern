# lantern's entry points. Keep this file small: a recipe exists only if a person, a timer or CI runs
# it repeatedly, and it only calls a tool. Anything with logic belongs in typed Python.

set shell := ["bash", "-euo", "pipefail", "-c"]

# uv is installed per user; timers and non-interactive shells do not have it on PATH otherwise.
export PATH := home_directory() / ".local/bin:" + env("PATH")

[private]
default:
    @just --list --unsorted

[doc('Install the package and the dev tools into .venv')]
install:
    uv sync --all-extras --all-groups

[doc('Format code and sort imports (the only recipe that edits files)')]
fmt:
    uv run ruff check --select I --fix
    uv run ruff format

[doc('Check formatting, lint rules and types without changing anything')]
lint:
    uv run ruff format --check
    uv run ruff check
    uv run ty check

[doc('Run tests, in parallel on up to 16 cores, e.g. just test -k checker')]
[positional-arguments]
test *args:
    uv run pytest -n auto --maxprocesses=16 "$@"

[doc('Everything that must pass before work is merged: lint, then tests')]
ci: lint test

[doc('Run the lantern CLI, e.g. just lantern check')]
[positional-arguments]
lantern *args:
    @uv run lantern "$@"

# Claude Code's sandbox leaves an empty .claude/.cc-writes in each folder a session starts in.
[doc('Remove tool caches, bytecode and empty agent-sandbox folders (keeps .venv; rebuild that with just install)')]
clean:
    rm -rf .ruff_cache .pytest_cache
    find . -name __pycache__ -not -path './.venv/*' -prune -exec rm -rf {} +
    find . -not -path './.venv/*' \( -name .cc-writes -o -name .claude \) -type d -empty -delete

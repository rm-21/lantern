#!/usr/bin/env python3
"""The /reviewer skill's bookkeeping, so the orchestrator never rewrites it by hand.

Run from anywhere inside the repo, with the system's python3 (standard library only):

    review.py init <slug> --settings "..." --checks "..."   make the run folder; prints its path
    review.py sizes [path ...]                               files per folder (not ignored), with lines
    review.py add <run> ID ROUND LENS SEVERITY WHERE CLAIM VERDICT [PATTERN] [NOTE]
    review.py changed <run> < lines                          replace "Changed since last round"
    review.py settle <run> < lines                           append to "Already settled"
    review.py tally <run> <round>                            the round's verdicts by severity
    review.py patterns                                       fixed rows' patterns, all runs, counted
"""

import argparse
import datetime
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

COLUMNS = ("ID", "round", "lens", "severity", "where", "claim", "verdict", "pattern", "note")
VERDICTS = ("fixed", "declined", "refuted", "decision")
SEVERITIES = ("must", "should", "nit")
CHANGED = "## Changed since last round"
SETTLED = "## Already settled"
TEMPLATE = Path(__file__).with_name("brief-template.md")


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def _root() -> Path:
    return Path(_git("rev-parse", "--show-toplevel"))


def init(slug: str, settings: str, checks: str) -> Path:
    """Make ``.review/<date>-<slug>/`` with a brief from the template and an empty ledger.

    The folder is ignored through the repo's local exclude, so no tracked file changes.
    """
    root = _root()
    run = root / ".review" / f"{datetime.date.today().isoformat()}-{slug}"
    run.mkdir(parents=True, exist_ok=True)
    if subprocess.run(["git", "-C", str(root), "check-ignore", "-q", ".review"], check=False).returncode:
        exclude = root / _git("-C", str(root), "rev-parse", "--git-path", "info/exclude")
        exclude.parent.mkdir(parents=True, exist_ok=True)
        text = exclude.read_text() if exclude.exists() else ""
        exclude.write_text(text + ("\n" if text and not text.endswith("\n") else "") + ".review/\n")
    brief = run / "brief.md"
    if not brief.exists():
        shutil.copyfile(TEMPLATE, brief)
    ledger = run / "ledger.md"
    if not ledger.exists():
        ledger.write_text(
            f"# Ledger: {slug}\n\nSettings: {settings}\nChecks: {checks}\n\n"
            f"| {' | '.join(COLUMNS)} |\n|{'---|' * len(COLUMNS)}\n"
        )
    return run


def sizes(paths: list[str]) -> list[tuple[str, int, int]]:
    """Tracked and untracked (not ignored) files grouped by folder: (folder, files, lines), largest first.

    ``paths`` are read from the current directory; folders are shown from the repo root.
    """
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    root = _root()
    listed = _git("ls-files", "-z", "--full-name", "--cached", "--others", "--exclude-standard", "--", *paths)
    for name in filter(None, listed.split("\0")):
        path = root / name
        try:
            lines = path.read_bytes().count(b"\n")
        except OSError:
            continue
        group = totals[str(Path(name).parent)]
        group[0] += 1
        group[1] += lines
    return sorted(((k, v[0], v[1]) for k, v in totals.items()), key=lambda row: -row[2])


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _need(path: Path) -> Path:
    if not path.exists():
        sys.exit(f"{path} is missing: pass the folder review.py init printed")
    return path


def add(run: Path, values: list[str]) -> None:
    """Append one finding to the ledger, checking its verdict and severity."""
    _need(run / "ledger.md")
    if not 7 <= len(values) <= len(COLUMNS):
        sys.exit(f"add takes {', '.join(COLUMNS)} (pattern and note optional)")
    row = dict(zip(COLUMNS, [*values, *[""] * (len(COLUMNS) - len(values))], strict=True))
    if row["verdict"] not in VERDICTS:
        sys.exit(f"verdict must be one of {', '.join(VERDICTS)}")
    if row["severity"] not in SEVERITIES:
        sys.exit(f"severity must be one of {', '.join(SEVERITIES)}")
    with (run / "ledger.md").open("a") as handle:
        handle.write(f"| {' | '.join(_cell(row[c]) for c in COLUMNS)} |\n")


def _rows(ledger: Path) -> list[dict[str, str]]:
    rows = []
    for line in ledger.read_text().splitlines():
        if not line.startswith("| ") or line.startswith(f"| {COLUMNS[0]} "):
            continue
        cells = [c.strip() for c in line.strip().strip("|").replace("\\|", "\0").split("|")]
        if len(cells) == len(COLUMNS):
            rows.append(dict(zip(COLUMNS, (c.replace("\0", "|") for c in cells), strict=True)))
    return rows


def _section(run: Path, heading: str, lines: list[str], *, replace: bool) -> None:
    brief = _need(run / "brief.md")
    text = brief.read_text()
    start = text.find(heading)
    if start == -1:
        sys.exit(f"{brief} has no {heading!r} heading: restore it from brief-template.md")
    body = text.index("\n", start)  # the heading line may go on, e.g. "(do not raise again)"
    end = text.find("\n## ", body)
    end = len(text) if end == -1 else end
    kept = "" if replace else text[body:end].rstrip("\n")
    added = "\n".join(f"- {line.strip().removeprefix('- ')}" for line in lines if line.strip())
    if replace and not added:
        added = "- (nothing changed last round)"
    new = (kept + "\n" + added).strip("\n")
    brief.write_text(text[:body] + "\n\n" + new + "\n" + ("\n" + text[end:].lstrip("\n") if end < len(text) else ""))


def tally(run: Path, round_: str) -> dict[str, dict[str, int]]:
    """The round's verdict counts per severity."""
    counts: dict[str, dict[str, int]] = defaultdict(lambda: dict.fromkeys(SEVERITIES, 0))
    for row in _rows(run / "ledger.md"):
        if row["round"] == round_ and row["severity"] in SEVERITIES:
            counts[row["verdict"]][row["severity"]] += 1
    return counts


def patterns() -> list[tuple[str, list[str]]]:
    """Every pattern behind a ``fixed`` row across all runs' ledgers, most frequent first."""
    seen: dict[str, list[str]] = defaultdict(list)
    for ledger in sorted((_root() / ".review").glob("*/ledger.md")):
        for row in _rows(ledger):
            if row["verdict"] == "fixed" and row["pattern"]:
                seen[row["pattern"]].append(f"{ledger.parent.name}:{row['ID']}")
    return sorted(seen.items(), key=lambda item: -len(item[1]))


def main() -> None:
    """Parse the command line and run one command."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init")
    p.add_argument("slug")
    p.add_argument("--settings", default="")
    p.add_argument("--checks", default="")
    p = sub.add_parser("sizes")
    p.add_argument("paths", nargs="*")
    p = sub.add_parser("add")
    p.add_argument("run", type=Path)
    p.add_argument("values", nargs=argparse.REMAINDER)  # a claim may start with "-"
    for name in ("changed", "settle"):
        p = sub.add_parser(name)
        p.add_argument("run", type=Path)
    p = sub.add_parser("tally")
    p.add_argument("run", type=Path)
    p.add_argument("round")
    sub.add_parser("patterns")
    args = parser.parse_args()

    if args.command == "init":
        print(init(args.slug, args.settings, args.checks))
    elif args.command == "sizes":
        for folder, files, lines in sizes(args.paths):
            print(f"{lines:>7} lines {files:>4} files  {folder}")
    elif args.command == "add":
        add(args.run, args.values)
    elif args.command in ("changed", "settle"):
        heading = CHANGED if args.command == "changed" else SETTLED
        _section(args.run, heading, sys.stdin.read().splitlines(), replace=args.command == "changed")
    elif args.command == "tally":
        for verdict, by_severity in tally(args.run, args.round).items():
            print(verdict, " ".join(f"{s}={n}" for s, n in by_severity.items()))
    else:
        for pattern, ids in patterns():
            print(f"{len(ids)}x {pattern}: {', '.join(ids)}")


if __name__ == "__main__":
    main()

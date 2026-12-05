"""The ``lantern`` command: argument parsing, output and exit codes (DESIGN.md §5)."""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from enum import IntEnum
from pathlib import Path, PurePosixPath
from typing import NoReturn, TextIO

from lantern import config, scratch
from lantern.check import Finding, Severity, check, load_manifest, overlay_tree

JSON_VERSION = 1

type SourceOf = Callable[[PurePosixPath], str]
"""Turns a path in the space into the file to show the reader: the source file in the project."""


class Exit(IntEnum):
    """The command's exit codes."""

    OK = 0
    ERROR = 1
    CHECK_FAILED = 2


class _UsageError(Exception):
    """The arguments don't parse; the message holds the usage and the problem."""


class _Parser(argparse.ArgumentParser):
    """An argument parser that raises on bad arguments, so they exit 1 rather than argparse's 2."""

    def error(self, message: str) -> NoReturn:
        raise _UsageError(f"{self.format_usage()}{self.prog}: error: {message}")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="lantern", description="Publish learning notes to Lantern and discuss them.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    check_parser = commands.add_parser("check", help="check the project's notes against the format")
    check_parser.add_argument("files", nargs="*", type=Path, help="files to check (default: every published file)")
    check_parser.add_argument("--json", action="store_true", help="print findings as JSON")
    return parser


def main(argv: Sequence[str], *, cwd: Path, out: TextIO, err: TextIO) -> int:
    """Run the command line.

    Args:
        argv: The arguments after the program name.
        cwd: The directory to run in.
        out: Where results go.
        err: Where errors go.

    Returns:
        The process exit code.
    """
    try:
        args = _parser().parse_args(argv)
    except _UsageError as problem:
        print(problem, file=err)
        return Exit.ERROR
    try:
        if args.command == "check":
            return _check(args.files, as_json=args.json, cwd=cwd, out=out)
    except config.ConfigError as problem:
        print(f"lantern: {problem}", file=err)
        return Exit.ERROR
    raise AssertionError(f"unhandled command {args.command}")


def _check(paths: list[Path], *, as_json: bool, cwd: Path, out: TextIO) -> int:
    project = config.load(config.find_project_dir(cwd))
    files = config.project_files(project)
    if not files:
        raise config.ConfigError(
            f"the project publishes no files: check root, include and exclude in {config.CONFIG_NAME}"
        )
    clone = scratch.clone_dir()
    tree = overlay_tree(clone if clone.is_dir() else None, project.name, files)
    if paths:
        # Resolve folders but not the file itself, so a symbolic link and its target stay apart.
        by_disk = {_unresolved_name(disk): space_path for space_path, disk in files.items()}
        scope = []
        for path in paths:
            space_path = by_disk.get(_unresolved_name(cwd / path))
            if space_path is None:
                raise config.ConfigError(
                    f"{path} isn't one of the project's published files: check root, include and exclude in "
                    f"{config.CONFIG_NAME}"
                )
            scope.append(space_path)
    else:
        scope = list(files)
    findings = check(tree, scope, load_manifest())

    def source(path: PurePosixPath) -> str:
        disk = files.get(path)
        return str(disk.relative_to(cwd, walk_up=True)) if disk is not None else str(path)

    errors = sum(finding.severity is Severity.ERROR for finding in findings)
    if as_json:
        _print_json(findings, source, out, errors=errors)
    else:
        _print_text(findings, source, out, errors=errors)
    return Exit.CHECK_FAILED if errors else Exit.OK


def _unresolved_name(path: Path) -> Path:
    return path.parent.resolve() / path.name


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _print_text(findings: list[Finding], source: SourceOf, out: TextIO, *, errors: int) -> None:
    for finding in findings:
        where = source(finding.path) + (f":{finding.line}" if finding.line is not None else "")
        print(f"{where}: {finding.severity} [{finding.rule}] {finding.message}", file=out)
        print(f"  fix: {finding.fix}", file=out)
    warnings = len(findings) - errors
    print("all good" if not findings else f"{_count(errors, 'error')}, {_count(warnings, 'warning')}", file=out)


def _print_json(findings: list[Finding], source: SourceOf, out: TextIO, *, errors: int) -> None:
    document = {
        "v": JSON_VERSION,
        "ok": not errors,
        "findings": [
            {
                "path": str(finding.path),
                "source": source(finding.path),
                "line": finding.line,
                "rule": finding.rule,
                "severity": str(finding.severity),
                "message": finding.message,
                "fix": finding.fix,
            }
            for finding in findings
        ],
    }
    json.dump(document, out, indent=2)
    out.write("\n")


def main_exit() -> None:
    """Entry point for the ``lantern`` script."""
    sys.exit(main(sys.argv[1:], cwd=Path.cwd(), out=sys.stdout, err=sys.stderr))

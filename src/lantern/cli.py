"""The ``lantern`` command: argument parsing, output and exit codes (DESIGN.md §5)."""

import argparse
import getpass
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from enum import IntEnum
from pathlib import Path, PurePosixPath
from typing import NoReturn, Protocol, TextIO

from lantern import VERSION, auth, config, git_repo, guide, improve, publish, scaffold, scratch, settings, space
from lantern.check import Finding, check, error_count, load_manifest, overlay_tree
from lantern.forge import github
from lantern.forge.base import AuthFailedError, Closure, ForgeError, NotFoundError
from lantern.service import app

JSON_VERSION = 1

type SourceOf = Callable[[PurePosixPath], str]
"""Turns a path in the space into the file to show the reader: the source file in the project."""


class Exit(IntEnum):
    """The command's exit codes."""

    OK = 0
    ERROR = 1
    CHECK_FAILED = 2
    AUTH = 3


class Terminal(Protocol):
    """The person at the keyboard, for the commands that must not run without one."""

    def confirm(self, question: str) -> bool:
        """Ask a yes-or-no question.

        Args:
            question: The question, without the ``[y/N]``.

        Returns:
            True only for a yes.
        """
        ...

    def secret(self, prompt: str) -> str:
        """Read a line without showing it.

        Args:
            prompt: What to ask for.

        Returns:
            What was typed.
        """
        ...


class _NeedsTerminalError(Exception):
    """A command that asks the person at the keyboard ran without a terminal."""


class _CommandError(Exception):
    """A command can't go ahead; the message says what to do."""


class _UsageError(Exception):
    """The arguments don't parse; the message holds the usage and the problem."""


class _Parser(argparse.ArgumentParser):
    """An argument parser that raises on bad arguments, so they exit 1 rather than argparse's 2."""

    def error(self, message: str) -> NoReturn:
        raise _UsageError(f"{self.format_usage()}{self.prog}: error: {message}")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="lantern", description="Publish learning notes to Lantern and discuss them.")
    parser.add_argument("--version", action="store_true", help="print lantern's version and stop")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    check_parser = commands.add_parser("check", help="check the project's notes against the format")
    check_parser.add_argument("files", nargs="*", type=Path, help="files to check (default: every published file)")
    check_parser.add_argument("--json", action="store_true", help="print findings as JSON")
    init_parser = commands.add_parser("init", help="propose lantern.yaml and front matter for the project's notes")
    init_parser.add_argument(
        "paths", nargs="*", type=Path, help="files and folders to take the notes from (default: every note found)"
    )
    init_parser.add_argument("--write", action="store_true", help="write them (default: only show them)")
    guide_parser = commands.add_parser("guide", help="print the format guide: what a note can hold, how to publish")
    guide_parser.add_argument("section", nargs="?", help="print only this section (the guide lists them at its end)")
    new_parser = commands.add_parser("new", help="create a note from the template")
    new_parser.add_argument("title", help="the note's title")
    new_parser.add_argument("--dir", help="the folder under root to put it in")
    new_parser.add_argument("--file", help="its file name (default: made from the title)")
    publish_parser = commands.add_parser("publish", help="check the project and publish it to the space")
    publish_parser.add_argument("-m", dest="subject", help="the commit's subject line")
    publish_parser.add_argument("--dry-run", action="store_true", help="check and show the changes; push nothing")
    publish_parser.add_argument("--takeover", action="store_true", help="take a folder another project owns")
    unpublish_parser = commands.add_parser("unpublish", help="remove a project's folder from the space")
    unpublish_parser.add_argument("--name", required=True, help="the folder to remove")
    feedback_parser = commands.add_parser("feedback", help="list the open threads on the project's notes")
    feedback_parser.add_argument("--all", action="store_true", help="list every project's open threads")
    feedback_parser.add_argument("--json", action="store_true", help="print the threads as JSON")
    reply_parser = commands.add_parser("reply", help="answer in a thread, reopening it if it was closed")
    reply_parser.add_argument("number", type=_thread_number, help="the thread's number")
    reply_parser.add_argument("text", nargs="?", help="the answer, in Markdown")
    reply_parser.add_argument("--file", type=Path, help="read the answer from this file instead")
    reply_parser.add_argument("--as", dest="speaker", help=f"who is answering (default ${improve.AGENT_ENV})")
    resolve_parser = commands.add_parser("resolve", help="close a thread once its note is improved and published")
    resolve_parser.add_argument("number", type=_thread_number, help="the thread's number")
    resolve_parser.add_argument("--note", help="why it is resolved, when no publish improved the note")
    commands.add_parser("auth", help="store or replace this machine's token")
    setup_parser = commands.add_parser("setup", help="show or set where this machine finds the notes repo and site")
    setup_parser.add_argument("--repo", help="the notes repo's URL")
    setup_parser.add_argument("--site", help="the site's address, for the page links publish prints")
    serve_parser = commands.add_parser("serve", help="build the site from the notes repo and serve it (the service)")
    serve_parser.add_argument(
        "--data", type=Path, default=app.DATA_DIR, help=f"the data folder (default {app.DATA_DIR})"
    )
    serve_parser.add_argument("--host", default=app.HOST, help=f"the address to listen on (default {app.HOST})")
    serve_parser.add_argument("--port", type=_port, default=app.PORT, help=f"the port (default {app.PORT})")
    return parser


def main(
    argv: Sequence[str],
    *,
    cwd: Path,
    out: TextIO,
    err: TextIO,
    env: Mapping[str, str] | None = None,
    terminal: Terminal | None = None,
) -> int:
    """Run the command line.

    Args:
        argv: The arguments after the program name.
        cwd: The directory to run in.
        out: Where results go.
        err: Where errors go.
        env: The environment; the process's by default.
        terminal: The person at the keyboard, or None when there is no terminal.

    Returns:
        The process exit code.
    """
    env = os.environ if env is None else env
    if list(argv[:1]) == ["--version"]:  # before parsing: it needs no command
        print(f"lantern {VERSION}", file=out)
        return Exit.OK
    try:
        args = _parser().parse_args(argv)
    except _UsageError as problem:
        print(problem, file=err)
        return Exit.ERROR
    try:
        match args.command:
            case "check":
                return _check(args.files, as_json=args.json, cwd=cwd, out=out)
            case "init":
                return _init(cwd, args.paths, write=args.write, out=out)
            case "guide":
                print(guide.text(load_manifest(), args.section), end="", file=out)
                return Exit.OK
            case "new":
                return _new(cwd, args.title, folder=args.dir, file=args.file, out=out)
            case "publish":
                return _publish(cwd, args, env=env, terminal=terminal, out=out)
            case "unpublish":
                return _unpublish(cwd, args.name, env=env, terminal=terminal, out=out)
            case "feedback":
                return _feedback(cwd, every=args.all, as_json=args.json, env=env, out=out)
            case "reply":
                return _reply(cwd, args, env=env, out=out)
            case "resolve":
                return _resolve(args.number, args.note, env=env, out=out)
            case "auth":
                return _auth(terminal, out=out)
            case "setup":
                return _setup({name: getattr(args, name) for name in settings.FIELDS}, out=out)
            case "serve":
                app.serve(data=args.data, host=args.host, port=args.port, env=env)
                return Exit.OK
    except auth.AuthError as problem:
        print(f"lantern: {problem}", file=err)
        return Exit.AUTH
    except AuthFailedError as problem:
        print(f"lantern: {problem}: run `lantern auth` with a token that can (DESIGN.md §10.1)", file=err)
        return Exit.AUTH
    except _NeedsTerminalError:
        print(f"lantern: `lantern {' '.join(argv)}` needs a terminal: run it yourself", file=err)
        return Exit.ERROR
    except (
        config.ConfigError,
        scaffold.ScaffoldError,
        publish.PublishError,
        scratch.ScratchError,
        git_repo.GitError,
        settings.SettingsError,
        app.ServiceError,
        guide.UnknownSectionError,
        improve.ImproveError,
        ForgeError,
        _CommandError,
    ) as problem:
        print(f"lantern: {problem}", file=err)
        return Exit.ERROR
    except OSError as problem:  # a file the system won't let lantern read or write
        where = f"{problem.filename}: " if problem.filename else ""
        print(f"lantern: {where}{problem.strerror or problem}: fix it, then run the command again", file=err)
        return Exit.ERROR
    raise AssertionError(f"unhandled command {args.command}")


def _port(text: str) -> int:
    """A port number for ``--port``, from 0 (any free port) to 65535."""
    try:
        port = int(text)
    except ValueError:
        port = -1
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"{text!r} isn't a port: give a number from 0 to 65535")
    return port


def _thread_number(text: str) -> int:
    """A thread's number, as ``#42`` or ``42``."""
    number = text.removeprefix("#")
    if not (number.isascii() and number.isdigit()) or int(number) < 1:
        raise argparse.ArgumentTypeError(f"{text!r} isn't a thread's number: give it as 42 or #42")
    return int(number)


def _project(cwd: Path) -> tuple[config.ProjectConfig, dict[PurePosixPath, Path]]:
    project = config.load(config.find_project_dir(cwd))
    files = config.project_files(project)
    if not files:
        raise config.ConfigError(
            f"the project publishes no files: check root, include and exclude in {config.CONFIG_NAME}"
        )
    return project, files


def _source_of(files: Mapping[PurePosixPath, Path], cwd: Path) -> SourceOf:
    def source(path: PurePosixPath) -> str:
        disk = files.get(path)
        return str(disk.relative_to(cwd, walk_up=True)) if disk is not None else str(path)

    return source


def _check(paths: list[Path], *, as_json: bool, cwd: Path, out: TextIO) -> int:
    project, files = _project(cwd)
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
    source = _source_of(files, cwd)
    if as_json:
        _print_json(findings, source, out)
    else:
        _print_text(findings, source, out)
    return Exit.CHECK_FAILED if error_count(findings) else Exit.OK


def _init(cwd: Path, paths: Sequence[Path], *, write: bool, out: TextIO) -> int:
    only = [_in_project(cwd, path) for path in paths]
    plan = scaffold.plan_init(cwd, island_class=load_manifest().island_class, only=only)
    print(f"{config.CONFIG_NAME} (new):", file=out)
    for line in plan.config_text.splitlines():
        print(f"  {line}", file=out)
    for note in plan.notes:
        print(f"{note.path}: {'; '.join(note.changes) or 'no change'}", file=out)
    if not write:
        print(
            "nothing written: run `lantern init --write` to write it all, or name the files and folders to keep: "
            "`lantern init <paths…> --write`",
            file=out,
        )
        return Exit.OK
    scaffold.write_init(cwd, plan)
    changed = sum(note.text is not None for note in plan.notes)
    print(
        f"wrote {config.CONFIG_NAME} and changed {_count(changed, 'note')}: write the summaries, run "
        "`lantern check`, then commit them",
        file=out,
    )
    return Exit.OK


def _in_project(cwd: Path, path: Path) -> PurePosixPath:
    """A path given to ``init``, relative to the project folder it runs in."""
    try:
        return PurePosixPath((cwd / path).resolve().relative_to(cwd.resolve()).as_posix())
    except ValueError:
        raise _CommandError(f"{path} is outside {cwd}: name files and folders inside the project") from None


def _new(cwd: Path, title: str, *, folder: str | None, file: str | None, out: TextIO) -> int:
    project = config.load(config.find_project_dir(cwd))
    path = scaffold.new_note(project, title, folder=folder, file=file)
    print(f"created {path.relative_to(cwd, walk_up=True)}: write its summary and text", file=out)
    if path not in config.project_files(project).values():
        print(f"warning: include and exclude in {config.CONFIG_NAME} leave it out, so it won't be published", file=out)
    return Exit.OK


def _clone(machine: settings.Settings, env: Mapping[str, str]) -> git_repo.Clone:
    url = machine.need_repo()
    git_repo.check_git_version()
    return git_repo.Clone(scratch.clone_dir(), url, auth.read_token(env, auth.token_file()), env)


def _source_commit(project: config.ProjectConfig) -> str:
    """The project's commit for the ``Lantern-Source`` trailer, or ``uncommitted``."""
    return git_repo.source_commit(project.root_dir) or space.UNCOMMITTED_SOURCE


def _forge(machine: settings.Settings, env: Mapping[str, str]) -> github.GitHub:
    """The threads of the notes repo this machine publishes to."""
    url = machine.need_repo()
    repo = github.repo_of(url)
    if repo is None:
        raise _CommandError(
            f"threads are kept on GitHub, and the notes repo {url} isn't there: run "
            "`lantern setup --repo https://github.com/<owner>/lantern-notes.git`"
        )
    token = auth.read_token(env, auth.token_file())
    if token is None:
        raise auth.AuthError("there is no token: run `lantern auth`")
    return github.GitHub(repo, token)


def _feedback(cwd: Path, *, every: bool, as_json: bool, env: Mapping[str, str], out: TextIO) -> int:
    machine = settings.load(settings.settings_file())
    try:
        project, files = _project(cwd)
    except config.ConfigError:
        if not every:
            raise
        project, files = None, {}  # every project's threads, from outside any project
    forge = _forge(machine, env)
    named = None if every or project is None else project.name
    source = _source_of(files, cwd)
    shown = {path: source(path) for path in files}
    items = improve.waiting(forge, named, _clone(machine, env), files, shown)
    downloaded = improve.download_files(forge, items, settings.cache_dir() / improve.FILES_DIR)
    if as_json:
        json.dump(improve.json_report(items, downloaded), out, indent=2, ensure_ascii=False)
        out.write("\n")
    else:
        out.write(improve.text_report(items, downloaded))
    return Exit.OK


def _reply(cwd: Path, args: argparse.Namespace, *, env: Mapping[str, str], out: TextIO) -> int:
    if args.text is not None and args.file is not None:
        raise _CommandError("give the answer as text or with --file, not both")
    if args.text is None and args.file is None:
        raise _CommandError('give the answer as text or with --file: lantern reply 42 "…" --as <name>')
    try:
        body = args.text if args.file is None else (cwd / args.file).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise _CommandError(f"{args.file} isn't UTF-8 text: give the answer as a Markdown file") from None
    speaker = (args.speaker or env.get(improve.AGENT_ENV, "")).strip()
    if not speaker:
        raise _CommandError(f"say who is answering: --as <name>, or set ${improve.AGENT_ENV} to the agent's name")
    forge = _forge(settings.load(settings.settings_file()), env)
    try:
        reopened = improve.reply(forge, args.number, body, speaker)
    except NotFoundError:
        raise _CommandError(f"there is no thread #{args.number}: `lantern feedback` lists them") from None
    print(f"answered #{args.number} as {speaker}" + (", and opened it again" if reopened else ""), file=out)
    return Exit.OK


def _resolve(number: int, note: str | None, *, env: Mapping[str, str], out: TextIO) -> int:
    machine = settings.load(settings.settings_file())
    forge = _forge(machine, env)
    try:
        done = improve.resolve(forge, number, _clone(machine, env), note)
    except NotFoundError:
        raise _CommandError(f"there is no thread #{number}: `lantern feedback` lists them") from None
    closure = done.thread.closure
    if not done.closed_now:
        print(f"#{number} is already closed ({_how(closure)}): nothing changed", file=out)
    else:
        source = f", from {done.source}" if done.source else ""
        print(f"closed #{number}: {_how(closure)}{source}", file=out)
    return Exit.OK


def _how(closure: Closure | None) -> str:
    """How a thread was closed, as the page says it (DESIGN.md §3.5)."""
    return "done" if closure is None else closure.said


def _setup(given: dict[str, str | None], *, out: TextIO) -> int:
    file = settings.settings_file()
    current = settings.load(file)
    if any(value is not None for value in given.values()):
        current = current.updated(given)
        settings.save(file, current)
        print(f"saved to {file}", file=out)
    for name in settings.FIELDS:
        print(f"{name}: {getattr(current, name) or '(not set)'}", file=out)
    return Exit.OK


def _need_terminal(terminal: Terminal | None) -> Terminal:
    if terminal is None:
        raise _NeedsTerminalError
    return terminal


def _publish(
    cwd: Path, args: argparse.Namespace, *, env: Mapping[str, str], terminal: Terminal | None, out: TextIO
) -> int:
    asker = _need_terminal(terminal) if args.takeover else None  # before anything else can fail
    project, files = _project(cwd)
    machine = settings.load(settings.settings_file())
    clone = _clone(machine, env)
    if asker is not None and not asker.confirm(
        f"take over '{project.name}' in the space from whichever project owns it?"
    ):
        print("nothing done", file=out)
        return Exit.OK
    outcome = publish.publish(
        project,
        files,
        clone,
        load_manifest(),
        source=_source_commit(project),
        subject=args.subject,
        dry_run=args.dry_run,
        takeover=args.takeover,
    )
    if _report(outcome, _source_of(files, cwd), dry_run=args.dry_run, out=out, verb="publish"):
        return Exit.CHECK_FAILED
    if removed := [path for path in outcome.changes.removed if space.is_note(path)]:
        _warn_of_threads(project, files, removed, machine, env, out)
    if outcome.commit is None:
        return Exit.OK
    print(f"pushed {outcome.commit}; pages are live within about 2 minutes", file=out)
    site = (machine.site or "").rstrip("/")
    notes = [path for path in outcome.changes.written if space.is_note(path)]
    for path in notes:
        print(f"  {site}{space.url_of(path)}", file=out)
    if notes and not site:
        print("(run `lantern setup --site <address>` to see these as full links)", file=out)
    return Exit.OK


def _warn_of_threads(
    project: config.ProjectConfig,
    files: Mapping[PurePosixPath, Path],
    removed: list[PurePosixPath],
    machine: settings.Settings,
    env: Mapping[str, str],
    out: TextIO,
) -> None:
    """Say which open threads are on the notes a publish removes; they stay open (DESIGN.md §3.3)."""
    try:
        kept = improve.notes_by_key(files, project.name)
        numbers = improve.open_on_removed(_forge(machine, env), project.name, kept, removed)
    except (ForgeError, auth.AuthError, _CommandError) as problem:
        print(f"couldn't check threads on the removed notes ({problem}): `lantern feedback` lists them", file=out)
        return
    if numbers:
        listed = ", ".join(f"#{number}" for number in numbers)
        print(
            f"{_count(len(numbers), 'open thread')} on removed notes: {listed}; they stay open, and "
            '`lantern resolve <n> --note "…"` closes one',
            file=out,
        )


def _unpublish(cwd: Path, name: str, *, env: Mapping[str, str], terminal: Terminal | None, out: TextIO) -> int:
    asker = _need_terminal(terminal)
    project = config.load(config.find_project_dir(cwd))
    clone = _clone(settings.load(settings.settings_file()), env)
    if not asker.confirm(f"remove '{name}' and all its pages from the space?"):
        print("nothing done", file=out)
        return Exit.OK
    outcome = publish.unpublish(name, project.project_id, clone, load_manifest(), source=_source_commit(project))
    if _report(outcome, str, dry_run=False, out=out, verb="unpublish"):
        return Exit.CHECK_FAILED
    if outcome.commit is None:
        return Exit.OK
    print(f"pushed {outcome.commit}; '{name}' leaves the site within about 2 minutes", file=out)
    return Exit.OK


def _report(outcome: publish.Outcome, source: SourceOf, *, dry_run: bool, out: TextIO, verb: str) -> bool:
    """Print the findings and the changes; the caller says what was pushed.

    Returns:
        True when the check failed, so nothing was pushed.
    """
    if outcome.findings:
        _print_text(outcome.findings, source, out)
    if outcome.failed:
        print(f"nothing pushed: fix the errors, then {verb} again", file=out)
        return True
    if not outcome.changes:
        print(f"nothing to {verb}", file=out)
    for word, paths in outcome.changes.by_kind():
        for path in paths:
            print(f"{word}: {path}", file=out)
    if dry_run:
        print("dry run: nothing pushed", file=out)
    return False


def _auth(terminal: Terminal | None, *, out: TextIO) -> int:
    token = _need_terminal(terminal).secret("GitHub token for lantern-notes (hidden): ").strip()
    if not token:
        raise _CommandError("no token entered: nothing changed; run `lantern auth` again and paste the token")
    file = auth.token_file()
    auth.store_token(token, file)
    print(f"saved to {file} (readable by you only)", file=out)
    return Exit.OK


def _unresolved_name(path: Path) -> Path:
    return path.parent.resolve() / path.name


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _print_text(findings: list[Finding], source: SourceOf, out: TextIO) -> None:
    for finding in findings:
        print(finding.headline(source(finding.path)), file=out)
        print(f"  fix: {finding.fix}", file=out)
    errors = error_count(findings)
    warnings = len(findings) - errors
    print("all good" if not findings else f"{_count(errors, 'error')}, {_count(warnings, 'warning')}", file=out)


def _print_json(findings: list[Finding], source: SourceOf, out: TextIO) -> None:
    document = {
        "v": JSON_VERSION,
        "ok": not error_count(findings),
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


class _Console:
    """The real terminal."""

    def confirm(self, question: str) -> bool:
        try:
            return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
        except EOFError:  # Ctrl-D: no answer is a no
            return False

    def secret(self, prompt: str) -> str:
        try:
            return getpass.getpass(prompt)
        except EOFError:  # Ctrl-D: nothing entered
            return ""


def main_exit() -> None:
    """Entry point for the ``lantern`` script."""
    terminal = _Console() if sys.stdin.isatty() else None
    sys.exit(main(sys.argv[1:], cwd=Path.cwd(), out=sys.stdout, err=sys.stderr, terminal=terminal))

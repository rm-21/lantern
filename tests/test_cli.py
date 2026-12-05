import io
import json
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import note, write

from lantern.cli import Exit, main

GOLDEN = Path(__file__).parent / "golden"

CONFIG = """\
version: 1
project_id: 7Q2MX9KD4T
name: orbit
title: Orbit
summary: Trading research.
root: docs
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with one good note and one with problems; no scratch clone."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return write(
        tmp_path / "project",
        {
            "lantern.yaml": CONFIG,
            "docs/good.md": note("## Part\n\nSee [bad](fetching/bad.md).\n"),
            "docs/fetching/bad.md": note(
                "# Title\n\n[gone](gone.md) [moon](../../moon/x.md) someone@gmail.com\n", note_id="01JF3K8V2N"
            ),
            "README.md": "not published\n",
        },
    )


def run(args: list[str], cwd: Path) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(args, cwd=cwd, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_check_reports_findings_with_source_paths(project: Path) -> None:
    code, out, _ = run(["check"], project)
    assert code == Exit.CHECK_FAILED
    assert "docs/fetching/bad.md:6: error [title-heading]" in out
    assert "docs/fetching/bad.md:8: error [link] link to gone.md" in out
    assert "  fix: " in out
    assert out.endswith("2 errors, 2 warnings\n")


def test_check_json_matches_golden(project: Path) -> None:
    code, out, _ = run(["check", "--json"], project)
    assert code == Exit.CHECK_FAILED
    assert json.loads(out) == json.loads((GOLDEN / "check.json").read_text())


def test_check_from_a_subfolder_and_with_files(project: Path) -> None:
    code, out, _ = run(["check", "../good.md"], project / "docs/fetching")
    assert (code, out) == (Exit.OK, "all good\n")


def test_check_warnings_alone_pass(project: Path) -> None:
    write(project, {"docs/fetching/bad.md": note("someone@gmail.com\n", note_id="01JF3K8V2N")})
    code, out, _ = run(["check"], project)
    assert code == Exit.OK
    assert out.endswith("0 errors, 1 warning\n")


def test_check_refuses_a_file_that_isnt_published(project: Path) -> None:
    code, _, err = run(["check", "README.md"], project)
    assert code == Exit.ERROR
    assert "isn't one of the project's published files" in err


def test_check_refuses_a_project_that_publishes_nothing(project: Path) -> None:
    write(project, {"lantern.yaml": CONFIG + "include: ['*.txt']\n"})
    code, out, err = run(["check"], project)
    assert (code, out) == (Exit.ERROR, "")
    assert "the project publishes no files" in err


@pytest.mark.parametrize("args", [["check", "--bogus"], ["bogus"], []])
def test_usage_errors_exit_1_not_2(project: Path, args: list[str]) -> None:
    code, out, err = run(args, project)
    assert (code, out) == (Exit.ERROR, "")
    assert err.startswith("usage: lantern")


def test_check_a_file_that_a_symlink_points_at(project: Path) -> None:
    (project / "docs/link.md").symlink_to(project / "docs/good.md")
    code, out, _ = run(["check", "docs/good.md"], project)
    assert (code, out) == (Exit.OK, "all good\n")
    _, out, _ = run(["check", "docs/link.md"], project)
    assert "docs/link.md: error [symlink]" in out


def test_findings_without_a_line(project: Path) -> None:
    write(project, {"docs/Big.md": note(note_id="01JF3K8V2P")})
    _, out, _ = run(["check", "docs/Big.md"], project)
    assert out.startswith("docs/Big.md: error [file-name]")
    _, out, _ = run(["check", "--json", "docs/Big.md"], project)
    assert json.loads(out)["findings"][0]["line"] is None


def test_check_without_a_project(tmp_path: Path) -> None:
    code, _, err = run(["check"], tmp_path)
    assert code == Exit.ERROR
    assert "lantern init" in err


def test_check_uses_the_scratch_clone_for_other_projects(project: Path, tmp_path: Path) -> None:
    write(tmp_path / "home/.cache/lantern/lantern-notes", {"moon/x.md": note()})
    _, out, _ = run(["check"], project)
    assert "can't check link" not in out
    assert "link to ../../moon/x.md" not in out


def test_the_cli_runs_without_the_serve_extra() -> None:
    """Each machine installs plain ``lantern``; only the service's image has ``lantern[serve]``."""
    serve_extra = ["markdown_it", "nh3", "zensical"]
    script = f"import sys\nsys.modules.update(dict.fromkeys({serve_extra}))\nsys.argv = ['lantern', '--help']\n"
    script += "from lantern.cli import main_exit\nmain_exit()\n"
    command = [sys.executable, "-c", script]
    done = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603 - the test's own script
    assert done.returncode == 0, done.stderr
    assert "serve" in done.stdout

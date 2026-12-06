"""Link, anchor, image and wiki link rules."""

from pathlib import Path, PurePosixPath

from helpers import NOTE_ID, Run, note, rules, write

from lantern.check import Severity, check, load_manifest, overlay_tree

PNG = b"\x89PNG\r\n"


def test_relative_links_anchors_and_cross_project_links_resolve(run: Run) -> None:
    files = {
        "orbit/a.md": note(
            "See [b](fetching/b.md#rate-limits-api-keys), [here](#setup), [moon](../moon/index.md#parts),\n"
            "[web](https://example.com), [mail](mailto:x@example.com), [data](assets/d.csv) and [ref].\n\n"
            "## Setup\n\n[ref]: fetching/b.md\n"
        ),
        "orbit/fetching/b.md": note("## Rate limits & API keys\n", note_id="000000001A"),
        "orbit/assets/d.csv": "a,b\n",
        "moon/index.md": note("## Parts\n"),
    }
    assert run(files) == []


def test_broken_links(run: Run) -> None:
    files = {
        "orbit/a.md": note(
            "[gone](gone.md) [anchor](b.md#nope) [self](#nope) [abs](/orbit/b.md) [js](javascript:alert(1))\n"
            "[up](../../x.md) [meta](../.lantern/meta.yaml) [folder](sub/) [empty]()\n"
        ),
        "orbit/b.md": note("## Real\n", note_id="000000001A"),
        "orbit/sub/c.md": note(note_id="000000002A"),
    }
    found = run(files)
    assert [(finding.line, finding.rule) for finding in found if finding.path == PurePosixPath("orbit/a.md")] == [
        (6, "anchor"),
        (6, "anchor"),
        (6, "link"),
        (6, "link"),
        (6, "link"),
        (7, "link"),
        (7, "link"),
        (7, "link"),
        (7, "link"),
    ]
    folder = next(finding for finding in found if "folder" in finding.message)
    assert "sub/index.md" in folder.fix
    anchor = next(finding for finding in found if "b.md#nope" in finding.message)
    assert "#real" in anchor.fix


def test_images(run: Run) -> None:
    files = {
        "orbit/fetching/a.md": note(
            "![chart](../assets/c.png) ![](../assets/c.png) ![web](https://example.com/x.png)\n"
            "![gone](../assets/gone.png) ![other](../../moon/assets/m.png) ![data](../assets/d.csv)\n"
        ),
        "orbit/assets/c.png": PNG,
        "orbit/assets/d.csv": "a\n",
        "moon/assets/m.png": PNG,
    }
    found = run(files, scope=["orbit/fetching/a.md"])
    assert rules(found) == [
        ("orbit/fetching/a.md", 6, "image"),
        ("orbit/fetching/a.md", 6, "image"),
        ("orbit/fetching/a.md", 7, "image"),
        ("orbit/fetching/a.md", 7, "image"),
        ("orbit/fetching/a.md", 7, "image"),
    ]
    gone = next(finding for finding in found if "gone.png" in finding.message)
    assert gone.message == "image ../assets/gone.png doesn't exist"
    assert "include must cover it ('assets/**'" in gone.fix


def test_wiki_links(run: Run) -> None:
    assert rules(run({"orbit/a.md": note("See [[Other note]].\n")})) == [("orbit/a.md", 6, "wiki-link")]


def test_overlay_without_clone_warns_on_other_projects(tmp_path: Path) -> None:
    body = "[moon](../moon/x.md) [gone](gone.md) [top](../x.md) [up](..) [page](#) ![m](../moon/assets/m.png)\n"
    project = write(tmp_path / "project", {"a.md": note(body)})
    files = {PurePosixPath("orbit/a.md"): project / "a.md"}
    found = check(overlay_tree(None, "orbit", files), list(files), load_manifest())
    assert [(finding.rule, finding.severity, finding.message) for finding in found] == [
        ("image", Severity.ERROR, "image ../moon/assets/m.png must be an image in this project's assets/ folder"),
        ("link", Severity.WARNING, "can't check link to ../moon/x.md: project 'moon' isn't in the local copy"),
        ("link", Severity.ERROR, "link to .. points outside the projects"),
        ("link", Severity.ERROR, "link to ../x.md points outside the projects"),
        ("link", Severity.ERROR, "link to gone.md: orbit/gone.md doesn't exist"),
    ]


def test_overlay_with_clone_replaces_the_project_and_checks_other_projects(tmp_path: Path) -> None:
    clone = write(
        tmp_path / "clone",
        {
            "moon/x.md": note("## Part\n"),
            "orbit/old.md": note(note_id=NOTE_ID),
            ".git/config": "",
        },
    )
    project = write(tmp_path / "project", {"a.md": note("[x](../moon/x.md#part) [old](old.md)\n")})
    files = {PurePosixPath("orbit/a.md"): project / "a.md"}
    tree = overlay_tree(clone, "orbit", files)
    assert sorted(map(str, tree.paths())) == ["moon/x.md", "orbit/a.md"]
    assert rules(check(tree, list(files), load_manifest())) == [("orbit/a.md", 6, "link")]

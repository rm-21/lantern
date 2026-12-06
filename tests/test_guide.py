"""The format guide: printed whole or by section, with the kit's lists from the manifest, and its examples valid."""

import io
import json
import re
from importlib import resources
from pathlib import Path

import pytest
from helpers import folder_tree_check

from lantern import chart, config, guide, space
from lantern.check import errors, load_manifest
from lantern.check.body import CALLOUT_KINDS
from lantern.cli import Exit, main

SECTIONS = ["workflow", "project", "front-matter", "files", "writing", "markdown", "charts", "islands", "secrets"]


def run(args: list[str], tmp_path: Path) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(["guide", *args], cwd=tmp_path, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def fences(text: str, language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```$", text, flags=re.MULTILINE | re.DOTALL)


def test_the_whole_guide_ends_by_listing_its_sections(tmp_path: Path) -> None:
    code, out, _ = run([], tmp_path)
    assert code == Exit.OK
    assert re.findall(r"^## (.+)$", out, flags=re.MULTILINE)[-1] == "Sections"
    assert out.endswith(f"\n{', '.join(SECTIONS)}: `lantern guide <section>` prints one.\n")


@pytest.mark.parametrize(
    ("section", "heading"), [("charts", "Charts"), ("Front matter", "Front matter"), ("FRONT-MATTER", "Front matter")]
)
def test_a_section_prints_alone(tmp_path: Path, section: str, heading: str) -> None:
    code, out, _ = run([section], tmp_path)
    assert code == Exit.OK
    assert len(re.findall(r"^## ", out, flags=re.MULTILINE)) == 1
    assert out.startswith(f"## {heading}\n")


def test_an_unknown_section_names_those_there_are(tmp_path: Path) -> None:
    code, out, err = run(["tables"], tmp_path)
    assert (code, out) == (Exit.ERROR, "")
    assert err == f"lantern: the guide has no section 'tables'; its sections: {', '.join(SECTIONS)}\n"


def test_its_lists_come_from_their_homes() -> None:
    manifest = load_manifest()
    text = guide.text(manifest)
    assert re.search(r"\{[a-z_]+\}", text) is None
    names = [refused.name for refused in manifest.refused] + sorted(manifest.classes) + sorted(manifest.tags)
    names += [*(manifest.data_blocks[chart.BLOCK].fields["type"].enum or ()), *space.ASSET_SUFFIXES]
    for name in names:
        assert name in text
    api = json.loads(resources.files("lantern.kit").joinpath("manifest.json").read_text(encoding="utf-8"))["api"]
    assert all(f"{name}(" in text for name in api)
    for kind in {refused.kind for refused in manifest.refused}:
        assert f"  - {kind}: " in guide.text(manifest, "islands")


def test_the_facts_it_states_in_prose_match_the_code() -> None:
    text = guide.text(load_manifest())
    assert all(f"[!{kind}]" in text for kind in CALLOUT_KINDS)
    limits = (
        f"at most {space.MAX_FILE_BYTES // 1_000_000} MB each, {space.MAX_PROJECT_BYTES // 1_000_000} MB per project"
    )
    assert limits in text
    assert (
        ", ".join(
            f"{code.value} {word}" for code, word in zip(Exit, ["ok", "error", "check failed", "auth"], strict=True)
        )
        in text
    )


def test_every_example_in_the_guide_passes_the_checker(tmp_path: Path) -> None:
    manifest = load_manifest()
    [project] = fences(guide.text(manifest, "project"), "yaml")
    [front] = fences(guide.text(manifest, "front-matter"), "yaml")
    [markdown] = fences(guide.text(manifest, "markdown"), "markdown")
    [chart_yaml] = fences(guide.text(manifest, "charts"), "yaml")
    [island] = fences(guide.text(manifest, "islands"), "html")
    (tmp_path / config.CONFIG_NAME).write_text(project, encoding="utf-8")
    (tmp_path / "docs" / "learn").mkdir(parents=True)
    assert config.load(tmp_path).name == "orbit"
    body = f"{markdown}\n```{chart.BLOCK}\n{chart_yaml}```\n\n{island}"
    assert errors(folder_tree_check({"orbit/examples.md": front + body})) == []

"""The kit's own files: the vendored libraries, the tab icon and the thread card, and the gallery (DESIGN.md §7.1)."""

import hashlib
import json
import re
from importlib import resources
from pathlib import Path

from helpers import GALLERY, note, project_file, write

from lantern import attachments, chart
from lantern.check import check, errors, folder_tree, load_manifest
from lantern.forge.base import READER
from lantern.service import threads

KIT = resources.files("lantern") / "kit"


_COLOUR = re.compile(r"#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(", re.IGNORECASE)
_DECLARATION = re.compile(r"(?<=[{;])\s*([\w-]+)\s*:\s*([^;{}]+)(?=[;}])")


def test_the_kits_styles_take_every_colour_from_a_token() -> None:
    """A colour is written only where a token (a custom property) is set, so both schemes stay in step.

    Hex values and colour functions are caught; a named colour such as `black` is not.
    """
    found = []
    for sheet in KIT.iterdir():
        if not sheet.name.endswith(".css"):
            continue
        css = re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.DOTALL)
        css = re.sub(r"url\([^)]*\)", "url()", css)  # an icon's own drawing colour is masked away
        found += [
            f"{sheet.name}: {name}: {value.strip()}"
            for name, value in _DECLARATION.findall(css)
            if not name.startswith("--") and _COLOUR.search(value)
        ]
    assert found == []


def test_the_tab_icon_is_lit_in_the_logos_tokens() -> None:
    """The icon can't read CSS variables, so it holds copies of the logo's tokens: light first, then dark."""
    css = (KIT / "lantern.css").read_text(encoding="utf-8")
    tokens = re.findall(r"--lt-logo-(frame|glow|flame|core):\s*(#[0-9a-f]+)", css)
    assert len(tokens) == 8  # the light scheme's four, then the dark scheme's
    light, dark = dict(tokens[:4]), dict(tokens[4:])
    order = ["frame", "glow", "flame", "core"]  # as the icon's style lists them
    icon = re.findall(r"#[0-9a-f]+", (KIT / "favicon.svg").read_text(encoding="utf-8"))
    assert icon == [light[name] for name in order] + [dark[name] for name in order]


def test_every_vendored_file_is_in_the_lock_with_its_hash() -> None:
    vendor = Path(str(KIT / "vendor"))
    lock = json.loads((vendor / "LOCK").read_text(encoding="utf-8"))
    locked = {f"{name}/{file}": digest for name, entry in lock.items() for file, digest in entry["files"].items()}
    on_disk = {
        str(path.relative_to(vendor)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in vendor.rglob("*")
        if path.is_file() and path.name != "LOCK"
    }
    assert on_disk == locked
    for name, entry in lock.items():
        assert "LICENSE" in entry["files"], name
        package = entry.get("package", name)  # a scoped npm package sits in a folder named without its scope
        assert package.rpartition("/")[2] == name
        assert entry["source"] == f"https://registry.npmjs.org/{package}/-/{name}-{entry['version']}.tgz"
        assert entry["integrity"].startswith("sha512-")


def test_a_text_diagram_is_marked_by_the_box_drawing_faces_own_range() -> None:
    """lantern.js marks a code block by the range lantern.css gives the code font's box-drawing face."""
    css = (KIT / "lantern.css").read_text(encoding="utf-8")
    face = re.search(r"@font-face \{[^}]*symbols2[^}]*unicode-range: ([^;]+);", css)
    script = re.search(
        r"function markDrawings\(\) \{.*?/\[\\u(\w+)-\\u(\w+)\]/",
        (KIT / "lantern.js").read_text(encoding="utf-8"),
        re.DOTALL,
    )
    assert face is not None
    assert script is not None
    assert f"U+{script[1].upper()}-{script[2].upper()}" in face[1].split(", ")


def test_the_gallery_passes_the_checker_like_any_note(tmp_path: Path) -> None:
    top = write(tmp_path, {"orbit/.lantern.json": project_file("Orbit"), "orbit/gallery.md": note(GALLERY)})
    tree = folder_tree(top)
    assert errors(check(tree, tree.paths(), load_manifest())) == []
    types = re.findall(rf"```{chart.BLOCK}\ntype: (\w+)", GALLERY)
    kinds = load_manifest().data_blocks[chart.BLOCK].fields["type"].enum
    assert kinds is not None
    assert sorted(types) == sorted(kinds)  # one of each


def test_the_card_takes_the_kinds_of_file_the_service_takes() -> None:
    source = (KIT / "threads.js").read_text(encoding="utf-8")
    assert f"const FILE_BYTES = {attachments.FILE_BYTES // (1024 * 1024)} * 1024 * 1024;" in source
    by_extension = dict(re.findall(r'(\w+): "([\w/+.-]+)"', re.findall(r"const FILE_TYPES = (\{.*?\});", source)[0]))
    assert set(by_extension.values()) == {kind.media_type for kind in attachments.KINDS}
    assert all(by_extension[kind.extension] == kind.media_type for kind in attachments.KINDS)
    images = re.findall(r'"([\w/]+)"', re.findall(r"const IMAGES = new Set\((\[.*?\])\)", source)[0])
    assert images == [kind.media_type for kind in attachments.KINDS if kind.shown]


def test_the_card_is_a_sheet_at_the_width_the_stylesheet_makes_it_one() -> None:
    [phone] = re.findall(
        r'const PHONE = "(\(max-width: [\d.]+em\))";', (KIT / "threads.js").read_text(encoding="utf-8")
    )
    assert f"@media {phone} {{" in (KIT / "lantern.css").read_text(encoding="utf-8")


def test_the_card_knows_the_services_passage_limit_and_reader() -> None:
    source = (KIT / "threads.js").read_text(encoding="utf-8")
    assert f"const PASSAGE_CHARS = {threads.PASSAGE_CHARS};" in source
    assert f'const READER = "{READER}";' in source

"""The kit's own files: the vendored libraries, the gallery and the thread panel (DESIGN.md §7.1)."""

import hashlib
import json
import re
from importlib import resources
from pathlib import Path

from helpers import note, project_file, write

from lantern import chart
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


def test_the_gallery_passes_the_checker_like_any_note(tmp_path: Path) -> None:
    gallery = (KIT / "gallery.md").read_text(encoding="utf-8")
    top = write(tmp_path, {"orbit/.lantern.json": project_file("Orbit"), "orbit/gallery.md": note(gallery)})
    tree = folder_tree(top)
    assert errors(check(tree, tree.paths(), load_manifest())) == []
    types = re.findall(rf"```{chart.BLOCK}\ntype: (\w+)", gallery)
    kinds = load_manifest().data_blocks[chart.BLOCK].fields["type"].enum
    assert kinds is not None
    assert sorted(types) == sorted(kinds)  # one of each


def test_the_panel_knows_the_services_passage_limit_and_reader() -> None:
    source = (KIT / "threads.js").read_text(encoding="utf-8")
    assert f"const PASSAGE_CHARS = {threads.PASSAGE_CHARS};" in source
    assert f'const READER = "{READER}";' in source

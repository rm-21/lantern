"""The format guide: what a note can hold and how to publish it, for people and agents (DESIGN.md §6).

``guide.md`` is the text. Its lists are filled in from their one homes, so the guide never goes out of date
with them: the kit's (its classes, the tags islands may use, the names their scripts may not, the chart types)
from the kit's manifest, and the file types a project may hold from ``space``.
"""

from collections.abc import Iterable
from importlib import resources

from lantern import chart, space
from lantern.check import KitManifest


class UnknownSectionError(Exception):
    """No section of the guide has the name asked for; the message lists those that do."""


def text(manifest: KitManifest, section: str | None = None) -> str:
    """The guide, or one section of it, with the kit's lists filled in.

    Args:
        manifest: The kit's manifest, which owns the lists the guide prints.
        section: A section's name, as listed at the guide's end (``charts``); None for the whole guide.

    Returns:
        The text, ending in a newline.

    Raises:
        UnknownSectionError: No section has that name.
    """
    intro, *sections = _source(manifest).split("\n## ")
    names = [space.heading_slug(part.split("\n", 1)[0]) for part in sections]
    listing = f"## Sections\n\n{', '.join(names)}: `lantern guide <section>` prints one.\n"
    if section is None:
        return "\n## ".join([intro, *sections]).rstrip("\n") + "\n\n" + listing
    wanted = space.heading_slug(section)
    for name, part in zip(names, sections, strict=True):
        if name == wanted:
            return f"## {part.rstrip()}\n"
    raise UnknownSectionError(f"the guide has no section {section!r}; its sections: {', '.join(names)}")


def _source(manifest: KitManifest) -> str:
    source = resources.files(__package__).joinpath("guide.md").read_text(encoding="utf-8")
    kinds: dict[str, list[str]] = {}
    for refused in manifest.refused:
        kinds.setdefault(refused.kind, []).append(_code(refused.name))
    filled = {
        "{classes}": _listed(manifest.classes),
        "{tags}": _listed(manifest.tags),
        "{refused}": "\n".join(f"  - {kind}: {', '.join(names)}" for kind, names in kinds.items()),
        "{chart_types}": _listed(manifest.data_blocks[chart.BLOCK].fields["type"].enum or ()),
        "{image_types}": _listed(space.IMAGE_SUFFIXES),
        "{data_types}": _listed(space.DATA_SUFFIXES),
    }
    for marker, value in filled.items():
        source = source.replace(marker, value)
    return source


def _listed(names: Iterable[str]) -> str:
    return ", ".join(_code(name) for name in sorted(names))


def _code(name: str) -> str:
    """A name in code quotes; a description of a pattern (it has spaces) stays prose."""
    return name if " " in name else f"`{name}`"

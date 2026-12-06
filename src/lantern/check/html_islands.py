"""HTML, island and data block rules (DESIGN.md §7.4).

HTML is allowed only inside islands (``<details>`` and ``<summary>`` anywhere), with the manifest's
tags, attributes and classes. Scripts are modules inside islands; ``check.script`` checks their
code. Data blocks parse and match their schema, and a chart's data reads as a chart. This is a
lint against mistakes; what contains a hostile island is the page's CSP (DESIGN.md §10.3).
"""

import re
from collections import Counter
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import PurePosixPath

import yaml

from lantern import chart, space
from lantern.check.context import Context, Note
from lantern.check.findings import ASSET_NOT_INCLUDED, ISLANDS_GUIDE, Finding, error
from lantern.check.manifest import FIELD_TYPES, DataBlockSchema, KitManifest
from lantern.check.script import SCRIPT_RULE, check_script
from lantern.notes_md import Fence, Island

HTML_RULE = "html"
ISLAND_RULE = "island"
DATA_RULE = "data-block"

_URL_DROPPED = re.compile(r"[\t\n\r]")
_ISLAND_ID = re.compile(r"[a-z][a-z0-9-]*")
_HTML_IN_TEXT = re.compile(r"<[A-Za-z/!]")


def check_note(note: Note, context: Context) -> Iterator[Finding]:
    """Check one note's HTML, islands and data blocks.

    Args:
        note: The note.
        context: The tree and the kit manifest.

    Yields:
        A finding per problem.
    """
    manifest = context.manifest
    for tag in note.document.tags:
        if not tag.closing:
            yield from _check_prose_tag(note.path, tag.name, tag.attributes, tag.line, manifest)
    ids = Counter[str]()
    for island in note.document.islands:
        yield from _check_island(note, island, manifest, ids)
    for fence in note.document.fences:
        if fence.lang in manifest.data_blocks:
            yield from _check_data_block(note, fence, manifest.data_blocks[fence.lang], context)


def _check_prose_tag(
    path: PurePosixPath, name: str, attributes: tuple[tuple[str, str | None], ...], line: int, manifest: KitManifest
) -> Iterator[Finding]:
    if name == "script":
        yield error(
            path,
            line,
            HTML_RULE,
            "scripts are only allowed inside an island",
            f'put it in a <div class="{manifest.island_class}" id="..." data-title="..."> block; {ISLANDS_GUIDE}',
        )
    elif name not in manifest.outside_islands:
        allowed = ", ".join(f"<{tag}>" for tag in sorted(manifest.outside_islands))
        yield error(
            path,
            line,
            HTML_RULE,
            f"HTML isn't allowed outside islands: <{name}>",
            f"write it in Markdown (only {allowed} may be used anywhere), or build an island ({ISLANDS_GUIDE}); "
            f"if you meant the text <{name}>, put it in `code` or write \\<{name}>",
        )
    else:
        for attribute, _ in attributes:
            if not manifest.attribute_allowed(name, attribute, inside_island=False):
                yield error(
                    path,
                    line,
                    HTML_RULE,
                    f"attribute '{attribute}' isn't allowed on <{name}>",
                    "remove it",
                )


# ── islands ──────────────────────────────────────────────────────────────────


class _IslandParser(HTMLParser):
    """Collects an island's tags and scripts with their lines."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, list[tuple[str, str | None]], int]] = []
        self.scripts: list[tuple[str, int]] = []
        self._in_script: int | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, attrs, self.getpos()[0]))
        if tag == "script":
            self._in_script = self.getpos()[0]

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._in_script = None

    def handle_data(self, data: str) -> None:
        if self._in_script is not None:
            self.scripts.append((data, self._in_script))


def _check_island(note: Note, island: Island, manifest: KitManifest, ids: Counter[str]) -> Iterator[Finding]:
    path = note.path
    if not island.closed:
        yield error(
            path, island.line, ISLAND_RULE, "this island's <div> is never closed", "close it with a matching </div>"
        )
    parser = _IslandParser()
    parser.feed(island.html)
    parser.close()
    for index, (tag, attrs, offset) in enumerate(parser.tags):
        line = island.line + offset - 1
        if index == 0:
            yield from _check_island_div(note, dict(attrs), line, manifest, ids)
        yield from _check_island_tag(path, tag, attrs, line, manifest)
    for script, offset in parser.scripts:
        yield from check_script(path, script, island.line + offset - 1, manifest)


def _check_island_div(
    note: Note, attrs: dict[str, str | None], line: int, manifest: KitManifest, ids: Counter[str]
) -> Iterator[Finding]:
    path = note.path
    for attribute in manifest.island_attributes:
        if not (attrs.get(attribute) or "").strip():
            yield error(
                path,
                line,
                ISLAND_RULE,
                f"the island has no {attribute}",
                f'add {attribute}="..." to its <div>: the id names it for lantern.island(), the title describes '
                "it to screen readers",
            )
    island_id = attrs.get("id") or ""
    if island_id and not _ISLAND_ID.fullmatch(island_id):
        yield error(
            path,
            line,
            ISLAND_RULE,
            f"island id '{island_id}' must be lowercase letters, digits and hyphens",
            "rename it, e.g. merge-sim, and update lantern.island(...)",
        )
    if island_id in note.anchors:
        yield error(
            path,
            line,
            ISLAND_RULE,
            f"island id '{island_id}' is also a heading's anchor on this page",
            "rename the island, e.g. add -sim, and update lantern.island(...)",
        )
    ids[island_id] += 1
    if island_id and ids[island_id] == 2:
        yield error(
            path,
            line,
            ISLAND_RULE,
            f"another island on this page is also called '{island_id}'",
            "give each a unique id",
        )


def _check_island_tag(
    path: PurePosixPath, tag: str, attrs: list[tuple[str, str | None]], line: int, manifest: KitManifest
) -> Iterator[Finding]:
    if tag not in manifest.tags:
        yield error(
            path,
            line,
            ISLAND_RULE,
            f"<{tag}> isn't allowed in islands",
            f"use the kit's tags ({', '.join(sorted(manifest.tags))}); {ISLANDS_GUIDE}",
        )
        return
    for attribute, value in attrs:
        if attribute.startswith("on"):
            yield error(
                path,
                line,
                ISLAND_RULE,
                f"event handler attribute '{attribute}' isn't allowed",
                "add the listener in the island's module script",
            )
        elif attribute == "style":
            yield error(
                path, line, ISLAND_RULE, "inline styles aren't allowed", f"use the kit's classes; {ISLANDS_GUIDE}"
            )
        elif not manifest.attribute_allowed(tag, attribute, inside_island=True):
            yield error(path, line, ISLAND_RULE, f"attribute '{attribute}' isn't allowed on <{tag}>", "remove it")
        elif attribute in manifest.url_attributes and value is not None:
            yield from _check_url(path, line, attribute, value)
        elif attribute == "class" and value:
            for name in value.split():
                if name not in manifest.classes:
                    yield error(
                        path,
                        line,
                        ISLAND_RULE,
                        f"class '{name}' isn't one of the kit's classes",
                        f"use the kit's classes ({', '.join(sorted(manifest.classes))})",
                    )
    if tag == "script" and dict(attrs).get("type") != manifest.script_type:
        yield error(
            path,
            line,
            SCRIPT_RULE,
            f'island scripts must be <script type="{manifest.script_type}">',
            f'add type="{manifest.script_type}"',
        )


def _check_url(path: PurePosixPath, line: int, attribute: str, value: str) -> Iterator[Finding]:
    # Read the URL as a browser does: it trims spaces and controls, drops tabs and newlines anywhere,
    # and takes a backslash for a slash.
    url = _URL_DROPPED.sub("", value.strip("".join(map(chr, range(0x21))))).replace("\\", "/")
    scheme = space.URL_SCHEME.match(url)
    if (scheme and scheme.group(1).lower() != "https") or url.startswith("//"):
        yield error(
            path,
            line,
            ISLAND_RULE,
            f"{attribute}={value!r}: only relative and https: URLs are allowed",
            "use a relative path or an https: link",
        )


# ── data blocks ──────────────────────────────────────────────────────────────


def _check_data_block(note: Note, fence: Fence, schema: DataBlockSchema, context: Context) -> Iterator[Finding]:
    findings = list(_check_data_fields(note, fence, schema, context))
    yield from findings
    if findings or fence.lang != chart.BLOCK:
        return
    try:
        chart.read_block("\n".join(fence.content), note.path, context.text)
    except chart.ChartError as problem:
        yield error(note.path, fence.line, DATA_RULE, f"{fence.lang}: {problem.problem}", problem.fix)


def _check_data_fields(note: Note, fence: Fence, schema: DataBlockSchema, context: Context) -> Iterator[Finding]:
    path, line, lang = note.path, fence.line, fence.lang
    try:
        data = space.load_yaml("\n".join(fence.content))
    except yaml.YAMLError as problem:
        yield error(
            path, line, DATA_RULE, f"this {lang} block isn't valid YAML: {space.yaml_problem(problem)}", "fix the YAML"
        )
        return
    if not isinstance(data, dict):
        yield error(path, line, DATA_RULE, f"this {lang} block must be a mapping of fields", "write 'field: value'")
        return
    fields = ", ".join(schema.fields)
    for key in data:
        if key not in schema.fields:
            yield error(path, line, DATA_RULE, f"{lang}: unknown field '{key}'", f"the fields are {fields}")
    for key in schema.required:
        if key not in data:
            yield error(path, line, DATA_RULE, f"{lang}: '{key}' is missing", f"add '{key}'")
    if schema.exactly_one_of and sum(key in data for key in schema.exactly_one_of) != 1:
        choices = " or ".join(f"'{key}'" for key in schema.exactly_one_of)
        yield error(path, line, DATA_RULE, f"{lang}: give exactly one of {choices}", f"keep one of {choices}")
    for key, rule in schema.fields.items():
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, FIELD_TYPES[rule.type]):
            yield error(
                path, line, DATA_RULE, f"{lang}: '{key}' must be a {rule.type}", f"write '{key}' as a {rule.type}"
            )
        elif rule.enum is not None and value not in rule.enum:
            yield error(
                path, line, DATA_RULE, f"{lang}: '{key}' must be one of {', '.join(rule.enum)}", "use one of those"
            )
    if _contains_html(data):
        yield error(path, line, DATA_RULE, f"{lang}: data blocks can't contain HTML", "remove the tags")
    file = data.get("file")
    if isinstance(file, str):
        target = space.resolve_link(path, file)
        if target is None or not space.is_project_asset(target, space.project_of(path), space.DATA_SUFFIXES):
            yield error(
                path,
                line,
                DATA_RULE,
                f"{lang}: file {file} must be a {' or '.join(sorted(space.DATA_SUFFIXES))} file in this project's "
                f"{space.ASSETS_DIR}/ folder",
                "fix the path; it is relative to this note",
            )
        elif target not in context.paths:
            yield error(
                path,
                line,
                DATA_RULE,
                f"{lang}: file {file} doesn't exist",
                f"fix the path, which is relative to this note; {ASSET_NOT_INCLUDED}",
            )


def _contains_html(value: object) -> bool:
    if isinstance(value, str):
        return _HTML_IN_TEXT.search(value) is not None
    if isinstance(value, dict):
        return any(_contains_html(key) or _contains_html(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_html(item) for item in value)
    return False

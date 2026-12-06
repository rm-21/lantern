"""Link rules: relative links and ``#heading``s resolve, images are local with alt text, no wiki links."""

from collections.abc import Iterator
from urllib.parse import unquote

from lantern import space
from lantern.check.context import Context, Note
from lantern.check.findings import ASSET_NOT_INCLUDED, NOT_INCLUDED, Finding, error, warning
from lantern.notes_md import Link

_EXTERNAL_SCHEMES = ("http", "https", "mailto")


def check_note(note: Note, context: Context) -> Iterator[Finding]:
    """Check one note's links, images and wiki links.

    Args:
        note: The note.
        context: The tree, to look link targets up in.

    Yields:
        A finding per problem.
    """
    for link in note.document.links:
        if link.image:
            yield from _check_image(note, link, context)
        else:
            yield from _check_link(note, link, context)
    for wiki in note.document.wiki_links:
        yield error(
            note.path,
            wiki.line,
            "wiki-link",
            f"wiki links aren't supported: [[{wiki.target}]]",
            "write a relative Markdown link to the .md file, e.g. [text](other-note.md)",
        )


def _check_image(note: Note, link: Link, context: Context) -> Iterator[Finding]:
    project = space.project_of(note.path)
    if not link.text:
        yield error(
            note.path,
            link.line,
            "image",
            f"image {link.target} has no alt text",
            "describe what it shows: ![what it shows](...)",
        )
    if space.URL_SCHEME.match(link.target) or link.target.startswith("/"):
        yield error(
            note.path,
            link.line,
            "image",
            f"images must be files in the project, not {link.target}",
            f"save it under {project}/{space.ASSETS_DIR}/ and link it relatively",
        )
        return
    path = space.resolve_link(note.path, link.target.split("#")[0])
    # The place first: an image in another project is wrong even where that project isn't checked out.
    if path is None or not space.is_project_asset(path, project, space.IMAGE_SUFFIXES):
        yield error(
            note.path,
            link.line,
            "image",
            f"image {link.target} must be an image in this project's {space.ASSETS_DIR}/ folder",
            f"move it to {project}/{space.ASSETS_DIR}/ and link it from there",
        )
    elif path not in context.paths:
        yield error(
            note.path,
            link.line,
            "image",
            f"image {link.target} doesn't exist",
            f"fix the path, which is relative to this note; {ASSET_NOT_INCLUDED}",
        )


def _check_link(note: Note, link: Link, context: Context) -> Iterator[Finding]:
    target = link.target
    if not target:
        yield error(note.path, link.line, "link", f"link '{link.text}' has no target", "add the target in (...)")
        return
    if scheme := space.URL_SCHEME.match(target):
        if scheme.group(1).lower() not in _EXTERNAL_SCHEMES:
            yield error(
                note.path,
                link.line,
                "link",
                f"link to {target}: only http, https and mailto links are allowed",
                "link to a web page, or relatively to a note",
            )
        return
    if target.startswith("/"):
        yield error(
            note.path,
            link.line,
            "link",
            f"link to {target} uses an absolute path",
            "link relatively to the .md file, e.g. ../other/note.md",
        )
        return

    written, _, fragment = target.partition("#")
    fragment = unquote(fragment)
    if not written:
        if fragment and fragment not in note.anchors:
            yield _missing_anchor(note, link, note)
        return
    path = space.resolve_link(note.path, written)
    if path is None or space.is_outside_projects(path):
        yield error(
            note.path,
            link.line,
            "link",
            f"link to {target} points outside the projects",
            "link to a note or an asset in a project",
        )
        return
    if path not in context.paths:
        if not context.tree.complete and path.parts[0] != space.project_of(note.path):
            yield warning(
                note.path,
                link.line,
                "link",
                f"can't check link to {target}: project '{path.parts[0]}' isn't in the local copy",
                "run `lantern publish --dry-run` to fetch the space, then check again",
            )
        elif any(str(other).startswith(f"{path}/") for other in context.paths):
            yield error(
                note.path,
                link.line,
                "link",
                f"link to {target} points at a folder",
                f"link to a .md file, e.g. {written.rstrip('/')}/{space.INDEX_NAME}",
            )
        else:
            yield error(
                note.path,
                link.line,
                "link",
                f"link to {target}: {path} doesn't exist",
                f"fix the path, which is relative to this note and points at the .md file; {NOT_INCLUDED}",
            )
        return
    if fragment and path.suffix == space.NOTE_SUFFIX:
        target_note = context.note(path)
        if target_note is not None and fragment not in target_note.anchors:
            yield _missing_anchor(note, link, target_note)


def _missing_anchor(note: Note, link: Link, target: Note) -> Finding:
    where = "this note" if target is note else str(target.path)
    known = ", ".join(f"#{anchor}" for anchor in sorted(target.anchors)[:8]) or "none"
    return error(
        note.path,
        link.line,
        "anchor",
        f"link to {link.target}: {where} has no heading with anchor #{link.target.partition('#')[2]}",
        f"use one of its anchors ({known}): a heading's text lowercased, punctuation dropped, spaces as hyphens",
    )

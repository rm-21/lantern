"""The checker: one library, no network, used by ``lantern check``, by ``publish`` and by the build (DESIGN.md §6).

``check(tree, scope, manifest)`` runs every rule on the paths in ``scope`` and returns the findings,
sorted, with those exempted by a ``<!-- lantern-allow: <rule> -->`` comment at the end of their
line left out.
"""

import re
from collections.abc import Collection
from pathlib import PurePosixPath

from lantern import space
from lantern.check import body, files, frontmatter, html_islands, links, secrets
from lantern.check.context import Context
from lantern.check.findings import Finding, Severity, error_count, errors
from lantern.check.manifest import KitManifest, load_manifest
from lantern.check.tree import Tree, folder_tree, overlay_tree

__all__ = [
    "Finding",
    "KitManifest",
    "Severity",
    "Tree",
    "check",
    "error_count",
    "errors",
    "folder_tree",
    "load_manifest",
    "overlay_tree",
]

_ALLOW = re.compile(r"<!--\s*lantern-allow:\s*([\w\s,-]+?)\s*-->\s*$")


def check(tree: Tree, scope: Collection[PurePosixPath], manifest: KitManifest) -> list[Finding]:
    """Check the paths in scope against every rule.

    Rules about a whole project (unique ids, sizes, clashing paths and URLs) run for every project
    that has a path in scope, and report on the paths in scope (a project's size, on its folder).
    Links are checked against the whole tree.

    Args:
        tree: The files, laid out like the notes repo.
        scope: The paths to check; paths not in the tree are skipped.
        manifest: The kit's contract.

    Returns:
        The findings, sorted by path and line.
    """
    context = Context(tree, manifest)
    in_scope = frozenset(scope) & context.paths
    found: list[Finding] = []
    for project in sorted({name for path in in_scope if (name := space.project_of(path)) is not None}):
        found += frontmatter.check_project(project, in_scope, context)
        found += files.check_project(project, in_scope, context)
    for path in sorted(in_scope):
        found += files.check_file(path, context)
        if path.suffix in space.TEXT_SUFFIXES and (text := context.text(path)) is not None:
            found += secrets.check_text(path, text)
        if (note := context.note(path)) is not None:
            found += frontmatter.check_note(note)
            found += body.check_note(note)
            found += links.check_note(note, context)
            found += html_islands.check_note(note, context)
    kept = [finding for finding in found if not _allowed(finding, context)]
    return sorted(kept, key=lambda finding: (str(finding.path), finding.line or 0, finding.rule, finding.message))


def _allowed(finding: Finding, context: Context) -> bool:
    if finding.line is None or finding.path not in context.paths:
        return False
    text = context.text(finding.path)
    if text is None:
        return False
    lines = space.lines(text)
    if finding.line > len(lines):
        return False
    match = _ALLOW.search(lines[finding.line - 1])
    return match is not None and finding.rule in {rule.strip() for rule in match.group(1).split(",")}

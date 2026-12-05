"""What every rule reads: the tree, the kit manifest, and each note parsed once."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from lantern import space
from lantern.check.manifest import KitManifest
from lantern.check.markdown import Document, scan
from lantern.check.tree import Tree


@dataclass(frozen=True)
class Note:
    """A note, parsed.

    Attributes:
        path: Its path in the space.
        front: Its front matter block, or None when it has none or it is never closed.
        meta: Its validated front matter, or None when that has problems.
        problems: What is wrong with its front matter.
        document: What the Markdown scanner found in its body.
        anchors: The anchors of its headings, as the site will have them.
    """

    path: PurePosixPath
    front: space.FrontMatterBlock | None
    meta: space.NoteMeta | None
    problems: tuple[space.FieldProblem, ...]
    document: Document
    anchors: frozenset[str]


class Context:
    """The tree being checked, with each file decoded and each note parsed at most once."""

    def __init__(self, tree: Tree, manifest: KitManifest) -> None:
        """Wrap a tree.

        Args:
            tree: The files to read.
            manifest: The kit's contract.
        """
        self.tree = tree
        self.manifest = manifest
        self.paths = tree.paths()
        self._texts: dict[PurePosixPath, str | None] = {}
        self._notes: dict[PurePosixPath, Note | None] = {}

    def text(self, path: PurePosixPath) -> str | None:
        """A text file's contents.

        Args:
            path: A path in the tree.

        Returns:
            The decoded text, or None for a symbolic link or a file that isn't UTF-8.
        """
        if path not in self._texts:
            try:
                self._texts[path] = None if self.tree.is_symlink(path) else self.tree.read_bytes(path).decode("utf-8")
            except UnicodeDecodeError:
                self._texts[path] = None
        return self._texts[path]

    def note(self, path: PurePosixPath) -> Note | None:
        """A note, parsed.

        Args:
            path: A path in the tree.

        Returns:
            The parsed note, or None when the path isn't a readable note.
        """
        if path not in self._notes:
            text = self.text(path) if path in self.paths and space.is_note(path) else None
            self._notes[path] = None if text is None else _parse(path, text, self.manifest.island_class)
        return self._notes[path]

    def project_paths(self, project: str) -> list[PurePosixPath]:
        """Every file of one project in the tree, sorted."""
        return sorted(path for path in self.paths if space.project_of(path) == project)


def _parse(path: PurePosixPath, text: str, island_class: str) -> Note:
    front = space.split_front_matter(text)
    if front is None:
        problems = [space.UNCLOSED_FRONT_MATTER] if space.opens_front_matter(text) else []
        meta, document = None, scan(text, 1, island_class=island_class)
    else:
        meta, problems = space.read_note_meta(front.text)
        document = scan(front.body, front.body_line, island_class=island_class)
    anchors = frozenset(space.heading_anchors(heading.text for heading in document.headings))
    return Note(path, front, meta, tuple(problems), document, anchors)

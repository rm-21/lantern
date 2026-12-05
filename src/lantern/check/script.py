"""Island script rules: the manifest's refused names, matched against the code alone (DESIGN.md §7.4).

``code_only`` is a small JavaScript lexer: it drops comments and empties string, template and regex
literals, so a refused name in a label or a comment isn't reported, and one hidden in code is.
"""

import re
from bisect import bisect_right
from collections.abc import Iterator
from pathlib import PurePosixPath

from lantern.check.findings import ISLANDS_GUIDE, Finding, error
from lantern.check.manifest import KitManifest

SCRIPT_RULE = "island-script"

_KEYWORD_END = re.compile(r"(?<![\w$])(?:return|typeof|case|do|else|in|of|new|delete|void|throw|yield|await)$")
_UNICODE_ESCAPE = re.compile(r"\\u")


def code_only(source: str) -> str:
    """A script with comments removed and every string and regex literal written as ``""``.

    Newlines are kept, so line numbers still match. A template literal's ``${...}`` expressions
    are code and are kept. A ``/`` starts a regex literal where a value is expected: at the start,
    or after an operator or an opening bracket; elsewhere it is a division.

    Args:
        source: JavaScript source.

    Returns:
        The code to match refused names against.
    """
    out, _ = _code_until(source, 0, closing=None)
    return out


def _code_until(source: str, start: int, closing: str | None) -> tuple[str, int]:
    out: list[str] = []
    index = start
    depth = 0
    while index < len(source):
        char = source[index]
        pair = source[index : index + 2]
        if closing is not None and char == "}" and depth == 0:
            return "".join(out), index + 1
        if pair == "//":
            end = source.find("\n", index)
            index = len(source) if end == -1 else end
        elif pair == "/*":
            end = source.find("*/", index + 2)
            end = len(source) if end == -1 else end + 2
            out.append("\n" * source.count("\n", index, end))
            index = end
        elif char in "'\"":
            end = _literal_end(source, index, char)
            out.append('""' + "\n" * source.count("\n", index, end))
            index = _after_literal(source, end)
        elif char == "/" and _starts_value(_tail(out)):
            end = _literal_end(source, index, "/")
            out.append('""')
            index = _after_literal(source, end)
            while index < len(source) and (source[index].isalnum() or source[index] in "_$"):
                index += 1  # flags
        elif char == "`":
            text, index = _template(source, index + 1)
            out.append(text)
        else:
            depth += {"{": 1, "}": -1}.get(char, 0)
            out.append(char)
            index += 1
    return "".join(out), index


def _literal_end(source: str, start: int, closing: str) -> int:
    """The index of the quote or slash that closes the literal opened at ``start``, or of its line's end.

    A backslash escapes the next character, a newline included. In a regex literal a ``/`` inside
    ``[...]`` doesn't close it.
    """
    end = start + 1
    in_class = False
    while end < len(source) and source[end] != "\n":
        char = source[end]
        if char == "\\":
            end += 2
            continue
        if char == closing and not in_class:
            break
        if closing == "/":
            in_class = (in_class or char == "[") and char != "]"
        end += 1
    return end


def _after_literal(source: str, end: int) -> int:
    """Where to go on after a literal ending at ``end``: past its closing mark, but not past a newline.

    A literal left open stops at the end of its line, and that newline must still be counted.
    """
    return end if end < len(source) and source[end] == "\n" else end + 1


def _tail(out: list[str]) -> str:
    """The last dozen characters of code written so far, trailing space dropped."""
    tail = ""
    for piece in reversed(out):
        tail = piece + tail
        if len(tail.rstrip()) >= 12:
            break
    return tail


def _starts_value(code_before: str) -> bool:
    """Whether the code so far ends where a value is expected, so a ``/`` there opens a regex."""
    last = code_before.rstrip()
    if last.endswith(("++", "--")):
        return False  # i++ / 2 divides
    return not last or last[-1] in "(,=:[!&|?{};+-*%<>~^" or _KEYWORD_END.search(last) is not None


def _template(source: str, start: int) -> tuple[str, int]:
    out = ['""']
    index = start
    while index < len(source):
        if source[index] == "\\":
            index += 2
        elif source[index] == "`":
            return "".join(out), index + 1
        elif source.startswith("${", index):
            code, index = _code_until(source, index + 2, closing="}")
            out.append(f" {code} ")
        else:
            if source[index] == "\n":
                out.append("\n")
            index += 1
    return "".join(out), index


def check_script(path: PurePosixPath, source: str, first_line: int, manifest: KitManifest) -> Iterator[Finding]:
    """Check one island script for refused names and unicode escapes.

    Args:
        path: The note's path in the space.
        source: The script's text.
        first_line: The note's line number of the script's first line.
        manifest: The kit's contract, holding the refused names.

    Yields:
        One finding per refused name per line.
    """
    # Match the whole script, not line by line, so a call split over lines (window\n.open) is found.
    code = code_only(source)
    line_starts = [0, *(match.end() for match in re.finditer("\n", code))]

    def lines_of(pattern: re.Pattern[str]) -> list[int]:
        return sorted({first_line + bisect_right(line_starts, match.start()) - 1 for match in pattern.finditer(code)})

    for refused in manifest.refused:
        for number in lines_of(refused.pattern):
            yield error(
                path,
                number,
                SCRIPT_RULE,
                f"'{refused.name}' isn't allowed in islands ({refused.kind})",
                f"islands use only the lantern.* API and their own element; {ISLANDS_GUIDE}",
            )
    for number in lines_of(_UNICODE_ESCAPE):
        yield error(
            path, number, SCRIPT_RULE, "unicode escapes in code aren't allowed", "write the name out in plain letters"
        )

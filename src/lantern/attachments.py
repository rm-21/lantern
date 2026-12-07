"""Files attached to threads: the kinds taken, how each is named, and how messages link to them (DESIGN.md §8.5).

A file is named by its contents, ``<sha256>.<extension>``, so the same file sent twice is one file,
and a file read back can be checked against its name. A message links to it at ``/api/files/<name>``:
an image as ``![name](…)``, shown in the message; any other kind as a link, which downloads. A file's
first bytes must be its kind's, and text must be UTF-8 without NUL, so nothing that a browser could
run (SVG, HTML) is taken under another kind's name.
"""

import hashlib
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

FILE_BYTES = 5 * 1024 * 1024
"""The largest file taken."""
URL_PREFIX = "/api/files/"
"""Where the site serves a file, followed by its name."""


@dataclass(frozen=True)
class Kind:
    """A kind of file a thread takes.

    Attributes:
        extension: The extension its name ends with.
        media_type: Its type, as browsers send and are sent it.
        shown: True for an image, shown in the message; any other kind is downloaded.
        fits: Whether bytes are of this kind.
    """

    extension: str
    media_type: str
    shown: bool
    fits: Callable[[bytes], bool]


def _starts(*prefixes: bytes) -> Callable[[bytes], bool]:
    return lambda data: data.startswith(prefixes)


def _webp(data: bytes) -> bool:
    return data.startswith(b"RIFF") and data[8:12] == b"WEBP"


def _text(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return b"\0" not in data


KINDS = (
    Kind("png", "image/png", shown=True, fits=_starts(b"\x89PNG\r\n\x1a\n")),
    Kind("jpg", "image/jpeg", shown=True, fits=_starts(b"\xff\xd8\xff")),
    Kind("webp", "image/webp", shown=True, fits=_webp),
    Kind("gif", "image/gif", shown=True, fits=_starts(b"GIF87a", b"GIF89a")),
    Kind("pdf", "application/pdf", shown=False, fits=_starts(b"%PDF-")),
    Kind("txt", "text/plain", shown=False, fits=_text),
    Kind("csv", "text/csv", shown=False, fits=_text),
    Kind("json", "application/json", shown=False, fits=_text),
)
"""Every kind taken; any other is refused."""

_NAME = re.compile(rf"[0-9a-f]{{64}}\.({'|'.join(kind.extension for kind in KINDS)})")
_LINKED = re.compile(rf"{re.escape(URL_PREFIX)}([0-9a-f]{{64}}\.[a-z]+)")


TOO_LARGE = f"the file is over {FILE_BYTES // (1024 * 1024)} MB: send a smaller one"
"""Why a file over ``FILE_BYTES`` is refused."""


class FileRefusedError(ValueError):
    """A file isn't taken; the message says why, and what is."""


def kind_of(media_type: str) -> Kind | None:
    """The kind sent as ``media_type`` (parameters such as ``charset`` are ignored); None for a kind not taken."""
    wanted = media_type.partition(";")[0].strip().lower()
    return next((kind for kind in KINDS if kind.media_type == wanted), None)


def kind_named(name: str) -> Kind | None:
    """The kind of the file ``name`` names; None when it isn't a file's name."""
    found = _NAME.fullmatch(name)
    return None if found is None else next(kind for kind in KINDS if kind.extension == found.group(1))


def name_of(kind: Kind, data: bytes) -> str:
    """The name a file is kept under: its contents' SHA-256, then its kind's extension.

    Raises:
        FileRefusedError: The file is empty, too large, or not of its kind.
    """
    if not data:
        raise FileRefusedError("the file is empty")
    if len(data) > FILE_BYTES:
        raise FileRefusedError(TOO_LARGE)
    if not kind.fits(data):
        raise FileRefusedError(f"the file isn't {kind.media_type}, as it was sent: {taken()}")
    return f"{hashlib.sha256(data).hexdigest()}.{kind.extension}"


def matches(name: str, data: bytes) -> bool:
    """Whether ``data`` is the file ``name`` names: its hash and its kind agree."""
    kind = kind_named(name)
    return kind is not None and kind.fits(data) and name.startswith(hashlib.sha256(data).hexdigest() + ".")


def linked(text: str) -> list[str]:
    """The names of the files a message's text links to, each once, in order."""
    return list(dict.fromkeys(name for name in _LINKED.findall(text) if kind_named(name) is not None))


def url(name: str) -> str:
    """The site's address of a file, from its name."""
    return f"{URL_PREFIX}{name}"


def taken() -> str:
    """The kinds taken, as a refusal says them."""
    shown = ", ".join(f".{kind.extension}" for kind in KINDS if kind.shown)
    downloaded = ", ".join(f".{kind.extension}" for kind in KINDS if not kind.shown)
    return f"send an image ({shown}) or a file to download ({downloaded}; text in UTF-8)"


def not_taken(media_type: str) -> str:
    """Why a file sent as ``media_type`` is refused: its kind isn't taken."""
    return f"files of type {media_type.partition(';')[0].strip() or 'unknown'} aren't taken: {taken()}"


def keep(folder: Path, name: str, data: bytes) -> Path:
    """Keep a file under its name in ``folder``, and give where; a copy already there is kept if it is the file.

    Raises:
        OSError: The folder or the file can't be read or written.
    """
    target = folder / name
    if not (target.is_file() and matches(name, target.read_bytes())):
        folder.mkdir(parents=True, exist_ok=True)
        partial = folder / f".{name}.{os.getpid()}.{threading.get_ident()}.partial"
        partial.write_bytes(data)
        partial.replace(target)  # a crash never leaves half a file under its name
    return target

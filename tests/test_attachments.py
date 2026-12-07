"""Files attached to threads: the kinds taken, their names, and the links to them (DESIGN.md §8.5)."""

import hashlib
from pathlib import Path

import pytest
from helpers import KIND, PNG

from lantern import attachments


@pytest.mark.parametrize(
    ("media_type", "data", "extension"),
    [
        ("image/png", PNG, "png"),
        ("image/jpeg", b"\xff\xd8\xff\xe0photo", "jpg"),
        ("image/webp", b"RIFF\x10\x00\x00\x00WEBPVP8 ", "webp"),
        ("image/gif", b"GIF89a...", "gif"),
        ("application/pdf", b"%PDF-1.7\n", "pdf"),
        ("text/plain; charset=utf-8", "a log line — ok\n".encode(), "txt"),
        ("text/csv", b"a,b\n1,2\n", "csv"),
        ("Application/JSON", b'{"a": 1}', "json"),
    ],
)
def test_a_file_is_named_by_its_contents_and_kind(media_type: str, data: bytes, extension: str) -> None:
    kind = attachments.kind_of(media_type)
    assert kind is not None
    name = attachments.name_of(kind, data)
    assert name == f"{hashlib.sha256(data).hexdigest()}.{extension}"
    assert attachments.kind_named(name) == kind
    assert attachments.matches(name, data)


@pytest.mark.parametrize("media_type", ["image/svg+xml", "text/html", "application/octet-stream", ""])
def test_kinds_that_could_run_or_are_unknown_are_not_taken(media_type: str) -> None:
    assert attachments.kind_of(media_type) is None


@pytest.mark.parametrize(
    ("media_type", "data", "said"),
    [
        ("image/png", b"<svg onload=alert(1)>", "the file isn't image/png, as it was sent"),
        ("application/pdf", PNG, "the file isn't application/pdf, as it was sent"),
        ("text/plain", b"\xff\xfe", "the file isn't text/plain, as it was sent"),
        ("text/plain", b"a\0b", "the file isn't text/plain, as it was sent"),
        ("image/png", b"", "the file is empty"),
        ("text/plain", b"a" * (attachments.FILE_BYTES + 1), "the file is over 5 MB: send a smaller one"),
    ],
)
def test_a_file_not_of_its_kind_empty_or_too_large_is_refused(media_type: str, data: bytes, said: str) -> None:
    kind = attachments.kind_of(media_type)
    assert kind is not None
    with pytest.raises(attachments.FileRefusedError, match=said):
        attachments.name_of(kind, data)


def test_a_file_of_the_largest_size_is_taken() -> None:
    kind = attachments.kind_of("text/plain")
    assert kind is not None
    attachments.name_of(kind, b"a" * attachments.FILE_BYTES)


@pytest.mark.parametrize(
    "name",
    [f"{'a' * 64}.svg", f"{'A' * 64}.png", f"{'a' * 63}.png", f"{'a' * 64}.png/..", f"../{'a' * 64}.png", "x.png"],
)
def test_only_a_hash_and_a_taken_extension_name_a_file(name: str) -> None:
    assert attachments.kind_named(name) is None


def test_other_contents_dont_match_a_name() -> None:
    name = f"{hashlib.sha256(PNG).hexdigest()}.png"
    assert not attachments.matches(name, PNG + b"!")
    assert not attachments.matches(name.replace(".png", ".pdf"), PNG)


def test_the_files_a_message_links_to_are_found_once_each_in_order() -> None:
    first, second = f"{'a' * 64}.png", f"{'b' * 64}.pdf"
    text = f"![x](/api/files/{first}) see [r](/api/files/{second}), again ![x](/api/files/{first})"
    text += f" /api/files/{'c' * 64}.svg"
    assert attachments.linked(text) == [first, second]
    assert attachments.url(first) == f"/api/files/{first}"


def test_a_refusal_names_every_kind_taken() -> None:
    said = attachments.taken()
    assert [kind.extension for kind in attachments.KINDS if f".{kind.extension}" in said] == [
        kind.extension for kind in attachments.KINDS
    ]
    assert attachments.not_taken("image/svg+xml; charset=x").startswith("files of type image/svg+xml aren't taken: ")
    assert attachments.not_taken("").startswith("files of type unknown aren't taken: ")


def test_a_file_is_kept_once_and_a_copy_that_isnt_it_is_replaced(tmp_path: Path) -> None:
    name = attachments.name_of(KIND["png"], PNG)
    assert attachments.keep(tmp_path / "files", name, PNG) == tmp_path / "files" / name
    assert [path.name for path in (tmp_path / "files").iterdir()] == [name]  # no partial file left
    written = (tmp_path / "files" / name).stat().st_mtime_ns
    (tmp_path / "files" / name).chmod(0o444)  # kept again, a copy that is the file isn't written
    attachments.keep(tmp_path / "files", name, PNG)
    assert (tmp_path / "files" / name).stat().st_mtime_ns == written
    (tmp_path / "files" / name).chmod(0o644)
    (tmp_path / "files" / name).write_bytes(PNG + b"cut")
    attachments.keep(tmp_path / "files", name, PNG)
    assert (tmp_path / "files" / name).read_bytes() == PNG


def test_the_design_names_every_kind_taken_and_the_images_shown() -> None:
    design = (Path(__file__).parent.parent / "DESIGN.md").read_text(encoding="utf-8")
    kinds = design[design.index("### 8.5 Files attached to threads") :].split("\n- **Names:**")[0]
    assert all(
        f".{kind.extension}`" in kinds or kind.media_type.split("/")[1].upper() in kinds.upper()
        for kind in attachments.KINDS
    )
    shown = "|".join(kind.extension for kind in attachments.KINDS if kind.shown)
    assert f"`/api/files/<sha256>.<{shown}>`" in design

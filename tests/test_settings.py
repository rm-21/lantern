"""This machine's settings file (DESIGN.md §5); the command's handling of a bad one is in test_cli_commands."""

from pathlib import Path

import pytest

from lantern import settings


def test_a_missing_or_empty_file_sets_nothing(tmp_path: Path) -> None:
    assert settings.load(tmp_path / "missing.yaml") == settings.Settings()
    (tmp_path / "empty.yaml").write_text("")
    assert settings.load(tmp_path / "empty.yaml") == settings.Settings()


def test_save_then_load_keeps_what_is_set(tmp_path: Path) -> None:
    file = tmp_path / "folder/settings.yaml"
    settings.save(file, settings.Settings(repo="https://github.com/example/lantern-notes.git"))
    assert file.read_text() == "repo: https://github.com/example/lantern-notes.git\n"
    assert settings.load(file) == settings.Settings(repo="https://github.com/example/lantern-notes.git")


def test_updated_strips_keeps_and_unsets() -> None:
    current = settings.Settings(repo="r", site="s")
    assert current.updated({"repo": " r2 ", "site": None}) == settings.Settings(repo="r2", site="s")
    assert current.updated({"site": "  "}) == settings.Settings(repo="r", site=None)


def test_need_repo_says_how_to_set_it() -> None:
    assert settings.Settings(repo="r").need_repo() == "r"
    with pytest.raises(settings.SettingsError, match="run `lantern setup --repo"):
        settings.Settings().need_repo()

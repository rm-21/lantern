"""This machine's settings for the command: where the notes repo and the site are (DESIGN.md §5).

They live in ``~/.config/lantern/settings.yaml``, written by ``lantern setup``, so the command needs
nothing from the shell or from an agent tool's settings. The token is kept apart (:mod:`lantern.auth`).
"""

import dataclasses
from dataclasses import dataclass
from pathlib import Path

import yaml

from lantern import space


class SettingsError(Exception):
    """The settings file is missing what a command needs, or is wrong; the message says what to run."""


@dataclass(frozen=True)
class Settings:
    """This machine's settings.

    Attributes:
        repo: The notes repo's URL, e.g. ``https://github.com/<owner>/lantern-notes.git``; None when unset.
        site: The site's address, e.g. ``https://lantern.example.com``; publish prints page URLs under it.
    """

    repo: str | None = None
    site: str | None = None

    def need_repo(self) -> str:
        """The notes repo's URL, which publishing needs.

        Raises:
            SettingsError: When it isn't set.
        """
        if self.repo is None:
            raise SettingsError(
                "the notes repo isn't set: run `lantern setup --repo https://github.com/<owner>/lantern-notes.git`"
            )
        return self.repo

    def updated(self, given: dict[str, str | None]) -> Settings:
        """These settings with some fields replaced.

        Args:
            given: New values by field name; None keeps a field, and empty text unsets it.

        Returns:
            The new settings.
        """
        changed = {name: value.strip() or None for name, value in given.items() if value is not None}
        return dataclasses.replace(self, **changed)


FIELDS = tuple(field.name for field in dataclasses.fields(Settings))
"""The settings' names, as the file and ``lantern setup`` spell them."""


def config_dir() -> Path:
    """This machine's Lantern configuration: ``~/.config/lantern``."""
    return Path.home() / ".config" / "lantern"


def cache_dir() -> Path:
    """This machine's Lantern cache, safe to delete: ``~/.cache/lantern``."""
    return Path.home() / ".cache" / "lantern"


def settings_file() -> Path:
    """The settings file: ``~/.config/lantern/settings.yaml``."""
    return config_dir() / "settings.yaml"


def load(file: Path) -> Settings:
    """Read the settings file.

    Args:
        file: The file.

    Returns:
        The settings; all unset when the file doesn't exist.

    Raises:
        SettingsError: When it can't be read, or isn't a YAML mapping of known fields holding text.
    """
    try:
        data = space.load_yaml(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except OSError as problem:
        raise SettingsError(f"{file} can't be read ({problem.strerror}): fix its permissions, or delete it") from None
    except (UnicodeDecodeError, yaml.YAMLError) as problem:
        detail = space.yaml_problem(problem) if isinstance(problem, yaml.YAMLError) else "isn't UTF-8"
        raise SettingsError(f"{file} can't be read ({detail}): fix it, or delete it and run `lantern setup`") from None
    data = {} if data is None else data
    if not isinstance(data, dict) or set(data) - set(FIELDS) or not all(isinstance(v, str) for v in data.values()):
        raise SettingsError(f"{file} must hold only {' and '.join(FIELDS)}, as text: fix it, or run `lantern setup`")
    return Settings().updated(data)


def save(file: Path, settings: Settings) -> None:
    """Write the settings file, leaving unset fields out.

    Args:
        file: The file; its folder is created if missing.
        settings: What to write.

    Raises:
        SettingsError: When the file can't be written.
    """
    fields = {name: value for name, value in dataclasses.asdict(settings).items() if value is not None}
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(yaml.safe_dump(fields, sort_keys=False), encoding="utf-8")
    except OSError as problem:
        raise SettingsError(
            f"{file} can't be written ({problem.strerror}): fix the permissions of its folder"
        ) from None

"""A project's ``lantern.yaml``: reading it, and listing the files it publishes (DESIGN.md §3.1)."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml

from lantern import space

CONFIG_NAME = "lantern.yaml"
CONFIG_VERSION = 1
FIELDS = ("version", "project_id", "name", "title", "summary", "root", "include", "exclude")


class ConfigError(Exception):
    """``lantern.yaml`` is missing or wrong, or names no file asked for; the message says what to fix."""


@dataclass(frozen=True)
class ProjectConfig:
    """A project's ``lantern.yaml``, validated.

    Attributes:
        project_dir: The folder holding ``lantern.yaml``.
        project_id: The project's permanent id, proving which project owns its folder in the space.
        name: The project's folder in the space.
        title: The project's title on the site.
        summary: One sentence shown on the home page.
        root: The folder, relative to ``project_dir``, whose files are published.
        include: Glob patterns, relative to ``root``, of the files to publish.
        exclude: Glob patterns, relative to ``root``, of files to leave out.
    """

    project_dir: Path
    project_id: str
    name: str
    title: str
    summary: str
    root: PurePosixPath
    include: tuple[str, ...]
    exclude: tuple[str, ...]

    @property
    def root_dir(self) -> Path:
        """The published folder on disk."""
        return self.project_dir / self.root


def find_project_dir(start: Path) -> Path:
    """Find the folder holding ``lantern.yaml``: ``start`` or the nearest folder above it.

    Args:
        start: Where to begin looking, usually the current directory.

    Returns:
        The project folder.

    Raises:
        ConfigError: No ``lantern.yaml`` was found.
    """
    for folder in (start, *start.parents):
        if (folder / CONFIG_NAME).is_file():
            return folder
    raise ConfigError(f"no {CONFIG_NAME} in {start} or any folder above it: run `lantern init` in the project")


def _relative_path_problem(value: object, *, inside: str) -> str | None:
    if not isinstance(value, str) or not value:
        return "must be a non-empty path or glob pattern"
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value:
        return f"must stay inside {inside}: no leading '/', no '..'"
    return None


def load(project_dir: Path) -> ProjectConfig:
    """Read and validate ``lantern.yaml``.

    Args:
        project_dir: The folder holding it.

    Returns:
        The validated config.

    Raises:
        ConfigError: The file is missing, isn't valid YAML, or has a wrong field. The message lists
            every problem found.
    """
    path = project_dir / CONFIG_NAME
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"{path} doesn't exist: run `lantern init`") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path} isn't UTF-8 text: save it as UTF-8") from None
    except OSError as problem:
        raise ConfigError(f"{path} can't be read ({problem.strerror}): check its permissions") from None
    except yaml.YAMLError as error:
        raise ConfigError(f"{path} isn't valid YAML: {space.yaml_problem(error)}") from None
    if not isinstance(data, Mapping):
        raise ConfigError(f"{path} must be a mapping of fields ({', '.join(FIELDS)})")

    problems = [f"unknown field '{key}': the fields are {', '.join(FIELDS)}" for key in data if key not in FIELDS]
    version = data.get("version")
    if type(version) is not int or version != CONFIG_VERSION:  # not True or 1.0, which equal 1
        problems.append(f"version must be {CONFIG_VERSION}")
    if not space.is_id(data.get("project_id")):
        problems.append("project_id must be the 10-character id `lantern init` made; never change it")
    if (name_problem := space.name_problem(data.get("name"))) is not None:
        problems.append(f"name {name_problem}")
    for key in ("title", "summary"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            problems.append(f"{key} must be a non-empty string")
    root = data.get("root", ".")
    if (root_problem := _relative_path_problem(root, inside="the project folder")) is not None:
        problems.append(f"root {root_problem}")
    elif not (project_dir / str(root)).is_dir():
        problems.append(f"root '{root}' isn't a folder in {project_dir}: create it, or point root at the notes")
    patterns: dict[str, tuple[str, ...]] = {}
    for key, default in (("include", ["**/*.md"]), ("exclude", [])):
        value = data.get(key, default)
        if not isinstance(value, list):
            problems.append(f"{key} must be a list of glob patterns")
            continue
        for pattern in value:
            if (pattern_problem := _relative_path_problem(pattern, inside="root")) is not None:
                problems.append(f"{key} pattern {pattern!r} {pattern_problem}")
        patterns[key] = tuple(str(pattern) for pattern in value)
    if problems:
        raise ConfigError(f"{path} has problems:\n" + "\n".join(f"  - {problem}" for problem in problems))

    return ProjectConfig(
        project_dir=project_dir,
        project_id=data["project_id"],
        name=data["name"],
        title=data["title"].strip(),
        summary=data["summary"].strip(),
        root=PurePosixPath(root),
        include=patterns["include"],
        exclude=patterns["exclude"],
    )


def project_files(config: ProjectConfig) -> dict[PurePosixPath, Path]:
    """List the files the project publishes, by their path in the space.

    Symbolic links are listed, not followed, so the checker can refuse them. ``.git`` folders are
    skipped.

    Args:
        config: The project's config.

    Returns:
        Each file's path in the space (``<name>/<path under root>``) mapped to the file on disk.
    """
    files: dict[PurePosixPath, Path] = {}
    root_dir = config.root_dir
    for folder, dirs, names in root_dir.walk():
        links = [entry for entry in dirs if (folder / entry).is_symlink()]
        dirs[:] = [entry for entry in dirs if entry not in links and entry != space.GIT_DIR]
        for entry in sorted([*names, *links]):
            relative = PurePosixPath((folder / entry).relative_to(root_dir).as_posix())
            if any(relative.full_match(pattern) for pattern in config.include) and not any(
                relative.full_match(pattern) for pattern in config.exclude
            ):
                files[config.name / relative] = folder / entry
    return files

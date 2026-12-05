"""The design kit's contract, as the checker reads it from ``kit/manifest.json`` (DESIGN.md §7.1)."""

import json
import re
from dataclasses import dataclass
from importlib import resources


@dataclass(frozen=True)
class RefusedName:
    """A name islands' scripts may not use.

    Attributes:
        name: The name, or a description of what the pattern catches.
        kind: Why it's refused: network, storage, navigation or dynamic code.
        pattern: The regular expression matched against the whole script, with comments removed and
            string, template and regex literals emptied.
    """

    name: str
    kind: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class FieldRule:
    """One field of a data block: its YAML type and, optionally, its allowed values."""

    type: str
    enum: tuple[str, ...] | None


@dataclass(frozen=True)
class DataBlockSchema:
    """What a data block (a fenced block such as ``lantern-chart``) may contain.

    Attributes:
        required: Fields that must be present.
        exactly_one_of: Fields of which exactly one must be present (empty for no such rule).
        fields: Every allowed field and its rule.
    """

    required: tuple[str, ...]
    exactly_one_of: tuple[str, ...]
    fields: dict[str, FieldRule]


@dataclass(frozen=True)
class KitManifest:
    """The kit's contract: what islands may contain and what data blocks look like.

    Attributes:
        version: The manifest's version.
        island_class: The class that marks an island's outer ``div``.
        island_attributes: Attributes every island's outer ``div`` must have.
        classes: The kit's classes; islands may use no others.
        outside_islands: Tags allowed outside islands, with their allowed attributes.
        global_attributes: Attributes allowed on every tag inside islands; a trailing ``*`` matches a prefix.
        tags: Tags allowed inside islands, with their own allowed attributes.
        url_attributes: Attributes holding a URL, which must be relative or ``https:``.
        script_type: The only ``type`` a script may have.
        refused: Names a script may not use.
        data_blocks: Data block schemas by fence language.
    """

    version: int
    island_class: str
    island_attributes: tuple[str, ...]
    classes: frozenset[str]
    outside_islands: dict[str, frozenset[str]]
    global_attributes: tuple[str, ...]
    tags: dict[str, frozenset[str]]
    url_attributes: frozenset[str]
    script_type: str
    refused: tuple[RefusedName, ...]
    data_blocks: dict[str, DataBlockSchema]

    def attribute_allowed(self, tag: str, attribute: str, *, inside_island: bool) -> bool:
        """Tell whether a tag may carry an attribute.

        Args:
            tag: The tag's name, lowercase.
            attribute: The attribute's name, lowercase.
            inside_island: Whether the tag is inside an island.

        Returns:
            True when the manifest allows it.
        """
        if not inside_island:
            return attribute in self.outside_islands.get(tag, frozenset())
        if attribute in self.tags.get(tag, frozenset()):
            return True
        return any(
            attribute.startswith(allowed[:-1]) if allowed.endswith("*") else attribute == allowed
            for allowed in self.global_attributes
        )


FIELD_TYPES: dict[str, type] = {"string": str, "list": list, "mapping": dict}
"""A data-block field's type, as the manifest names it, and the Python type YAML gives it."""


def _field_rule(block: str, field: str, rule: dict[str, object]) -> FieldRule:
    kind = rule["type"]
    if not isinstance(kind, str) or kind not in FIELD_TYPES:
        raise ValueError(f"manifest: {block}.{field} has type {kind!r}; the types are {', '.join(FIELD_TYPES)}")
    enum = rule.get("enum")
    return FieldRule(type=kind, enum=tuple(map(str, enum)) if isinstance(enum, list) else None)


def _refused(entry: dict[str, str]) -> RefusedName:
    pattern = entry.get("pattern") or rf"(?<![\w$]){re.escape(entry['name'])}(?![\w$])"
    return RefusedName(name=entry["name"], kind=entry["kind"], pattern=re.compile(pattern))


def parse_manifest(text: str) -> KitManifest:
    """Read a manifest from its JSON text.

    Args:
        text: The contents of ``manifest.json``.

    Returns:
        The manifest.

    Raises:
        ValueError: A data-block field has a type the checker doesn't know or names a field it doesn't
            have, or the island class isn't one of the kit's classes.
    """
    data = json.loads(text)
    html = data["html"]
    if data["island"]["class"] not in data["classes"]:
        raise ValueError(f"manifest: the island class {data['island']['class']!r} must be one of 'classes'")
    for name, schema in data["data_blocks"].items():
        for listed in (*schema.get("required", []), *schema.get("exactly_one_of", [])):
            if listed not in schema["fields"]:
                raise ValueError(f"manifest: {name} names {listed!r}, which isn't one of its fields")
    return KitManifest(
        version=data["version"],
        island_class=data["island"]["class"],
        island_attributes=tuple(data["island"]["required_attributes"]),
        classes=frozenset(data["classes"]),
        outside_islands={tag: frozenset(attrs) for tag, attrs in html["outside_islands"].items()},
        global_attributes=tuple(html["global_attributes"]),
        tags={tag: frozenset(attrs) for tag, attrs in html["tags"].items()},
        url_attributes=frozenset(html["url_attributes"]),
        script_type=data["script"]["type"],
        refused=tuple(_refused(entry) for entry in data["script"]["refused"]),
        data_blocks={
            name: DataBlockSchema(
                required=tuple(schema.get("required", [])),
                exactly_one_of=tuple(schema.get("exactly_one_of", [])),
                fields={field: _field_rule(name, field, rule) for field, rule in schema["fields"].items()},
            )
            for name, schema in data["data_blocks"].items()
        },
    )


def load_manifest() -> KitManifest:
    """Load the kit's manifest shipped with Lantern (``kit/manifest.json``).

    Returns:
        The manifest.
    """
    return parse_manifest(resources.files("lantern").joinpath("kit", "manifest.json").read_text(encoding="utf-8"))

"""``application*.yml|yaml`` (Spring Boot, Quarkus) flattened to dotted keys with their lines.

Files are composed with PyYAML's ``SafeLoader`` (node tree only: nothing is constructed, so no tag
can run code) and scalars are kept as written. Mappings become ``a.b.c``, sequences ``a[0]``, merge
keys ``<<`` are expanded in place.

Supported profile activation, one document of a multi-document file at a time:

- ``spring.config.activate.on-profile`` (Spring Boot 2.4+) and ``spring.profiles`` (older): a name,
  a comma list or a YAML list of names. Profile expressions (``!``, ``&``, ``|``, parentheses) are
  not supported: the document is marked :attr:`YamlDocument.unsupported_profile` and contributes
  nothing;
- Quarkus top-level sections ``"%dev":``, which become a document of their own for that profile.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from graphify.service_ports.config.entries import MalformedConfig
from graphify.service_ports.config.properties import split_profile

MAX_FLATTENED_ENTRIES = 100_000
_NULL_TAG = "tag:yaml.org,2002:null"
_MERGE_KEY = "<<"
_PROFILE_EXPRESSION_CHARACTERS = frozenset("!&|()")
_ACTIVATION_KEYS = ("spring.config.activate.on-profile", "spring.profiles")
_LIST_ITEM = "{prefix}[{index}]"

FlatEntries = dict[str, tuple[str, int]]


@dataclass(frozen=True)
class YamlDocument:
    profiles: tuple[str, ...]
    entries: FlatEntries = field(default_factory=dict)
    unsupported_profile: bool = False


def compose_documents(text: str) -> list[Node]:
    """Node trees of every document; malformed YAML raises :class:`MalformedConfig`."""
    try:
        return [node for node in yaml.compose_all(text, Loader=yaml.SafeLoader) if node is not None]
    except (yaml.YAMLError, RecursionError) as error:
        raise MalformedConfig(f"invalid YAML: {type(error).__name__}") from error


def flatten(node: Node, prefix: str = "") -> FlatEntries:
    """Dotted keys → (scalar as written, 1-based line); more than :data:`MAX_FLATTENED_ENTRIES`
    raises.
    """
    flat: FlatEntries = {}
    try:
        _flatten_into(node, prefix, flat)
    except RecursionError as error:
        raise MalformedConfig("nesting too deep") from error
    return flat


def parse_application_yaml(text: str) -> list[YamlDocument]:
    documents: list[YamlDocument] = []
    for node in compose_documents(text):
        documents.extend(_documents_of(node))
    return documents


def scalar_text(node: Node | None) -> str | None:
    if not isinstance(node, ScalarNode):
        return None
    return "" if node.tag == _NULL_TAG else str(node.value)


def mapping_items(node: Node) -> Iterator[tuple[str, Node]]:
    """Scalar keys of a mapping with their value nodes; other keys are skipped."""
    if isinstance(node, MappingNode):
        for key_node, value_node in node.value:
            key = scalar_text(key_node)
            if key is not None:
                yield key, value_node


def _flatten_into(node: Node, prefix: str, flat: FlatEntries) -> None:
    if len(flat) > MAX_FLATTENED_ENTRIES:
        raise MalformedConfig(f"more than {MAX_FLATTENED_ENTRIES} entries")
    if isinstance(node, MappingNode):
        for key, value in mapping_items(node):
            _flatten_into(value, prefix if key == _MERGE_KEY else _join(prefix, key), flat)
    elif isinstance(node, SequenceNode):
        for index, item in enumerate(node.value):
            _flatten_into(item, _LIST_ITEM.format(prefix=prefix, index=index), flat)
    elif prefix:
        flat[prefix] = (scalar_text(node) or "", node.start_mark.line + 1)


def _join(prefix: str, key: str) -> str:
    return f"{prefix}.{key}" if prefix else key


def _documents_of(node: Node) -> list[YamlDocument]:
    """The document itself plus one document per Quarkus ``"%profile":`` section."""
    sections: list[YamlDocument] = []
    plain: FlatEntries = {}
    for key, value in mapping_items(node):
        profiles, rest = split_profile(key + ".")
        if profiles:
            sections.append(YamlDocument(profiles, flatten(value, rest[:-1])))
        else:
            plain.update(flatten(value, key))
    return [_with_activation(plain), *sections]


def _with_activation(entries: FlatEntries) -> YamlDocument:
    activation = _activation_names(entries)
    remaining = {key: value for key, value in entries.items() if not _is_activation_key(key)}
    if activation is None:
        return YamlDocument((), remaining)
    if any(
        character in _PROFILE_EXPRESSION_CHARACTERS for name in activation for character in name
    ):
        return YamlDocument((), {}, unsupported_profile=True)
    return YamlDocument(activation, remaining)


def _activation_names(entries: FlatEntries) -> tuple[str, ...] | None:
    for activation_key in _ACTIVATION_KEYS:
        values = [
            value
            for key, (value, _) in entries.items()
            if key == activation_key
            or (key.startswith(activation_key + "[") and "." not in key[len(activation_key) :])
        ]
        if values:
            return tuple(
                name.strip() for value in values for name in value.split(",") if name.strip()
            )
    return None


def _is_activation_key(key: str) -> bool:
    return any(key == name or key.startswith(name + "[") for name in _ACTIVATION_KEYS)

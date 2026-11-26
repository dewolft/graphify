"""Helm ``values*.yaml``: environment variables, which the configuration placeholders of an
application may name.

Environment variables are taken from **any** list of mappings with a ``name`` and a ``value`` (or
``valueFrom``), at any depth and under any parent key: charts put them under ``env``, ``extraEnv``,
``settings``, inside containers… A ``valueFrom`` points outside the corpus (ConfigMap, Secret,
field): it is recorded as :attr:`EntryKind.EXTERNAL_REFERENCE` and never read. Values containing
``{{`` are Helm templates, recorded as :attr:`EntryKind.TEMPLATED`. Secret names and secret-shaped
values are recorded without their value.
"""

from __future__ import annotations

from yaml.nodes import MappingNode, Node, SequenceNode

from graphify.service_ports.config.entries import (
    ConfigEntry,
    EntryKind,
    MalformedConfig,
    Origin,
    entry,
)
from graphify.service_ports.config.yaml_config import compose_documents, mapping_items, scalar_text

_NAME = "name"
_VALUE = "value"
_VALUE_FROM = "valueFrom"
_TEMPLATE_OPEN = "{{"


def helm_variables(text: str, file: str) -> list[ConfigEntry]:
    variables: list[ConfigEntry] = []
    try:
        for document in compose_documents(text):
            _collect(document, file, variables)
    except RecursionError as error:
        raise MalformedConfig("nesting too deep") from error
    return variables


def _collect(node: Node, file: str, variables: list[ConfigEntry]) -> None:
    if isinstance(node, SequenceNode):
        if _is_variable_list(node):
            variables.extend(_variable(item, file) for item in node.value)
            return
        for item in node.value:
            _collect(item, file, variables)
    elif isinstance(node, MappingNode):
        for _key, value in mapping_items(node):
            _collect(value, file, variables)


def _is_variable_list(node: SequenceNode) -> bool:
    return bool(node.value) and all(_is_variable(item) for item in node.value)


def _is_variable(node: Node) -> bool:
    fields = dict(mapping_items(node))
    return bool(scalar_text(fields.get(_NAME))) and (_VALUE in fields or _VALUE_FROM in fields)


def _variable(node: Node, file: str) -> ConfigEntry:
    fields = dict(mapping_items(node))
    name = scalar_text(fields[_NAME]) or ""
    origin = Origin(file, node.start_mark.line + 1)
    if _VALUE_FROM in fields:
        return ConfigEntry(name, EntryKind.EXTERNAL_REFERENCE, None, origin)
    value = scalar_text(fields[_VALUE])
    if value is None:
        return ConfigEntry(name, EntryKind.TEMPLATED, None, origin)
    found = entry(name, value, origin)
    if found.kind is EntryKind.VALUE and _TEMPLATE_OPEN in value:
        return ConfigEntry(name, EntryKind.TEMPLATED, None, origin)
    return found

"""Building blocks shared by the Java recognizers: scope, owners, declared types, ports from
argument values.

Every port carries the declaration that handles or uses it (``owner_name``/``owner_line``, the line
where the declaration starts, annotations included, as Graphify records it) and, in
``attributes["role"]``, the edge the caller draws from that declaration to the port.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum

from tree_sitter import Node

from graphify.service_ports.annotations import ArgumentValue, Resolved, Unresolved
from graphify.service_ports.java_tree import (
    TYPE_DECLARATIONS,
    JavaFile,
    declaration_name,
    imports,
    package_name,
    text,
)
from graphify.service_ports.model import Direction, FileContext, LocalResolution, Port, PortKind

JAVA_SUFFIX = ".java"
ROLE = "role"
CONFIG_KEY = "config_key"
EXPRESSION = "expression"
JAVA_TYPE = "java_type"
_PLACEHOLDER_START = "${"
_PLACEHOLDER_END = "}"
_EXPRESSION_LANGUAGE_START = "#{"
_TEST_SOURCES = ("src", "test")
_OWNER_DECLARATIONS = TYPE_DECLARATIONS | {"method_declaration", "constructor_declaration"}
_VARIABLE_DECLARATIONS = frozenset({"field_declaration", "local_variable_declaration"})


class Role(str, Enum):
    """Edge from the owner declaration to the port."""

    HANDLES = "handles"
    INVOKES = "invokes"
    INJECTS = "injects"


class Reason(str, Enum):
    """Why a recognizer could not compute the key; the annotation reader adds its own reasons."""

    PLACEHOLDER = "placeholder"
    EXPRESSION_LANGUAGE = "expression_language"
    TOPIC_PATTERN = "topic_pattern"
    MISSING_ARGUMENT = "missing_argument"
    PROTO_PACKAGE_UNKNOWN = "proto_package_unknown"
    SERVICE_TYPE_UNKNOWN = "service_type_unknown"


def is_test_source(relative: str) -> bool:
    """Test code declares fake topics and services: the recognizers give it no ports."""
    parts = relative.split("/")
    return any(tuple(parts[index : index + 2]) == _TEST_SOURCES for index in range(len(parts) - 1))


def should_scan(context: FileContext, markers: tuple[bytes, ...]) -> bool:
    """Java main sources that mention at least one marker (a cheap filter before parsing)."""
    if not context.relative.endswith(JAVA_SUFFIX) or is_test_source(context.relative):
        return False
    return any(marker in context.source for marker in markers)


def line_of(node: Node | None) -> int:
    return 0 if node is None else node.start_point[0] + 1


@dataclass(frozen=True)
class Owner:
    name: str
    line: int


def owner_of(declaration: Node) -> Owner:
    return Owner(declaration_name(declaration), line_of(declaration))


def enclosing_owner(node: Node, types_only: bool = False) -> Owner:
    """Innermost method, constructor or type declaration containing ``node``."""
    wanted = TYPE_DECLARATIONS if types_only else _OWNER_DECLARATIONS
    current = node.parent
    while current is not None and current.type not in wanted:
        current = current.parent
    return Owner("", 0) if current is None else owner_of(current)


def simple_type(type_node: Node | None) -> str:
    """``KafkaTemplate<String, String>`` → ``KafkaTemplate``; ``org.example.Emitter<T>`` →
    ``Emitter``.
    """
    if type_node is None:
        return ""
    if type_node.type == "generic_type" and type_node.named_children:
        type_node = type_node.named_children[0]
    return text(type_node).rsplit(".", 1)[-1]


def written_type(type_node: Node | None) -> str:
    """Type as written, without type arguments: ``OrderGrpc.OrderBlockingStub<T>`` →
    ``OrderGrpc.OrderBlockingStub``.
    """
    if type_node is not None and type_node.type == "generic_type" and type_node.named_children:
        type_node = type_node.named_children[0]
    return text(type_node)


def qualify(written: str, java_file: JavaFile) -> str:
    """Fully qualified name of a type written in ``java_file``: through an explicit import,
    otherwise the file's package (wildcard imports are not followed: with one present the name stays
    as written).
    """
    first, _, rest = written.partition(".")
    if first[:1].islower():
        return written
    imported = next(
        (
            entry.name
            for entry in imports(java_file.root)
            if not entry.static and not entry.wildcard and entry.simple_name == first
        ),
        "",
    )
    if imported:
        return f"{imported}.{rest}" if rest else imported
    if any(entry.wildcard and not entry.static for entry in imports(java_file.root)):
        return written
    package = package_name(java_file.root)
    return f"{package}.{written}" if package else written


def declared_types(java_file: JavaFile) -> dict[str, set[str]]:
    """Simple type names of the fields, parameters and local variables of the file, by variable
    name.

    Scopes are not separated: a name declared with several types in one file keeps all of them.
    """
    found: dict[str, set[str]] = {}
    stack = [java_file.root]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        for name, type_name in _declared_names(node):
            found.setdefault(name, set()).add(type_name)
    return found


def _declared_names(node: Node) -> list[tuple[str, str]]:
    type_name = simple_type(node.child_by_field_name("type"))
    if node.type == "formal_parameter":
        return [(text(node.child_by_field_name("name")), type_name)]
    if node.type in _VARIABLE_DECLARATIONS:
        return [
            (text(declarator.child_by_field_name("name")), type_name)
            for declarator in node.children_by_field_name("declarator")
        ]
    return []


@dataclass(frozen=True)
class PortShape:
    """What a recognized name turns into: ``key_of`` builds the interface key from the name and
    ``config_key`` (a ``str.format`` template on the name) is the configuration key that maps it
    further, if any.
    """

    kind: PortKind
    direction: Direction
    role: Role
    key_of: Callable[[str], str]
    config_key: str = ""
    name_attribute: str = ""


def ports_from_value(
    shape: PortShape,
    value: ArgumentValue | None,
    line: int,
    owner: Owner,
    attributes: Mapping[str, object] | None = None,
) -> list[Port]:
    """One port per resolved name; an unresolved value gives one unresolved port with its
    expression, a missing argument (``None``) one unresolved port too.
    """
    base = {ROLE: shape.role, **(attributes or {})}
    if value is None:
        return [_port(shape, None, line, owner, base, Reason.MISSING_ARGUMENT.value)]
    if isinstance(value, Unresolved):
        port_attributes = {**base, EXPRESSION: value.expression}
        return [_port(shape, None, line, owner, port_attributes, value.reason.value)]
    return [_port_for_name(shape, name, line, owner, base) for name in value.values]


def _port_for_name(
    shape: PortShape, name: str, line: int, owner: Owner, base: dict[str, object]
) -> Port:
    attributes = dict(base)
    if shape.name_attribute:
        attributes[shape.name_attribute] = name
    if name.startswith(_EXPRESSION_LANGUAGE_START):
        return _port(
            shape,
            None,
            line,
            owner,
            {**attributes, EXPRESSION: name},
            Reason.EXPRESSION_LANGUAGE.value,
        )
    if _PLACEHOLDER_START in name:
        return _port(
            shape,
            None,
            line,
            owner,
            {**attributes, **placeholder_attributes(name)},
            Reason.PLACEHOLDER.value,
        )
    if shape.config_key:
        attributes[CONFIG_KEY] = shape.config_key.format(name)
    return _port(shape, shape.key_of(name), line, owner, attributes, "")


def placeholder_attributes(value: str) -> dict[str, str]:
    """``${key:default}`` → placeholder, configuration key and default; a placeholder inside a
    longer value keeps only the placeholder (the configuration step resolves it).
    """
    attributes = {"placeholder": value}
    inner = value[len(_PLACEHOLDER_START) : -len(_PLACEHOLDER_END)]
    whole = value.startswith(_PLACEHOLDER_START) and value.endswith(_PLACEHOLDER_END)
    if not whole or _PLACEHOLDER_START in inner or _PLACEHOLDER_END in inner:
        return attributes
    key, separator, default = inner.partition(":")
    attributes[CONFIG_KEY] = key
    if separator:
        attributes["default"] = default
    return attributes


def resolved_port(
    shape: PortShape, key: str, line: int, owner: Owner, attributes: Mapping[str, object]
) -> Port:
    return _port(shape, key, line, owner, {ROLE: shape.role, **attributes}, "")


def unresolved_port(
    shape: PortShape, reason: Reason, line: int, owner: Owner, attributes: Mapping[str, object]
) -> Port:
    return _port(shape, None, line, owner, {ROLE: shape.role, **attributes}, reason.value)


def _port(
    shape: PortShape,
    key: str | None,
    line: int,
    owner: Owner,
    attributes: dict[str, object],
    reason: str,
) -> Port:
    resolution = LocalResolution.UNRESOLVED if reason else LocalResolution.RESOLVED
    return Port(
        shape.kind,
        key,
        shape.direction,
        line,
        owner.name,
        owner.line,
        attributes,
        resolution,
        reason,
    )


def single(value: ArgumentValue | None) -> str | None:
    return value.values[0] if isinstance(value, Resolved) and len(value.values) == 1 else None

"""Shared tree-sitter Java parsing: pure functions over the syntax tree, used by annotations and
recognizers.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import tree_sitter_java
from tree_sitter import Language, Node, Parser, Tree

JAVA = Language(tree_sitter_java.language())
TYPE_DECLARATIONS = frozenset(
    {
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "record_declaration",
        "annotation_type_declaration",
    }
)
ANNOTATION_TYPES = frozenset({"annotation", "marker_annotation"})
FIELD_DECLARATIONS = frozenset({"field_declaration", "constant_declaration"})
_IMPLICIT_CONSTANT_BODIES = frozenset({"interface_body", "annotation_type_body"})


def parse(source: bytes) -> Tree:
    return Parser(JAVA).parse(source)


def text(node: Node | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.decode("utf-8", "replace")


def walk(node: Node) -> Iterator[Node]:
    """Pre-order traversal without recursion (deeply nested sources must not hit the recursion
    limit).
    """
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def find_all(node: Node, types: frozenset[str]) -> list[Node]:
    return [child for child in walk(node) if child.type in types]


def enclosing_types(node: Node) -> list[Node]:
    """Type declarations that contain ``node``, innermost first."""
    found = []
    current = node.parent
    while current is not None:
        if current.type in TYPE_DECLARATIONS:
            found.append(current)
        current = current.parent
    return found


def declaration_name(declaration: Node) -> str:
    return text(declaration.child_by_field_name("name"))


def annotation_name(annotation: Node) -> str:
    """Simple name: ``@org.example.Incoming`` and ``@Incoming`` are both ``Incoming``."""
    return text(annotation.child_by_field_name("name")).rsplit(".", 1)[-1]


def modifiers(declaration: Node) -> Node | None:
    return next((child for child in declaration.children if child.type == "modifiers"), None)


def annotations_of(declaration: Node) -> list[Node]:
    found = modifiers(declaration)
    return (
        []
        if found is None
        else [child for child in found.named_children if child.type in ANNOTATION_TYPES]
    )


def has_modifier(declaration: Node, keyword: str) -> bool:
    found = modifiers(declaration)
    return found is not None and any(child.type == keyword for child in found.children)


def is_constant(field_declaration: Node) -> bool:
    """``static final`` field, or any field of an interface or annotation type (implicitly ``static
    final``).
    """
    body = field_declaration.parent
    if body is not None and body.type in _IMPLICIT_CONSTANT_BODIES:
        return True
    return has_modifier(field_declaration, "static") and has_modifier(field_declaration, "final")


def member_fields(type_declaration: Node) -> list[Node]:
    """Field declarations directly in the type body (enum constants' bodies and nested types
    excluded).
    """
    body = type_declaration.child_by_field_name("body")
    if body is None:
        return []
    members = list(body.named_children)
    for child in body.named_children:
        if child.type == "enum_body_declarations":
            members.extend(child.named_children)
    return [member for member in members if member.type in FIELD_DECLARATIONS]


def declarators(field_declaration: Node) -> list[Node]:
    return field_declaration.children_by_field_name("declarator")


@dataclass(frozen=True)
class Import:
    name: str
    static: bool
    wildcard: bool

    @property
    def simple_name(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def container(self) -> str:
        return self.name.rsplit(".", 1)[0] if "." in self.name else ""


def imports(root: Node) -> list[Import]:
    found = []
    for declaration in root.named_children:
        if declaration.type != "import_declaration":
            continue
        name = next(
            (
                text(child)
                for child in declaration.named_children
                if child.type in ("scoped_identifier", "identifier")
            ),
            "",
        )
        static = any(child.type == "static" for child in declaration.children)
        wildcard = any(child.type == "asterisk" for child in declaration.children)
        found.append(Import(name, static, wildcard))
    return found


def package_name(root: Node) -> str:
    declaration = next(
        (child for child in root.named_children if child.type == "package_declaration"), None
    )
    if declaration is None:
        return ""
    return next(
        (
            text(child)
            for child in declaration.named_children
            if child.type in ("scoped_identifier", "identifier")
        ),
        "",
    )


@dataclass(frozen=True)
class JavaFile:
    """A parsed Java source; ``relative`` is its path inside the corpus, ``/``-separated."""

    relative: str
    tree: Tree

    @classmethod
    def parse(cls, relative: str, source: bytes) -> JavaFile:
        return cls(relative, parse(source))

    @property
    def root(self) -> Node:
        return self.tree.root_node

    @property
    def directory(self) -> str:
        return self.relative.rsplit("/", 1)[0] if "/" in self.relative else ""

    def type_named(self, name: str) -> Node | None:
        return next(
            (
                node
                for node in find_all(self.root, TYPE_DECLARATIONS)
                if declaration_name(node) == name
            ),
            None,
        )

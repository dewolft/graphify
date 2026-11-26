"""Values of Java annotation arguments, computed from the syntax tree without running the code.

Resolved: string literals (escape sequences decoded), ``value =`` and named elements, arrays ``{"a",
"b"}``, ``static final`` constants of the enclosing classes, constants of another class of the
repository (simple name through an import, a static import, the same package, or a fully qualified
name), and ``+`` concatenations of any of these. Everything else is :class:`Unresolved` with a
reason, never guessed.

Constants of other classes come from a :class:`ConstantIndex`, which reads files only through the
function it is given and parses each file at most once.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import Enum
from tree_sitter import Node

from graphify.service_ports.java_tree import (
    TYPE_DECLARATIONS,
    Import,
    JavaFile,
    declaration_name,
    declarators,
    enclosing_types,
    imports,
    is_constant,
    member_fields,
    text,
)

MAX_CONSTANT_DEPTH = 16
_EXPRESSION_MAX_CHARS = 200
_VALUE_ELEMENT = "value"
_JAVA_SUFFIX = ".java"
_TEXT_BLOCK_QUOTES = '"""'
_UNICODE_DIGITS = 4
_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    "s": " ",
    "0": "\0",
    '"': '"',
    "'": "'",
    "\\": "\\",
}


class UnresolvedReason(str, Enum):
    UNKNOWN_CONSTANT = "unknown_constant"
    NOT_CONSTANT = "not_constant"
    UNKNOWN_CLASS = "unknown_class"
    AMBIGUOUS_CLASS = "ambiguous_class"
    UNSUPPORTED_EXPRESSION = "unsupported_expression"
    UNSUPPORTED_ESCAPE = "unsupported_escape"
    CONSTANT_CHAIN_TOO_DEEP = "constant_chain_too_deep"


@dataclass(frozen=True)
class Resolved:
    values: tuple[str, ...]


@dataclass(frozen=True)
class Unresolved:
    reason: UnresolvedReason
    expression: str


ArgumentValue = Resolved | Unresolved
Reader = Callable[[str], bytes | None]


@dataclass
class ConstantIndex:
    """Repository classes by simple name (from the file name), parsed on demand through ``read``."""

    java_files: Iterable[str]
    read: Reader
    _by_name: dict[str, list[str]] = field(init=False, default_factory=dict)
    _parsed: dict[str, JavaFile | None] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        for relative in self.java_files:
            if relative.endswith(_JAVA_SUFFIX):
                name = relative.rsplit("/", 1)[-1][: -len(_JAVA_SUFFIX)]
                self._by_name.setdefault(name, []).append(relative)

    def find_class(self, qualified: str, referrer: JavaFile) -> JavaFile | UnresolvedReason:
        """``qualified`` is a simple or dotted class name as written in ``referrer``."""
        simple = qualified.rsplit(".", 1)[-1]
        candidates = self._by_name.get(simple, [])
        chosen = _choose(candidates, _qualified_hint(qualified, referrer), referrer.directory)
        if isinstance(chosen, UnresolvedReason):
            return chosen
        parsed = self._parse(chosen)
        return UnresolvedReason.UNKNOWN_CLASS if parsed is None else parsed

    def _parse(self, relative: str) -> JavaFile | None:
        if relative not in self._parsed:
            source = self.read(relative)
            self._parsed[relative] = None if source is None else JavaFile.parse(relative, source)
        return self._parsed[relative]


def _qualified_hint(qualified: str, referrer: JavaFile) -> str:
    if "." in qualified:
        return qualified
    return next(
        (
            entry.name
            for entry in imports(referrer.root)
            if not entry.static and not entry.wildcard and entry.simple_name == qualified
        ),
        "",
    )


def _choose(candidates: list[str], hint: str, directory: str) -> str | UnresolvedReason:
    if hint:
        suffix = "/" + hint.replace(".", "/") + _JAVA_SUFFIX
        candidates = [relative for relative in candidates if ("/" + relative).endswith(suffix)]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        return UnresolvedReason.UNKNOWN_CLASS
    same_package = [relative for relative in candidates if relative.rsplit("/", 1)[0] == directory]
    return same_package[0] if len(same_package) == 1 else UnresolvedReason.AMBIGUOUS_CLASS


def annotation_arguments(
    annotation: Node, java_file: JavaFile, index: ConstantIndex | None = None
) -> dict[str, ArgumentValue]:
    """Element name → value; a single unnamed argument is ``value``. A marker annotation has no
    arguments.
    """
    arguments = annotation.child_by_field_name("arguments")
    if arguments is None:
        return {}
    evaluator = _Evaluator(index)
    values: dict[str, ArgumentValue] = {}
    for child in arguments.named_children:
        if child.type == "element_value_pair":
            name = text(child.child_by_field_name("key"))
            values[name] = evaluator.evaluate(child.child_by_field_name("value"), java_file, 0)
        else:
            values[_VALUE_ELEMENT] = evaluator.evaluate(child, java_file, 0)
    return values


def expression_value(
    node: Node | None, java_file: JavaFile, index: ConstantIndex | None = None
) -> ArgumentValue:
    """Value of a constant expression outside an annotation (a call argument), same rules."""
    return _Evaluator(index).evaluate(node, java_file, 0)


def class_constant(
    owner: str, name: str, java_file: JavaFile, index: ConstantIndex
) -> ArgumentValue:
    """Constant ``name`` of the repository class ``owner`` (simple or dotted, as written in
    ``java_file``).
    """
    return _Evaluator(index).foreign_constant(owner, name, java_file, 0)


def _unresolved(reason: UnresolvedReason, node: Node | None) -> Unresolved:
    return Unresolved(reason, text(node)[:_EXPRESSION_MAX_CHARS])


@dataclass
class _Evaluator:
    index: ConstantIndex | None

    def evaluate(self, node: Node | None, java_file: JavaFile, depth: int) -> ArgumentValue:
        if node is None:
            return _unresolved(UnresolvedReason.UNSUPPORTED_EXPRESSION, node)
        if depth > MAX_CONSTANT_DEPTH:
            return _unresolved(UnresolvedReason.CONSTANT_CHAIN_TOO_DEEP, node)
        handler = _HANDLERS.get(node.type)
        if handler is None:
            return _unresolved(UnresolvedReason.UNSUPPORTED_EXPRESSION, node)
        return handler(self, node, java_file, depth)

    def string_literal(self, node: Node, _java_file: JavaFile, _depth: int) -> ArgumentValue:
        if text(node).startswith(_TEXT_BLOCK_QUOTES):
            return _unresolved(UnresolvedReason.UNSUPPORTED_EXPRESSION, node)
        parts = []
        for child in node.named_children:
            part = text(child) if child.type == "string_fragment" else _decode_escape(child)
            if part is None:
                return _unresolved(UnresolvedReason.UNSUPPORTED_ESCAPE, node)
            parts.append(part)
        return Resolved(("".join(parts),))

    def parenthesized(self, node: Node, java_file: JavaFile, depth: int) -> ArgumentValue:
        inner = node.named_children[0] if node.named_children else None
        return self.evaluate(inner, java_file, depth)

    def concatenation(self, node: Node, java_file: JavaFile, depth: int) -> ArgumentValue:
        if text(node.child_by_field_name("operator")) != "+":
            return _unresolved(UnresolvedReason.UNSUPPORTED_EXPRESSION, node)
        left = self.evaluate(node.child_by_field_name("left"), java_file, depth)
        if isinstance(left, Unresolved):
            return left
        right = self.evaluate(node.child_by_field_name("right"), java_file, depth)
        if isinstance(right, Unresolved):
            return right
        if len(left.values) != 1 or len(right.values) != 1:
            return _unresolved(UnresolvedReason.UNSUPPORTED_EXPRESSION, node)
        return Resolved((left.values[0] + right.values[0],))

    def array(self, node: Node, java_file: JavaFile, depth: int) -> ArgumentValue:
        values: list[str] = []
        for element in node.named_children:
            value = self.evaluate(element, java_file, depth)
            if isinstance(value, Unresolved):
                return value
            values.extend(value.values)
        return Resolved(tuple(values))

    def identifier(self, node: Node, java_file: JavaFile, depth: int) -> ArgumentValue:
        name = text(node)
        for declaration in enclosing_types(node):
            found = self._constant_in(declaration, name, java_file, depth)
            if found is not None:
                return found
        return self._static_import(node, name, java_file, depth)

    def field_access(self, node: Node, java_file: JavaFile, depth: int) -> ArgumentValue:
        owner = text(node.child_by_field_name("object"))
        name = text(node.child_by_field_name("field"))
        declaration = _local_type(node, owner.rsplit(".", 1)[-1])
        if declaration is not None:
            found = self._constant_in(declaration, name, java_file, depth)
            return found or _unresolved(UnresolvedReason.UNKNOWN_CONSTANT, node)
        found = self.foreign_constant(owner, name, java_file, depth)
        return _with_expression(found, node)

    def _static_import(
        self, node: Node, name: str, java_file: JavaFile, depth: int
    ) -> ArgumentValue:
        static_imports = [entry for entry in imports(java_file.root) if entry.static]
        for entry in _explicit_first(static_imports, name):
            owner = entry.name if entry.wildcard else entry.container
            found = self.foreign_constant(owner, name, java_file, depth)
            if not (entry.wildcard and _is_missing(found)):
                return _with_expression(found, node)
        return _unresolved(UnresolvedReason.UNKNOWN_CONSTANT, node)

    def foreign_constant(
        self, owner: str, name: str, java_file: JavaFile, depth: int
    ) -> ArgumentValue:
        if self.index is None:
            return Unresolved(UnresolvedReason.UNKNOWN_CLASS, "")
        found = self.index.find_class(owner, java_file)
        if isinstance(found, UnresolvedReason):
            return Unresolved(found, "")
        declaration = found.type_named(owner.rsplit(".", 1)[-1])
        if declaration is None:
            return Unresolved(UnresolvedReason.UNKNOWN_CLASS, "")
        constant = self._constant_in(declaration, name, found, depth)
        return constant or Unresolved(UnresolvedReason.UNKNOWN_CONSTANT, "")

    def _constant_in(
        self, declaration: Node, name: str, java_file: JavaFile, depth: int
    ) -> ArgumentValue | None:
        """``None`` when the type declares no field with that name."""
        for field_declaration in member_fields(declaration):
            for declarator in declarators(field_declaration):
                if text(declarator.child_by_field_name("name")) != name:
                    continue
                initializer = declarator.child_by_field_name("value")
                if not is_constant(field_declaration) or initializer is None:
                    return _unresolved(UnresolvedReason.NOT_CONSTANT, declarator)
                return self.evaluate(initializer, java_file, depth + 1)
        return None


_HANDLERS: dict[str, Callable[[_Evaluator, Node, JavaFile, int], ArgumentValue]] = {
    "string_literal": _Evaluator.string_literal,
    "parenthesized_expression": _Evaluator.parenthesized,
    "binary_expression": _Evaluator.concatenation,
    "element_value_array_initializer": _Evaluator.array,
    "identifier": _Evaluator.identifier,
    "field_access": _Evaluator.field_access,
}


def _decode_escape(node: Node) -> str | None:
    """``None`` for anything that is not a supported escape sequence (octal, string templates)."""
    if node.type != "escape_sequence":
        return None
    body = text(node)[1:]
    if body.startswith("u"):
        digits = body.lstrip("u")
        return chr(int(digits, 16)) if len(digits) == _UNICODE_DIGITS and _is_hex(digits) else None
    return _ESCAPES.get(body)


def _is_hex(digits: str) -> bool:
    return all(character in "0123456789abcdefABCDEF" for character in digits)


def _local_type(node: Node, simple_name: str) -> Node | None:
    """An enclosing type, or a type declared in the same file, named ``simple_name``."""
    for declaration in enclosing_types(node):
        if declaration_name(declaration) == simple_name:
            return declaration
    root = node
    while root.parent is not None:
        root = root.parent
    return next(
        (
            child
            for child in root.named_children
            if child.type in TYPE_DECLARATIONS and declaration_name(child) == simple_name
        ),
        None,
    )


def _explicit_first(static_imports: list[Import], name: str) -> list[Import]:
    explicit = [
        entry for entry in static_imports if not entry.wildcard and entry.simple_name == name
    ]
    return explicit + [entry for entry in static_imports if entry.wildcard]


def _is_missing(value: ArgumentValue) -> bool:
    return isinstance(value, Unresolved) and value.reason in (
        UnresolvedReason.UNKNOWN_CONSTANT,
        UnresolvedReason.UNKNOWN_CLASS,
    )


def _with_expression(value: ArgumentValue, node: Node) -> ArgumentValue:
    """Reasons found in another class carry the expression as written where it is used."""
    if isinstance(value, Unresolved) and not value.expression:
        return _unresolved(value.reason, node)
    return value

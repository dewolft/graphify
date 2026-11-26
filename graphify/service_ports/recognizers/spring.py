"""Spring Kafka, Spring Cloud Stream and Kafka Streams recognizer.

Calls are recognized by the declared type of the receiver (field, parameter or local variable of the
file), not by its name: ``template.send("t", …)`` counts when ``template`` is a ``KafkaTemplate``.
In a call chain the receiver type is not inferred; a chain that starts from a Kafka Streams object
is taken as a ``KStream`` (enough for ``builder.stream("a").filter(…).to("b")``).

Placeholders (``${key:default}``) and SpEL (``#{…}``) give unresolved ports with the placeholder or
the expression as attribute: the per-environment configuration resolves the placeholders.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial

from tree_sitter import Node

from graphify.service_ports.annotations import (
    ArgumentValue,
    ConstantIndex,
    annotation_arguments,
    expression_value,
)
from graphify.service_ports.java_tree import JavaFile, annotation_name, annotations_of, text, walk
from graphify.service_ports.model import (
    ChannelDirection,
    Direction,
    FileContext,
    Port,
    PortKind,
    channel_key,
    topic_key,
)
from graphify.service_ports.recognizers.shared import (
    PortShape,
    Reason,
    Role,
    declared_types,
    enclosing_owner,
    line_of,
    owner_of,
    ports_from_value,
    should_scan,
    simple_type,
    single,
    unresolved_port,
)

MARKERS = (b"@KafkaListener", b"KafkaTemplate", b"StreamBridge", b"StreamsBuilder", b"KStream")
KAFKA_LISTENER = "KafkaListener"
TOPICS = "topics"
TOPIC_PATTERN = "topicPattern"
GROUP_ID = "groupId"
PRODUCER_RECORD = "ProducerRecord"
STREAM = "KStream"
STREAMS_TYPES = frozenset(
    {"StreamsBuilder", "KStream", "KTable", "KGroupedStream", "KGroupedTable"}
)
COLLECTION_FACTORIES = frozenset({"of", "asList"})
RECEIVER_FROM_CHAIN = "receiver_from_chain"

_TOPIC_SOURCE = PortShape(PortKind.TOPIC, Direction.REQUIRES, Role.HANDLES, topic_key)
_TOPIC_SINK = PortShape(PortKind.TOPIC, Direction.PROVIDES, Role.INVOKES, topic_key)
_BINDING = PortShape(
    PortKind.CHANNEL,
    Direction.PROVIDES,
    Role.INVOKES,
    partial(channel_key, ChannelDirection.OUT),
    "spring.cloud.stream.bindings.{}.destination",
    "binding",
)

# (receiver type, method) → port of the first argument.
INVOCATIONS = {
    ("KafkaTemplate", "send"): _TOPIC_SINK,
    ("StreamBridge", "send"): _BINDING,
    ("StreamsBuilder", "stream"): _TOPIC_SOURCE,
    ("StreamsBuilder", "table"): _TOPIC_SOURCE,
    ("StreamsBuilder", "globalTable"): _TOPIC_SOURCE,
    (STREAM, "to"): _TOPIC_SINK,
}
_RECEIVER_TYPES = frozenset(receiver for receiver, _ in INVOCATIONS)


@dataclass
class _Scan:
    java_file: JavaFile
    index: ConstantIndex | None
    types: dict[str, set[str]] = field(init=False)

    def __post_init__(self) -> None:
        self.types = declared_types(self.java_file)

    def variable_type(self, node: Node | None) -> str:
        """Known receiver type of ``name`` or ``this.name``; empty for anything else."""
        if (
            node is not None
            and node.type == "field_access"
            and text(node.child_by_field_name("object")) == "this"
        ):
            node = node.child_by_field_name("field")
        if node is None or node.type != "identifier":
            return ""
        return next(
            (
                type_name
                for type_name in sorted(self.types.get(text(node), ()))
                if type_name in _RECEIVER_TYPES or type_name in STREAMS_TYPES
            ),
            "",
        )


def recognize(context: FileContext, index: ConstantIndex | None = None) -> list[Port]:
    """Ports of one Java file; ``index`` resolves constants of the rest of the repository."""
    if not should_scan(context, MARKERS):
        return []
    scan = _Scan(JavaFile.parse(context.relative, context.source), index)
    ports: list[Port] = []
    for node in walk(scan.java_file.root):
        handler = _HANDLERS.get(node.type)
        if handler is not None:
            ports.extend(handler(scan, node))
    return ports


def _listener(scan: _Scan, declaration: Node) -> list[Port]:
    """``@KafkaListener`` on a method, or on a class whose ``@KafkaHandler`` methods it dispatches
    to.
    """
    ports: list[Port] = []
    for annotation in annotations_of(declaration):
        if annotation_name(annotation) == KAFKA_LISTENER:
            ports.extend(_listener_ports(scan, annotation, declaration))
    return ports


def _listener_ports(scan: _Scan, annotation: Node, declaration: Node) -> list[Port]:
    arguments = annotation_arguments(annotation, scan.java_file, scan.index)
    owner = owner_of(declaration)
    line = line_of(annotation)
    group = single(arguments.get(GROUP_ID))
    extra = {} if group is None else {"group_id": group}
    if TOPIC_PATTERN in arguments and TOPICS not in arguments:
        pattern = arguments[TOPIC_PATTERN]
        return [
            unresolved_port(
                _TOPIC_SOURCE,
                Reason.TOPIC_PATTERN,
                line,
                owner,
                {**extra, "pattern": single(pattern) or text(annotation)},
            )
        ]
    return ports_from_value(_TOPIC_SOURCE, arguments.get(TOPICS), line, owner, extra)


def _invocation(scan: _Scan, invocation: Node) -> list[Port]:
    name_node = invocation.child_by_field_name("name")
    receiver_type, through_chain = _receiver_type(scan, invocation)
    shape = INVOCATIONS.get((receiver_type, text(name_node)))
    if shape is None:
        return []
    owner = enclosing_owner(invocation)
    attributes = {RECEIVER_FROM_CHAIN: True} if through_chain else {}
    ports: list[Port] = []
    for value in _argument_values(scan, invocation):
        ports.extend(ports_from_value(shape, value, line_of(name_node), owner, attributes))
    return ports


def _receiver_type(scan: _Scan, invocation: Node) -> tuple[str, bool]:
    """The receiver type, and whether it was taken from the start of a call chain instead of a
    declaration.
    """
    receiver = invocation.child_by_field_name("object")
    if receiver is None:
        return "", False
    if receiver.type != "method_invocation":
        return scan.variable_type(receiver), False
    root = receiver
    while root.type == "method_invocation":
        inner = root.child_by_field_name("object")
        if inner is None:
            break
        root = inner
    return (STREAM, True) if scan.variable_type(root) in STREAMS_TYPES else ("", False)


def _argument_values(scan: _Scan, invocation: Node) -> list[ArgumentValue | None]:
    """First argument; a ``ProducerRecord`` gives its topic, ``List.of``/``Arrays.asList`` each
    element.
    """
    first = _first_argument(invocation)
    if first is None:
        return [None]
    if (
        first.type == "object_creation_expression"
        and simple_type(first.child_by_field_name("type")) == PRODUCER_RECORD
    ):
        first = _first_argument(first)
    if (
        first is not None
        and first.type == "method_invocation"
        and text(first.child_by_field_name("name")) in COLLECTION_FACTORIES
    ):
        return [
            expression_value(element, scan.java_file, scan.index) for element in _arguments(first)
        ]
    return [expression_value(first, scan.java_file, scan.index)]


def _arguments(call: Node) -> list[Node]:
    arguments = call.child_by_field_name("arguments")
    return [] if arguments is None else list(arguments.named_children)


def _first_argument(call: Node) -> Node | None:
    return next(iter(_arguments(call)), None)


_HANDLERS = {
    "class_declaration": _listener,
    "method_declaration": _listener,
    "method_invocation": _invocation,
}

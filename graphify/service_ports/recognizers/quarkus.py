"""Quarkus recognizer: gRPC services and clients, SmallRye Reactive Messaging channels.

gRPC keys come from the proto service name, ``SERVICE_NAME`` of the generated ``<Service>Grpc``
class, found through the constant index when that class is in the repository. Otherwise the port is
unresolved (``proto_package_unknown``) and carries the Java names (``java_type``, ``service_name``,
``generated_class``), so that a step which sees the ``.proto`` contract (often in another
repository) can complete the key.

Operations: every public, non-static method of a ``@GrpcService`` class annotated ``@Override`` is
taken as an rpc implementation, the rpc name being the method name with its first letter in upper
case (the grpc-java naming). Client-side calls of single rpcs are not recognized: a client requires
the whole service.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial

from tree_sitter import Node

from graphify.service_ports.annotations import ConstantIndex, annotation_arguments, class_constant
from graphify.service_ports.java_tree import (
    JavaFile,
    annotation_name,
    annotations_of,
    has_modifier,
    text,
    walk,
)
from graphify.service_ports.model import (
    ChannelDirection,
    Direction,
    FileContext,
    Port,
    PortKind,
    channel_key,
    grpc_key,
)
from graphify.service_ports.recognizers.shared import (
    CONFIG_KEY,
    EXPRESSION,
    JAVA_TYPE,
    Owner,
    PortShape,
    Reason,
    Role,
    enclosing_owner,
    line_of,
    owner_of,
    ports_from_value,
    qualify,
    resolved_port,
    should_scan,
    simple_type,
    single,
    unresolved_port,
    written_type,
)

MARKERS = (b"@GrpcService", b"@GrpcClient", b"Grpc.new", b"@Incoming", b"@Outgoing", b"@Channel")
GRPC_SERVICE = "GrpcService"
GRPC_CLIENT = "GrpcClient"
CHANNEL = "Channel"
OVERRIDE = "Override"
SERVICE_NAME_CONSTANT = "SERVICE_NAME"
GENERATED_SUFFIX = "Grpc"
MUTINY_PREFIX = "Mutiny"
CLIENT_CONFIG_KEY = "quarkus.grpc.clients.{}.host"
STUB_FACTORIES = frozenset({"newStub", "newBlockingStub", "newFutureStub", "newMutinyStub"})
CHANNEL_TYPES = frozenset({"Channel", "ManagedChannel"})
SERVICE_NAME = "service_name"
GENERATED_CLASS = "generated_class"
CLIENT_NAME = "client_name"
RPC_NAME = "rpc_name"

_INCOMING = partial(channel_key, ChannelDirection.IN)
_OUTGOING = partial(channel_key, ChannelDirection.OUT)
_INCOMING_CONFIG = "mp.messaging.incoming.{}.topic"
_OUTGOING_CONFIG = "mp.messaging.outgoing.{}.topic"
_INJECTED_OUTGOING = PortShape(
    PortKind.CHANNEL, Direction.PROVIDES, Role.INJECTS, _OUTGOING, _OUTGOING_CONFIG
)
_INJECTED_INCOMING = PortShape(
    PortKind.CHANNEL, Direction.REQUIRES, Role.INJECTS, _INCOMING, _INCOMING_CONFIG
)

METHOD_CHANNELS = {
    "Incoming": PortShape(
        PortKind.CHANNEL, Direction.REQUIRES, Role.HANDLES, _INCOMING, _INCOMING_CONFIG
    ),
    "Outgoing": PortShape(
        PortKind.CHANNEL, Direction.PROVIDES, Role.INVOKES, _OUTGOING, _OUTGOING_CONFIG
    ),
}
# ``@Channel`` by the simple name of the injected type: emitters send, streams receive.
INJECTED_CHANNELS = {
    "Emitter": _INJECTED_OUTGOING,
    "MutinyEmitter": _INJECTED_OUTGOING,
    "Multi": _INJECTED_INCOMING,
    "Publisher": _INJECTED_INCOMING,
    "PublisherBuilder": _INJECTED_INCOMING,
}
_SERVER = PortShape(PortKind.GRPC_SERVICE, Direction.PROVIDES, Role.HANDLES, grpc_key)
_OPERATION = PortShape(PortKind.GRPC_OPERATION, Direction.PROVIDES, Role.HANDLES, grpc_key)
_CLIENT = PortShape(PortKind.GRPC_SERVICE, Direction.REQUIRES, Role.INJECTS, grpc_key)
_STUB = PortShape(PortKind.GRPC_SERVICE, Direction.REQUIRES, Role.INVOKES, grpc_key)


@dataclass(frozen=True)
class ServiceType:
    """A gRPC service seen from Java: the service name and the generated class that holds
    ``SERVICE_NAME``.
    """

    service_name: str
    java_type: str
    generated_class: str

    def attributes(self) -> dict[str, object]:
        return {
            JAVA_TYPE: self.java_type,
            SERVICE_NAME: self.service_name,
            GENERATED_CLASS: self.generated_class,
        }


@dataclass(frozen=True)
class _Scan:
    java_file: JavaFile
    index: ConstantIndex | None

    def proto_service(self, service: ServiceType) -> str | None:
        if self.index is None:
            return None
        return single(
            class_constant(
                service.generated_class, SERVICE_NAME_CONSTANT, self.java_file, self.index
            )
        )


def recognize(context: FileContext, index: ConstantIndex | None = None) -> list[Port]:
    """Ports of one Java file; ``index`` resolves constants and generated classes of the rest of the
    repository.
    """
    if not should_scan(context, MARKERS):
        return []
    scan = _Scan(JavaFile.parse(context.relative, context.source), index)
    ports: list[Port] = []
    for node in walk(scan.java_file.root):
        handler = _HANDLERS.get(node.type)
        if handler is not None:
            ports.extend(handler(scan, node))
    return ports


def _is_generated_class(written: str) -> bool:
    return written.rsplit(".", 1)[-1].endswith(GENERATED_SUFFIX)


def _from_generated_class(
    generated_written: str, java_type: str, java_file: JavaFile
) -> ServiceType:
    """``ShippingGrpc`` or ``MutinyShippingGrpc`` (the Mutiny class has no ``SERVICE_NAME`` of its
    own).
    """
    qualified = qualify(generated_written, java_file)
    container, _, simple = qualified.rpartition(".")
    if (
        simple.startswith(MUTINY_PREFIX)
        and simple[len(MUTINY_PREFIX) : len(MUTINY_PREFIX) + 1].isupper()
    ):
        simple = simple[len(MUTINY_PREFIX) :]
    plain = f"{container}.{simple}" if container else simple
    return ServiceType(simple[: -len(GENERATED_SUFFIX)], java_type, plain)


def service_type(written: str, java_file: JavaFile) -> ServiceType | None:
    """``XxxGrpc.Nested`` (base classes, stubs) or the plain service interface Quarkus generates
    (``Xxx``).
    """
    outer, _, simple = written.rpartition(".")
    if outer and _is_generated_class(outer):
        return _from_generated_class(outer, qualify(written, java_file), java_file)
    if not simple or simple in CHANNEL_TYPES:
        return None
    qualified = qualify(written, java_file)
    return ServiceType(simple, qualified, qualified + GENERATED_SUFFIX)


def _service_port(
    scan: _Scan,
    shape: PortShape,
    service: ServiceType,
    line: int,
    owner: Owner,
    attributes: dict[str, object],
) -> Port:
    proto = scan.proto_service(service)
    all_attributes = {**service.attributes(), **attributes}
    if proto is None:
        return unresolved_port(shape, Reason.PROTO_PACKAGE_UNKNOWN, line, owner, all_attributes)
    return resolved_port(shape, grpc_key(proto), line, owner, all_attributes)


def _supertypes(declaration: Node) -> list[str]:
    found = []
    superclass = declaration.child_by_field_name("superclass")
    if superclass is not None:
        found.extend(written_type(child) for child in superclass.named_children)
    interfaces = declaration.child_by_field_name("interfaces")
    for type_list in [] if interfaces is None else interfaces.named_children:
        found.extend(written_type(child) for child in type_list.named_children)
    return found


def _server_type(declaration: Node, java_file: JavaFile) -> tuple[ServiceType | None, list[str]]:
    """The generated base class or interface; with no generated class, the only supertype."""
    supertypes = _supertypes(declaration)
    generated = [
        written for written in supertypes if _is_generated_class(written.rpartition(".")[0])
    ]
    chosen = generated or supertypes
    if len(chosen) != 1:
        return None, supertypes
    return service_type(chosen[0], java_file), supertypes


def _class(scan: _Scan, declaration: Node) -> list[Port]:
    annotation = _annotation_named(declaration, GRPC_SERVICE)
    if annotation is None:
        return []
    owner = owner_of(declaration)
    service, supertypes = _server_type(declaration, scan.java_file)
    if service is None:
        return [
            unresolved_port(
                _SERVER,
                Reason.SERVICE_TYPE_UNKNOWN,
                line_of(annotation),
                owner,
                {"candidates": supertypes},
            )
        ]
    ports = [_service_port(scan, _SERVER, service, line_of(annotation), owner, {})]
    proto = scan.proto_service(service)
    ports.extend(_operation_port(service, proto, method) for method in _rpc_methods(declaration))
    return ports


def _rpc_methods(declaration: Node) -> list[Node]:
    body = declaration.child_by_field_name("body")
    methods = (
        []
        if body is None
        else [child for child in body.named_children if child.type == "method_declaration"]
    )
    return [
        method
        for method in methods
        if has_modifier(method, "public")
        and not has_modifier(method, "static")
        and _annotation_named(method, OVERRIDE) is not None
    ]


def _operation_port(service: ServiceType, proto: str | None, method: Node) -> Port:
    name_node = method.child_by_field_name("name")
    method_name = text(name_node)
    rpc = method_name[:1].upper() + method_name[1:]
    attributes = {**service.attributes(), RPC_NAME: rpc}
    owner = owner_of(method)
    if proto is None:
        return unresolved_port(
            _OPERATION, Reason.PROTO_PACKAGE_UNKNOWN, line_of(name_node), owner, attributes
        )
    return resolved_port(_OPERATION, grpc_key(proto, rpc), line_of(name_node), owner, attributes)


def _method(scan: _Scan, declaration: Node) -> list[Port]:
    ports: list[Port] = []
    for annotation in annotations_of(declaration):
        shape = METHOD_CHANNELS.get(annotation_name(annotation))
        if shape is not None:
            value = annotation_arguments(annotation, scan.java_file, scan.index).get("value")
            ports.extend(ports_from_value(shape, value, line_of(annotation), owner_of(declaration)))
    return ports


def _field(scan: _Scan, declaration: Node) -> list[Port]:
    declarator = declaration.child_by_field_name("declarator")
    variable = "" if declarator is None else text(declarator.child_by_field_name("name"))
    return _injection(scan, declaration, variable)


def _parameter(scan: _Scan, parameter: Node) -> list[Port]:
    return _injection(scan, parameter, text(parameter.child_by_field_name("name")))


def _injection(scan: _Scan, declaration: Node, variable: str) -> list[Port]:
    """Injected fields and parameters belong to their class: the edge is class → port."""
    ports: list[Port] = []
    type_node = declaration.child_by_field_name("type")
    for annotation in annotations_of(declaration):
        name = annotation_name(annotation)
        if name == GRPC_CLIENT:
            ports.append(_grpc_client(scan, annotation, type_node, variable))
        elif name == CHANNEL:
            ports.extend(_injected_channel(scan, annotation, type_node))
    return ports


def _grpc_client(scan: _Scan, annotation: Node, type_node: Node | None, variable: str) -> Port:
    owner = enclosing_owner(annotation, types_only=True)
    value = annotation_arguments(annotation, scan.java_file, scan.index).get("value")
    client_name = variable if value is None else single(value)
    attributes: dict[str, object] = {CLIENT_NAME: client_name or ""}
    if client_name:
        attributes[CONFIG_KEY] = CLIENT_CONFIG_KEY.format(client_name)
    else:
        attributes[EXPRESSION] = text(annotation)
    written = written_type(type_node)
    service = service_type(written, scan.java_file)
    if service is None:
        attributes[JAVA_TYPE] = qualify(written, scan.java_file)
        return unresolved_port(
            _CLIENT, Reason.SERVICE_TYPE_UNKNOWN, line_of(annotation), owner, attributes
        )
    return _service_port(scan, _CLIENT, service, line_of(annotation), owner, attributes)


def _injected_channel(scan: _Scan, annotation: Node, type_node: Node | None) -> list[Port]:
    shape = INJECTED_CHANNELS.get(simple_type(type_node))
    if shape is None:
        return []
    value = annotation_arguments(annotation, scan.java_file, scan.index).get("value")
    return ports_from_value(
        shape, value, line_of(annotation), enclosing_owner(annotation, types_only=True)
    )


def _invocation(scan: _Scan, invocation: Node) -> list[Port]:
    name_node = invocation.child_by_field_name("name")
    receiver = text(invocation.child_by_field_name("object"))
    if text(name_node) not in STUB_FACTORIES or not _is_generated_class(receiver):
        return []
    service = _from_generated_class(receiver, qualify(receiver, scan.java_file), scan.java_file)
    return [
        _service_port(
            scan,
            _STUB,
            service,
            line_of(name_node),
            enclosing_owner(invocation),
            {"stub_factory": text(name_node)},
        )
    ]


def _annotation_named(declaration: Node, name: str) -> Node | None:
    return next(
        (
            annotation
            for annotation in annotations_of(declaration)
            if annotation_name(annotation) == name
        ),
        None,
    )


_HANDLERS = {
    "class_declaration": _class,
    "method_declaration": _method,
    "field_declaration": _field,
    "formal_parameter": _parameter,
    "method_invocation": _invocation,
}

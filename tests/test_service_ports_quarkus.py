from __future__ import annotations

from pathlib import Path

import pytest

from graphify.service_ports.annotations import ConstantIndex
from graphify.service_ports.model import Direction, FileContext, LocalResolution, Port, PortKind
from graphify.service_ports.recognizers import RECOGNIZERS, quarkus, spring
from graphify.service_ports.recognizers.shared import Role

FIXTURE = Path(__file__).parent / "fixtures" / "service_ports" / "quarkus_orders"
MAIN = "src/main/java/com/example/orders/"
ORDER_SERVICE = MAIN + "OrderGrpcService.java"
SHIPPING_SERVICE = MAIN + "ShippingGrpcService.java"
BILLING_SERVICE = MAIN + "BillingGrpcService.java"
GATEWAY = MAIN + "PaymentGateway.java"
EVENTS = MAIN + "OrderEvents.java"


def _index() -> ConstantIndex:
    files = [path.relative_to(FIXTURE).as_posix() for path in FIXTURE.rglob("*.java")]
    return ConstantIndex(files, lambda relative: (FIXTURE / relative).read_bytes())


def _ports(relative: str, with_index: bool = True) -> list[Port]:
    context = FileContext(relative, (FIXTURE / relative).read_bytes())
    return quarkus.recognize(context, _index() if with_index else None)


def _line(relative: str, snippet: str) -> int:
    lines = (FIXTURE / relative).read_text().splitlines()
    return next(number for number, line in enumerate(lines, start=1) if snippet in line)


def _by_key(ports: list[Port], key: str) -> Port:
    return next(port for port in ports if port.key == key)


def _by_attribute(ports: list[Port], name: str, value: object) -> Port:
    return next(port for port in ports if port.attributes.get(name) == value)


# gRPC servers


def test_service_extending_impl_base_provides_the_proto_service():
    port = _by_key(_ports(ORDER_SERVICE), "grpc:orders.v1.OrderService")
    assert port.kind is PortKind.GRPC_SERVICE
    assert port.direction is Direction.PROVIDES
    assert port.resolution is LocalResolution.RESOLVED


def test_service_port_is_owned_by_the_class_from_its_first_annotation():
    port = _by_key(_ports(ORDER_SERVICE), "grpc:orders.v1.OrderService")
    assert port.owner_name == "OrderGrpcService"
    assert port.owner_line == _line(ORDER_SERVICE, "@GrpcService")
    assert port.line == _line(ORDER_SERVICE, "@GrpcService")
    assert port.attributes["role"] == Role.HANDLES


def test_overriding_public_methods_provide_operations():
    keys = {port.key for port in _ports(ORDER_SERVICE) if port.kind is PortKind.GRPC_OPERATION}
    assert keys == {
        "grpc:orders.v1.OrderService/CreateOrder",
        "grpc:orders.v1.OrderService/CancelOrder",
    }


def test_operation_is_owned_by_the_method():
    port = _by_key(_ports(ORDER_SERVICE), "grpc:orders.v1.OrderService/CreateOrder")
    assert port.owner_name == "createOrder"
    assert port.owner_line == _line(ORDER_SERVICE, "public void createOrder") - 1
    assert port.attributes["role"] == Role.HANDLES
    assert port.direction is Direction.PROVIDES


def test_mutiny_impl_base_maps_to_the_plain_generated_class():
    ports = _ports(SHIPPING_SERVICE)
    assert _by_key(ports, "grpc:shipping.v1.Shipping").direction is Direction.PROVIDES
    assert _by_key(ports, "grpc:shipping.v1.Shipping/Ship").owner_name == "ship"


def test_generated_interface_without_generated_class_is_unresolved_with_java_names():
    port = next(port for port in _ports(BILLING_SERVICE) if port.kind is PortKind.GRPC_SERVICE)
    assert port.key is None
    assert port.resolution is LocalResolution.UNRESOLVED
    assert port.unresolved_reason == "proto_package_unknown"
    assert port.attributes["java_type"] == "com.example.billing.grpc.Billing"
    assert port.attributes["service_name"] == "Billing"
    assert port.attributes["generated_class"] == "com.example.billing.grpc.BillingGrpc"


def test_unresolved_operation_keeps_the_rpc_name():
    port = next(port for port in _ports(BILLING_SERVICE) if port.kind is PortKind.GRPC_OPERATION)
    assert port.resolution is LocalResolution.UNRESOLVED
    assert port.attributes["rpc_name"] == "IssueInvoice"
    assert port.owner_name == "issueInvoice"


def test_without_constant_index_the_proto_package_is_unknown():
    port = next(
        port
        for port in _ports(ORDER_SERVICE, with_index=False)
        if port.kind is PortKind.GRPC_SERVICE
    )
    assert port.unresolved_reason == "proto_package_unknown"
    assert (
        port.attributes["java_type"]
        == "com.example.orders.grpc.OrderServiceGrpc.OrderServiceImplBase"
    )


# gRPC clients


def test_named_grpc_client_requires_the_service_with_its_configuration_key():
    port = _by_attribute(_ports(GATEWAY), "client_name", "payments")
    assert port.kind is PortKind.GRPC_SERVICE
    assert port.direction is Direction.REQUIRES
    assert port.attributes["config_key"] == "quarkus.grpc.clients.payments.host"
    assert (
        port.attributes["java_type"] == "com.example.payments.grpc.PaymentGrpc.PaymentBlockingStub"
    )
    assert port.attributes["service_name"] == "Payment"


def test_grpc_client_is_injected_into_the_class():
    port = _by_attribute(_ports(GATEWAY), "client_name", "payments")
    assert port.owner_name == "PaymentGateway"
    assert port.owner_line == _line(GATEWAY, "@ApplicationScoped")
    assert port.line == _line(GATEWAY, '@GrpcClient("payments")')
    assert port.attributes["role"] == Role.INJECTS


def test_grpc_client_without_name_takes_the_field_name():
    port = _by_attribute(_ports(GATEWAY), "client_name", "inventory")
    assert port.attributes["config_key"] == "quarkus.grpc.clients.inventory.host"
    assert port.attributes["java_type"] == "com.example.inventory.grpc.Inventory"


def test_stub_factory_requires_the_service_from_the_invoking_method():
    port = _by_key(_ports(GATEWAY), "grpc:shipping.v1.Shipping")
    assert port.direction is Direction.REQUIRES
    assert port.owner_name == "ship"
    assert port.attributes["role"] == Role.INVOKES
    assert port.line == _line(GATEWAY, "newBlockingStub")


# SmallRye Reactive Messaging


def test_incoming_requires_an_inbound_channel():
    port = _by_key(_ports(EVENTS), "channel:in:order-requests")
    assert port.kind is PortKind.CHANNEL
    assert port.direction is Direction.REQUIRES
    assert port.attributes["config_key"] == "mp.messaging.incoming.order-requests.topic"
    assert port.attributes["role"] == Role.HANDLES


def test_incoming_and_outgoing_on_the_same_method_share_its_owner_line():
    ports = _ports(EVENTS)
    incoming = _by_key(ports, "channel:in:order-requests")
    outgoing = _by_key(ports, "channel:out:order-events")
    assert incoming.owner_line == _line(EVENTS, '@Incoming("order-requests")')
    assert outgoing.owner_line == incoming.owner_line
    assert outgoing.line == _line(EVENTS, '@Outgoing("order-events")')


def test_outgoing_provides_an_outbound_channel_invoked_by_the_method():
    port = _by_key(_ports(EVENTS), "channel:out:order-events")
    assert port.direction is Direction.PROVIDES
    assert port.owner_name == "process"
    assert port.attributes["config_key"] == "mp.messaging.outgoing.order-events.topic"
    assert port.attributes["role"] == Role.INVOKES


@pytest.mark.parametrize("name", ["audit", "notifications"])
def test_emitter_channel_provides_an_outbound_channel_injected_into_the_class(name):
    port = _by_key(_ports(EVENTS), f"channel:out:{name}")
    assert port.direction is Direction.PROVIDES
    assert port.owner_name == "OrderEvents"
    assert port.attributes["role"] == Role.INJECTS
    assert port.attributes["config_key"] == f"mp.messaging.outgoing.{name}.topic"


def test_stream_channel_requires_an_inbound_channel():
    port = _by_key(_ports(EVENTS), "channel:in:prices")
    assert port.direction is Direction.REQUIRES
    assert port.attributes["role"] == Role.INJECTS


def test_channel_name_from_a_constant_concatenation():
    assert _by_key(_ports(EVENTS), "channel:in:order-returns").owner_name == "onReturn"


def test_unknown_constant_gives_an_unresolved_channel_with_the_expression():
    port = _by_attribute(_ports(EVENTS), "expression", "ChannelNames.MISSING")
    assert port.resolution is LocalResolution.UNRESOLVED
    assert port.unresolved_reason == "unknown_class"
    assert port.owner_name == "onMissing"


# Scope


def test_test_sources_have_no_ports():
    assert _ports("src/test/java/com/example/orders/OrderEventsTest.java") == []


def test_non_java_files_have_no_ports():
    assert (
        quarkus.recognize(FileContext("src/main/resources/application.properties", b"@Incoming"))
        == []
    )


def test_recognizers_are_exported():
    assert RECOGNIZERS == (quarkus.recognize, spring.recognize)


def test_each_channel_declaration_gives_exactly_one_port():
    assert len(_ports(EVENTS)) == 7

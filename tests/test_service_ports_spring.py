from __future__ import annotations

from pathlib import Path

import pytest

from graphify.service_ports.annotations import ConstantIndex
from graphify.service_ports.model import Direction, FileContext, LocalResolution, Port, PortKind
from graphify.service_ports.recognizers import spring
from graphify.service_ports.recognizers.shared import Role

FIXTURE = Path(__file__).parent / "fixtures" / "service_ports" / "spring_billing"
MAIN = "src/main/java/com/example/billing/"
LISTENER = MAIN + "BillingListener.java"
PUBLISHER = MAIN + "BillingPublisher.java"
TOPOLOGY = MAIN + "BillingTopology.java"


def _index() -> ConstantIndex:
    files = [path.relative_to(FIXTURE).as_posix() for path in FIXTURE.rglob("*.java")]
    return ConstantIndex(files, lambda relative: (FIXTURE / relative).read_bytes())


def _ports(relative: str) -> list[Port]:
    return spring.recognize(FileContext(relative, (FIXTURE / relative).read_bytes()), _index())


def _line(relative: str, snippet: str) -> int:
    lines = (FIXTURE / relative).read_text().splitlines()
    return next(number for number, line in enumerate(lines, start=1) if snippet in line)


def _by_key(ports: list[Port], key: str) -> Port:
    return next(port for port in ports if port.key == key)


def _by_owner(ports: list[Port], owner: str) -> Port:
    return next(port for port in ports if port.owner_name == owner)


# @KafkaListener


def test_listener_requires_the_topic_and_handles_it():
    port = _by_key(_ports(LISTENER), "topic:invoices")
    assert port.kind is PortKind.TOPIC
    assert port.direction is Direction.REQUIRES
    assert port.owner_name == "onInvoice"
    assert port.owner_line == _line(LISTENER, 'topics = "invoices"')
    assert port.attributes["role"] == Role.HANDLES
    assert port.attributes["group_id"] == "billing"


def test_listener_with_several_topics_gives_one_port_each_constants_resolved():
    keys = {port.key for port in _ports(LISTENER) if port.owner_name == "onPayment"}
    assert keys == {"topic:payments", "topic:billing-refunds"}


def test_placeholder_is_unresolved_with_its_configuration_key():
    port = _by_owner(_ports(LISTENER), "onAudit")
    assert port.key is None
    assert port.unresolved_reason == "placeholder"
    assert port.attributes["placeholder"] == "${billing.audit-topic:audit}"
    assert port.attributes["config_key"] == "billing.audit-topic"
    assert port.attributes["default"] == "audit"


def test_topic_pattern_is_unresolved_with_the_pattern():
    port = _by_owner(_ports(LISTENER), "onAnyBilling")
    assert port.unresolved_reason == "topic_pattern"
    assert port.attributes["pattern"] == "billing-.*"


def test_expression_language_is_unresolved():
    port = _by_owner(_ports(LISTENER), "onConfigured")
    assert port.unresolved_reason == "expression_language"
    assert port.attributes["expression"] == "#{'${billing.topics}'.split(',')}"


def test_unknown_constant_is_unresolved_with_the_reason_of_the_annotation_reader():
    port = _by_owner(_ports(LISTENER), "onUnknown")
    assert port.unresolved_reason == "unknown_constant"
    assert port.attributes["expression"] == "BillingTopics.UNKNOWN"


def test_class_level_listener_is_owned_by_the_class():
    port = _by_key(_ports(LISTENER), "topic:disputes")
    assert port.owner_name == "DisputeListener"
    assert port.owner_line == _line(LISTENER, 'topics = "disputes"')


# KafkaTemplate and StreamBridge


def test_template_send_provides_the_topic_from_the_invoking_method():
    port = _by_key(_ports(PUBLISHER), "topic:invoice-issued")
    assert port.direction is Direction.PROVIDES
    assert port.owner_name == "publishInvoice"
    assert port.owner_line == _line(PUBLISHER, "public void publishInvoice")
    assert port.line == _line(PUBLISHER, '"invoice-issued"')
    assert port.attributes["role"] == Role.INVOKES


def test_template_through_this_and_a_constant():
    assert _by_key(_ports(PUBLISHER), "topic:billing-refunds").owner_name == "publishRefund"


def test_template_recognized_by_parameter_type_and_producer_record():
    assert _by_key(_ports(PUBLISHER), "topic:receipts").owner_name == "publishReceipt"


def test_topic_from_a_parameter_is_unresolved():
    port = _by_owner(_ports(PUBLISHER), "publishTo")
    assert port.resolution is LocalResolution.UNRESOLVED
    assert port.attributes["expression"] == "topic"


def test_stream_bridge_provides_the_binding_channel():
    port = _by_key(_ports(PUBLISHER), "channel:out:invoice-out-0")
    assert port.kind is PortKind.CHANNEL
    assert port.direction is Direction.PROVIDES
    assert port.attributes["binding"] == "invoice-out-0"
    assert port.attributes["config_key"] == "spring.cloud.stream.bindings.invoice-out-0.destination"


def test_send_on_other_types_is_ignored():
    assert all(port.owner_name != "notifyCustomer" for port in _ports(PUBLISHER))


# Kafka Streams


@pytest.mark.parametrize(
    "topic", ["payments-raw", "customers", "exchange-rates", "refunds-eu", "refunds-us"]
)
def test_streams_builder_sources_require_topics(topic):
    port = _by_key(_ports(TOPOLOGY), f"topic:{topic}")
    assert port.direction is Direction.REQUIRES
    assert port.owner_name == "build"


@pytest.mark.parametrize("topic", ["payments-clean", "refunds-all"])
def test_stream_sinks_provide_topics(topic):
    port = _by_key(_ports(TOPOLOGY), f"topic:{topic}")
    assert port.direction is Direction.PROVIDES
    assert port.attributes["role"] == Role.INVOKES


def test_chained_sink_line_is_the_line_of_the_call():
    assert _by_key(_ports(TOPOLOGY), "topic:payments-clean").line == _line(
        TOPOLOGY, '.to("payments-clean")'
    )


# Scope


def test_test_sources_have_no_ports():
    assert _ports("src/test/java/com/example/billing/BillingListenerTest.java") == []


def test_each_recognized_call_gives_exactly_one_port():
    assert len(_ports(PUBLISHER)) == 5

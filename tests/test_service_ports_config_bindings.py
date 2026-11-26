from __future__ import annotations

from pathlib import Path

from graphify.service_ports.config.bindings import EnvironmentPort, bind_to_environments
from graphify.service_ports.config.environments import RepositoryConfig, load_repository_config
from graphify.service_ports.config.resolve import ports_for_key_or_default, resolve_key_or_default
from graphify.service_ports.model import Direction, LocalResolution, Port, PortKind

MAX_BYTES = 1024 * 1024
PROPERTIES = "src/main/resources/application.properties"
VALUES = "helm/orders/values.yaml"
VALUES_PROD = "helm/orders/values-prod.yaml"


def _load(root: Path, max_bytes: int) -> RepositoryConfig:
    """Every file under ``root``: the loader itself picks the configuration files and skips the rest."""
    files = [
        path.relative_to(root).as_posix() for path in sorted(root.rglob("*")) if not path.is_dir()
    ]
    return load_repository_config(root, files, max_bytes)


def _repository(tmp_path: Path, files: dict[str, str]) -> RepositoryConfig:
    for relative, text in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return _load(tmp_path, MAX_BYTES)


def _variable(name: str, value: str) -> str:
    return f"env:\n  - name: {name}\n    value: {value}\n"


def _channel(key: str, direction: Direction, config_key: str) -> Port:
    return Port(
        PortKind.CHANNEL,
        key,
        direction,
        12,
        "OrderEvents",
        8,
        {"role": "injects", "config_key": config_key},
    )


def _outgoing(name: str = "orders-out") -> Port:
    return _channel(
        f"channel:out:{name}", Direction.PROVIDES, f"mp.messaging.outgoing.{name}.topic"
    )


def _topics(
    bound: list[EnvironmentPort],
) -> dict[str | None, tuple[tuple[str, ...], tuple[str, ...]]]:
    return {
        item.port.key: (item.environments, item.environments_unresolved)
        for item in bound
        if item.port.kind is PortKind.TOPIC
    }


def test_channel_topic_gives_one_port_per_distinct_value(tmp_path: Path) -> None:
    config = _repository(
        tmp_path,
        {
            PROPERTIES: "mp.messaging.outgoing.orders-out.topic=${ORDERS_TOPIC}\n"
            "%local.mp.messaging.outgoing.orders-out.topic=orders-local\n",
            VALUES: _variable("ORDERS_TOPIC", "orders-created"),
            VALUES_PROD: _variable("ORDERS_TOPIC", "orders-created-prod"),
        },
    )
    assert _topics(bind_to_environments(config, _outgoing())) == {
        "topic:orders-created": (("base",), ()),
        "topic:orders-created-prod": (("prod",), ()),
        "topic:orders-local": (("local",), ()),
    }


def test_channel_is_replaced_by_its_topics(tmp_path: Path) -> None:
    """A channel name is local to one application: only the topic it is bound to can link two
    services.
    """
    config = _repository(tmp_path, {PROPERTIES: "mp.messaging.outgoing.orders-out.topic=orders\n"})
    keys = [item.port.key for item in bind_to_environments(config, _outgoing())]
    assert keys == ["topic:orders"]


def test_unresolved_channel_stays_unresolved(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "a=b\n"})
    channel = Port(
        PortKind.CHANNEL,
        None,
        Direction.REQUIRES,
        12,
        "OrderEvents",
        8,
        {"role": "handles"},
        LocalResolution.UNRESOLVED,
        "unknown_constant",
    )
    assert bind_to_environments(config, channel) == [EnvironmentPort(channel)]


def test_topic_defaults_to_the_channel_name(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "quarkus.application.name=orders\n"})
    assert _topics(bind_to_environments(config, _outgoing())) == {"topic:orders-out": ((), ())}


def test_topic_taken_from_the_channel_name_is_marked_as_a_default(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "quarkus.application.name=orders\n"})
    [topic] = bind_to_environments(config, _outgoing())
    assert topic.port.attributes["from_framework_default"] is True


def test_configured_topic_is_not_marked_as_a_default(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "mp.messaging.outgoing.orders-out.topic=orders\n"})
    [topic] = bind_to_environments(config, _outgoing())
    assert "from_framework_default" not in topic.port.attributes


def test_topic_configured_in_some_environments_only_is_marked_where_it_is_the_name(
    tmp_path: Path,
) -> None:
    config = _repository(
        tmp_path,
        {
            "src/main/resources/application-prod.properties": "mp.messaging.outgoing.orders-out.topic=orders-prod\n",
            VALUES: _variable("A", "b"),
        },
    )
    marks = {
        item.port.key: item.port.attributes.get("from_framework_default", False)
        for item in bind_to_environments(config, _outgoing())
    }
    assert marks == {"topic:orders-out": True, "topic:orders-prod": False}


def test_topic_keeps_direction_owner_role_and_names_its_channel(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "mp.messaging.outgoing.orders-out.topic=orders\n"})
    topic = bind_to_environments(config, _outgoing())[0].port
    assert (topic.direction, topic.owner_name, topic.owner_line, topic.line) == (
        Direction.PROVIDES,
        "OrderEvents",
        8,
        12,
    )
    assert dict(topic.attributes) == {
        "role": "injects",
        "channel": "channel:out:orders-out",
        "config_key": "mp.messaging.outgoing.orders-out.topic",
        "config_origins": [f"{PROPERTIES}:1"],
    }


def test_incoming_channel_requires_its_topic(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "mp.messaging.incoming.orders-in.topic=orders\n"})
    channel = _channel(
        "channel:in:orders-in", Direction.REQUIRES, "mp.messaging.incoming.orders-in.topic"
    )
    assert bind_to_environments(config, channel)[0].port.direction is Direction.REQUIRES


def test_topic_unresolved_in_some_environments_lists_them(tmp_path: Path) -> None:
    config = _repository(
        tmp_path,
        {
            PROPERTIES: "mp.messaging.outgoing.orders-out.topic=${ORDERS_TOPIC}\n",
            VALUES: _variable("LOG_LEVEL", "INFO"),
            VALUES_PROD: _variable("ORDERS_TOPIC", "orders-prod"),
        },
    )
    assert _topics(bind_to_environments(config, _outgoing())) == {
        "topic:orders-prod": (("prod",), ("base",))
    }


def test_topic_unresolved_everywhere_is_one_unresolved_port(tmp_path: Path) -> None:
    config = _repository(
        tmp_path, {PROPERTIES: "mp.messaging.outgoing.orders-out.topic=${ORDERS_TOPIC}\n"}
    )
    topic = bind_to_environments(config, _outgoing())[0]
    assert (
        topic.port.key,
        topic.port.resolution,
        topic.port.unresolved_reason,
        topic.environments_unresolved,
    ) == (None, LocalResolution.UNRESOLVED, "unresolved_in_configuration", ("base",))
    assert topic.port.attributes["missing_variables"] == ["ORDERS_TOPIC"]


def test_spring_binding_destination_defaults_to_the_binding_name(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "spring.application.name=billing\n"})
    binding = _channel(
        "channel:out:invoices-out",
        Direction.PROVIDES,
        "spring.cloud.stream.bindings.invoices-out.destination",
    )
    assert _topics(bind_to_environments(config, binding)) == {"topic:invoices-out": ((), ())}


def test_placeholder_topic_is_replaced_by_its_values(tmp_path: Path) -> None:
    config = _repository(
        tmp_path,
        {
            PROPERTIES: "billing.topic=invoices\n%prod.billing.topic=invoices-prod\n",
            VALUES_PROD: _variable("LOG_LEVEL", "WARN"),
        },
    )
    listener = Port(
        PortKind.TOPIC,
        None,
        Direction.REQUIRES,
        20,
        "onInvoice",
        19,
        {"role": "handles", "placeholder": "${billing.topic}", "config_key": "billing.topic"},
        LocalResolution.UNRESOLVED,
        "placeholder",
    )
    assert _topics(bind_to_environments(config, listener)) == {
        "topic:invoices": (("base",), ()),
        "topic:invoices-prod": (("prod",), ()),
    }


def test_placeholder_topic_unresolved_everywhere_stays_unresolved(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "spring.application.name=billing\n"})
    listener = Port(
        PortKind.TOPIC,
        None,
        Direction.REQUIRES,
        20,
        "onInvoice",
        19,
        {"role": "handles", "placeholder": "${billing.topic}", "config_key": "billing.topic"},
        LocalResolution.UNRESOLVED,
        "placeholder",
    )
    [bound] = bind_to_environments(config, listener)
    assert (bound.port.key, bound.port.unresolved_reason, bound.environments_unresolved) == (
        None,
        "unresolved_in_configuration",
        ("base",),
    )


def test_expression_language_topic_is_left_alone(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "a=b\n"})
    listener = Port(
        PortKind.TOPIC,
        None,
        Direction.REQUIRES,
        20,
        "onInvoice",
        19,
        {"role": "handles", "expression": "#{topics.name}"},
        LocalResolution.UNRESOLVED,
        "expression_language",
    )
    assert bind_to_environments(config, listener) == [EnvironmentPort(listener)]


def test_ports_independent_of_configuration_hold_everywhere(tmp_path: Path) -> None:
    config = _repository(tmp_path, {PROPERTIES: "a=b\n", VALUES_PROD: _variable("A", "b")})
    server = Port(
        PortKind.GRPC_SERVICE, "grpc:shop.Billing", Direction.PROVIDES, 5, "BillingService", 4
    )
    assert bind_to_environments(config, server) == [EnvironmentPort(server, (), ())]


def test_key_or_default_fills_the_environments_without_the_key(tmp_path: Path) -> None:
    config = _repository(
        tmp_path,
        {
            "src/main/resources/application-prod.properties": "mp.messaging.outgoing.out.topic=orders-prod\n",
            VALUES: _variable("A", "b"),
        },
    )
    resolutions = resolve_key_or_default(config, "mp.messaging.outgoing.out.topic", "out")
    assert {environment: value.value for environment, value in resolutions.items()} == {
        "base": "out",
        "prod": "orders-prod",
    }


def test_ports_for_key_or_default_without_configuration(tmp_path: Path) -> None:
    config = _repository(tmp_path, {"README.md": "nothing\n"})
    assert [
        (port.value, port.environments) for port in ports_for_key_or_default(config, "x.topic", "x")
    ] == [("x", ())]

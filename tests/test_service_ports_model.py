from __future__ import annotations

import pytest

from graphify.service_ports.model import (
    ChannelDirection,
    Direction,
    LocalResolution,
    Port,
    PortKind,
    artifact_key,
    channel_key,
    grpc_key,
    topic_key,
)


def _port(**overrides) -> Port:
    values = {
        "kind": PortKind.TOPIC,
        "key": "topic:orders",
        "direction": Direction.PROVIDES,
        "line": 3,
        "owner_name": "OrderPublisher",
        "owner_line": 1,
    }
    values.update(overrides)
    return Port(**values)


def test_enum_values_are_neutral_english_strings():
    assert [kind.value for kind in PortKind] == [
        "grpc_service",
        "grpc_operation",
        "channel",
        "topic",
        "artifact",
    ]
    assert [direction.value for direction in Direction] == ["provides", "requires"]
    assert [state.value for state in LocalResolution] == ["resolved", "unresolved"]


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (grpc_key("com.example.orders.OrderService"), "grpc:com.example.orders.OrderService"),
        (
            grpc_key("com.example.orders.OrderService", "Create"),
            "grpc:com.example.orders.OrderService/Create",
        ),
        (topic_key("orders"), "topic:orders"),
        (channel_key(ChannelDirection.IN, "orders"), "channel:in:orders"),
        (channel_key(ChannelDirection.OUT, "orders"), "channel:out:orders"),
        (artifact_key("com.example", "billing-api"), "artifact:com.example:billing-api"),
    ],
)
def test_interface_keys_use_neutral_prefixes(key, expected):
    assert key == expected


def test_a_port_is_resolved_by_default():
    assert _port().resolution is LocalResolution.RESOLVED


def test_an_unresolved_port_carries_its_reason():
    port = _port(
        key=None, resolution=LocalResolution.UNRESOLVED, unresolved_reason="unknown_constant"
    )
    assert port.unresolved_reason == "unknown_constant"


def test_an_unresolved_port_without_reason_is_rejected():
    with pytest.raises(ValueError, match="reason"):
        _port(key=None, resolution=LocalResolution.UNRESOLVED)


def test_a_resolved_port_with_a_reason_is_rejected():
    with pytest.raises(ValueError, match="reason"):
        _port(unresolved_reason="unknown_constant")


def test_a_resolved_port_needs_a_key():
    with pytest.raises(ValueError, match="key"):
        _port(key=None)

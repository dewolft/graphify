"""Ports bound to the environments of an application through its configuration.

- A messaging channel (SmallRye ``mp.messaging.<incoming|outgoing>.<c>.topic``, Spring Cloud Stream
  ``spring.cloud.stream.bindings.<b>.destination``) becomes one topic port per distinct value of the
  key. Where the key is not set, the frameworks fall back to the channel name; such a topic is
  marked :data:`FROM_DEFAULT`, since nothing in the corpus states it (the channel may be bound to a
  connector without topics).
- A topic written as a placeholder (``@KafkaListener(topics = "${key}")``) becomes one topic port
  per distinct value of the placeholder.
- Any other port does not depend on the configuration: it holds in every environment
  (``environments`` empty).
"""

from __future__ import annotations

from dataclasses import dataclass

from graphify.service_ports.config.environments import BASE_ENVIRONMENT, RepositoryConfig
from graphify.service_ports.config.resolve import (
    DistinctValue,
    ports_for_key_or_default,
    ports_for_raw_value,
    resolve_key,
)
from graphify.service_ports.model import LocalResolution, Port, PortKind, topic_key
from graphify.service_ports.recognizers.shared import CONFIG_KEY, Reason

UNRESOLVED_IN_CONFIGURATION = "unresolved_in_configuration"
PLACEHOLDER = "placeholder"
CHANNEL = "channel"
CONFIG_ORIGINS = "config_origins"
MISSING_VARIABLES = "missing_variables"
FROM_DEFAULT = "from_framework_default"
_CHANNEL_KEY_PARTS = 3


@dataclass(frozen=True)
class EnvironmentPort:
    """A port and where it holds: ``environments`` empty means every environment."""

    port: Port
    environments: tuple[str, ...] = ()
    environments_unresolved: tuple[str, ...] = ()


def bind_to_environments(config: RepositoryConfig, port: Port) -> list[EnvironmentPort]:
    config_key = str(port.attributes.get(CONFIG_KEY) or "")
    if port.kind is PortKind.CHANNEL and config_key and port.key:
        return _channel_topics(config, port, config_key)
    if (
        port.kind is PortKind.TOPIC
        and port.unresolved_reason == Reason.PLACEHOLDER.value
        and port.attributes.get(PLACEHOLDER)
    ):
        values = ports_for_raw_value(config, str(port.attributes[PLACEHOLDER]))
        return [_topic(port, value, dict(port.attributes)) for value in values] or [
            EnvironmentPort(port)
        ]
    return [EnvironmentPort(port)]


def _channel_topics(
    config: RepositoryConfig, channel: Port, config_key: str
) -> list[EnvironmentPort]:
    """``channel:<in|out>:<name>`` → topics of ``config_key``, else the channel name."""
    parts = (channel.key or "").split(":", _CHANNEL_KEY_PARTS - 1)
    name = parts[-1] if len(parts) == _CHANNEL_KEY_PARTS else ""
    if not name:
        return []
    configured = set(resolve_key(config, config_key))
    all_environments = config.environment_names() or (BASE_ENVIRONMENT,)
    base = {key: value for key, value in channel.attributes.items() if key != CONFIG_KEY}
    bound = []
    for value in ports_for_key_or_default(config, config_key, name):
        attributes = {**base, CHANNEL: channel.key, CONFIG_KEY: config_key}
        holds_in = value.environments or all_environments
        if (
            any(environment not in configured for environment in holds_in)
            and value.value is not None
        ):
            attributes[FROM_DEFAULT] = True
        bound.append(_topic(channel, value, attributes))
    return bound


def _topic(source: Port, value: DistinctValue, attributes: dict[str, object]) -> EnvironmentPort:
    attributes[CONFIG_ORIGINS] = [f"{origin.file}:{origin.line}" for origin in value.origins]
    common = {
        "kind": PortKind.TOPIC,
        "direction": source.direction,
        "line": source.line,
        "owner_name": source.owner_name,
        "owner_line": source.owner_line,
    }
    if value.value is None:
        attributes[MISSING_VARIABLES] = list(value.missing_variables)
        port = Port(
            key=None,
            attributes=attributes,
            resolution=LocalResolution.UNRESOLVED,
            unresolved_reason=UNRESOLVED_IN_CONFIGURATION,
            **common,
        )
    else:
        port = Port(key=topic_key(value.value), attributes=attributes, **common)
    return EnvironmentPort(port, value.environments, value.environments_unresolved)

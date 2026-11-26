"""Ports: the interfaces a service offers or uses, keyed so that both sides of a link share the same
key.

A recognizer turns one source file into a list of :class:`Port`. Interface keys use neutral
prefixes, one per kind of interface, so that a provider and a consumer meet on the same string:

- ``grpc:<package>.<Service>`` and ``grpc:<package>.<Service>/<Rpc>``
- ``channel:in:<name>`` / ``channel:out:<name>`` (a messaging channel, before its topic is known;
  channels are local to one application and never become graph nodes, only the topics they are bound
  to do)
- ``topic:<name>``
- ``artifact:<groupId>:<artifactId>``
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum


class PortKind(str, Enum):
    GRPC_SERVICE = "grpc_service"
    GRPC_OPERATION = "grpc_operation"
    CHANNEL = "channel"
    TOPIC = "topic"
    ARTIFACT = "artifact"


class Direction(str, Enum):
    PROVIDES = "provides"
    REQUIRES = "requires"


class ChannelDirection(str, Enum):
    IN = "in"
    OUT = "out"


class LocalResolution(str, Enum):
    """Whether the recognizer could compute the interface key from the corpus alone."""

    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class Port:
    """``line`` is the evidence (annotation, call); ``owner_name``/``owner_line`` the declaration
    that handles or uses the port, its line counted from its first annotation, as the Java extractor
    records ``source_location``.
    """

    kind: PortKind
    key: str | None
    direction: Direction
    line: int
    owner_name: str
    owner_line: int
    attributes: Mapping[str, object] = field(default_factory=dict)
    resolution: LocalResolution = LocalResolution.RESOLVED
    unresolved_reason: str = ""

    def __post_init__(self) -> None:
        unresolved = self.resolution is LocalResolution.UNRESOLVED
        if unresolved != bool(self.unresolved_reason):
            raise ValueError("an unresolved port needs a reason, a resolved one must not have it")
        if not unresolved and self.key is None:
            raise ValueError("a resolved port needs a key")


@dataclass(frozen=True)
class FileContext:
    """``relative`` is the path inside the corpus root, with ``/`` separators."""

    relative: str
    source: bytes


def grpc_key(service: str, operation: str | None = None) -> str:
    return f"grpc:{service}" if operation is None else f"grpc:{service}/{operation}"


def channel_key(direction: ChannelDirection, name: str) -> str:
    return f"channel:{direction.value}:{name}"


def topic_key(name: str) -> str:
    return f"topic:{name}"


def artifact_key(group: str, artifact: str) -> str:
    return f"artifact:{group}:{artifact}"

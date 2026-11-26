"""Service ports: the interfaces a service offers or uses, as graph nodes.

Two services that talk over gRPC, a Kafka topic or a shared parent pom share no code reference, so
their graphs have no edge between them. This package recognizes those interfaces in Java sources
(Quarkus gRPC services and clients, SmallRye Reactive Messaging channels, Spring Kafka, Spring Cloud
Stream, Kafka Streams) and in ``pom.xml`` (``<parent>`` and imported BOMs), resolves topic names per
environment from ``application*.properties|yml`` and Helm ``values*.yaml``, and returns one
``service_port`` node per interface key plus ``provides_port`` / ``requires_port`` edges from the
classes and methods that own them. :mod:`graphify.cross_repo_ports` links port nodes with the same
key across the repositories of a merged graph.

Deterministic and offline: syntax trees and configuration files only, no code is run, nothing
outside the corpus root is read, secret-looking configuration values are never kept.
"""

from graphify.service_ports.fragment import (
    PORT_NODE_TYPE,
    PROVIDES_RELATION,
    REQUIRES_RELATION,
    extract_service_ports,
    port_node_id,
    service_port_files,
)

__all__ = [
    "PORT_NODE_TYPE",
    "PROVIDES_RELATION",
    "REQUIRES_RELATION",
    "extract_service_ports",
    "port_node_id",
    "service_port_files",
]

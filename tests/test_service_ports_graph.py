"""Service ports of a corpus become port nodes plus edges from the code that owns them.

These tests run the real Java extraction first and feed its nodes to ``extract_service_ports``, so
the owner lookup is checked against the ids and ``source_location`` values the extractor actually
writes, not against hand-written ones.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from graphify.build import build_from_json
from graphify.extract import collect_files, extract
from graphify.service_ports import (
    PORT_NODE_TYPE,
    PROVIDES_RELATION,
    REQUIRES_RELATION,
    extract_service_ports,
    port_node_id,
    service_port_files,
)
from graphify.validate import validate_extraction

pytest.importorskip("tree_sitter_java")

FIXTURES = Path(__file__).parent / "fixtures" / "service_ports"
QUARKUS = FIXTURES / "quarkus_orders"
SPRING = FIXTURES / "spring_billing"


def _code_nodes(root: Path, cache: Path) -> list[dict]:
    # `detect()` lists pom.xml as code, `collect_files()` does not: add the poms the way a scan
    # would.
    poms = [path for path in service_port_files(root) if path.name == "pom.xml"]
    return extract(collect_files(root) + poms, root=root, cache_root=cache, parallel=False)["nodes"]


def _ports(root: Path, cache: Path) -> tuple[list[dict], dict]:
    nodes = _code_nodes(root, cache)
    return nodes, extract_service_ports(root, nodes)


def _write(root: Path, files: dict[str, str]) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _edges_to(fragment: dict, key: str) -> list[dict]:
    return [edge for edge in fragment["edges"] if edge["target"] == port_node_id(key)]


def _label(nodes: list[dict], node_id: str) -> str:
    return next(node["label"] for node in nodes if node["id"] == node_id)


@pytest.fixture(scope="module")
def quarkus(tmp_path_factory) -> tuple[list[dict], dict]:
    return _ports(QUARKUS, tmp_path_factory.mktemp("cache"))


@pytest.fixture(scope="module")
def spring(tmp_path_factory) -> tuple[list[dict], dict]:
    return _ports(SPRING, tmp_path_factory.mktemp("cache"))


def test_grpc_server_class_provides_the_service_named_by_the_generated_class(quarkus):
    nodes, fragment = quarkus
    [edge] = _edges_to(fragment, "grpc:orders.v1.OrderService")
    assert (_label(nodes, edge["source"]), edge["relation"], edge["confidence"]) == (
        "OrderGrpcService",
        PROVIDES_RELATION,
        "EXTRACTED",
    )
    assert (edge["source_file"], edge["source_location"]) == (
        "src/main/java/com/example/orders/OrderGrpcService.java",
        "L11",
    )


def test_rpc_operations_come_from_overriding_public_methods_and_are_inferred(quarkus):
    nodes, fragment = quarkus
    operations = {
        _label(nodes, edge["source"]): edge["confidence"]
        for edge in fragment["edges"]
        if _label(fragment["nodes"], edge["target"]).startswith("grpc:orders.v1.OrderService/")
    }
    assert operations == {".createOrder()": "INFERRED", ".cancelOrder()": "INFERRED"}


def test_a_channel_without_configuration_gives_its_name_as_an_ambiguous_topic(quarkus):
    nodes, fragment = quarkus
    [edge] = _edges_to(fragment, "topic:order-requests")
    assert (_label(nodes, edge["source"]), edge["relation"], edge["confidence"]) == (
        ".process()",
        REQUIRES_RELATION,
        "AMBIGUOUS",
    )
    assert edge["metadata"]["service_port"]["channel"] == "channel:in:order-requests"
    assert "confidence_score" not in edge


def test_channels_never_become_nodes(quarkus):
    _, fragment = quarkus
    assert not [node for node in fragment["nodes"] if node["label"].startswith("channel:")]


def test_unresolved_evidence_is_reported_and_left_out_of_the_graph(quarkus):
    _, fragment = quarkus
    report = fragment["service_port_report"]
    assert report["unresolved_by_reason"]["proto_package_unknown"] >= 1
    assert any(
        entry["owner"] == "onMissing" and entry["reason"] == "unknown_class"
        for entry in report["unresolved"]
    ), report["unresolved"]
    assert all(node["label"] for node in fragment["nodes"])


def test_test_sources_give_no_ports(quarkus):
    _, fragment = quarkus
    assert not [edge for edge in fragment["edges"] if "/src/test/" in "/" + edge["source_file"]]


def test_fragment_is_a_valid_extraction_that_builds(quarkus):
    nodes, fragment = quarkus
    assert (
        validate_extraction({"nodes": nodes + fragment["nodes"], "edges": fragment["edges"]}) == []
    )
    graph = build_from_json({"nodes": nodes + fragment["nodes"], "edges": fragment["edges"]})
    port = port_node_id("grpc:orders.v1.OrderService")
    assert graph.nodes[port]["type"] == PORT_NODE_TYPE
    assert graph.degree(port) == 1


def test_port_nodes_carry_their_key_and_first_evidence(quarkus):
    _, fragment = quarkus
    node = next(
        node
        for node in fragment["nodes"]
        if node["id"] == port_node_id("grpc:orders.v1.OrderService")
    )
    assert node["metadata"] == {
        "service_port": {"key": "grpc:orders.v1.OrderService", "kind": "grpc_service"}
    }
    assert node["file_type"] == "code"
    assert (node["source_file"], node["source_location"]) == (
        "src/main/java/com/example/orders/OrderGrpcService.java",
        "L11",
    )


def test_ids_keep_case_apart():
    assert port_node_id("topic:Orders") != port_node_id("topic:orders")


def test_same_input_same_output(quarkus, tmp_path):
    _, fragment = quarkus
    again = _ports(QUARKUS, tmp_path)[1]
    assert json.dumps(again, sort_keys=True) == json.dumps(fragment, sort_keys=True)


def test_spring_listener_topics_written_in_the_source_are_extracted(spring):
    nodes, fragment = spring
    [listener] = _edges_to(fragment, "topic:invoices")
    assert (_label(nodes, listener["source"]), listener["relation"], listener["confidence"]) == (
        ".onInvoice()",
        REQUIRES_RELATION,
        "EXTRACTED",
    )
    [publisher] = _edges_to(fragment, "topic:invoice-issued")
    assert (publisher["relation"], publisher["confidence"]) == (PROVIDES_RELATION, "EXTRACTED")


def test_kafka_streams_chain_is_inferred(spring):
    nodes, fragment = spring
    chained = [
        edge
        for edge in fragment["edges"]
        if edge["metadata"]["service_port"].get("receiver_from_chain")
    ]
    assert chained
    assert {edge["confidence"] for edge in chained} == {"INFERRED"}


def test_without_owner_nodes_nothing_is_linked_and_everything_is_counted():
    fragment = extract_service_ports(QUARKUS, [])
    assert (fragment["nodes"], fragment["edges"]) == ([], [])
    assert fragment["service_port_report"]["unanchored"]


def test_an_owner_that_is_not_unique_gives_no_edge(quarkus):
    nodes, _ = quarkus
    owner = next(node for node in nodes if node.get("label") == "OrderGrpcService")
    fragment = extract_service_ports(QUARKUS, [*nodes, {**owner, "id": "duplicate"}])
    assert _edges_to(fragment, "grpc:orders.v1.OrderService") == []


ORDERS_EVENTS = """package com.example.orders;

import org.eclipse.microprofile.reactive.messaging.Outgoing;

public class OrderEvents {

    @Outgoing("order-events")
    public String publish() {
        return "";
    }
}
"""


def test_channel_topic_resolved_per_environment_is_inferred_with_its_origins(tmp_path):
    root = _write(
        tmp_path / "orders",
        {
            "src/main/java/com/example/orders/OrderEvents.java": ORDERS_EVENTS,
            "src/main/resources/application.properties": "mp.messaging.outgoing.order-events.topic=${ORDERS_TOPIC}\n"
            "quarkus.datasource.password=do-not-leak-42\n",
            "helm/orders/values.yaml": "env:\n  - name: ORDERS_TOPIC\n    value: orders.created\n",
            "helm/orders/values-prod.yaml": "env:\n  - name: ORDERS_TOPIC\n    value: orders.created.prod\n",
        },
    )
    _, fragment = _ports(root, tmp_path / "cache")
    by_key = {_label(fragment["nodes"], edge["target"]): edge for edge in fragment["edges"]}
    assert set(by_key) == {"topic:orders.created", "topic:orders.created.prod"}
    base, prod = by_key["topic:orders.created"], by_key["topic:orders.created.prod"]
    assert (base["confidence"], base["metadata"]["service_port"]["environments"]) == (
        "INFERRED",
        ["base"],
    )
    assert prod["metadata"]["service_port"]["environments"] == ["prod"]
    assert prod["metadata"]["service_port"]["config_origins"] == [
        "src/main/resources/application.properties:1",
        "helm/orders/values-prod.yaml:2",
    ]
    assert "do-not-leak-42" not in json.dumps(fragment)


def test_configuration_of_one_module_does_not_resolve_another(tmp_path):
    root = _write(
        tmp_path / "mono",
        {
            "orders/src/main/java/com/example/orders/OrderEvents.java": ORDERS_EVENTS,
            "billing/src/main/resources/application.properties": "mp.messaging.outgoing.order-events.topic=wrong\n",
        },
    )
    _, fragment = _ports(root, tmp_path / "cache")
    assert [node["label"] for node in fragment["nodes"]] == ["topic:order-events"]


PARENT_POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <groupId>com.example</groupId><artifactId>platform-parent</artifactId><version>2.1.0</version>
</project>
"""
CHILD_POM = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <parent><groupId>com.example</groupId><artifactId>platform-parent</artifactId><version>2.1.0</version></parent>
  <artifactId>orders-service</artifactId>
</project>
"""


def test_a_module_and_its_parent_pom_meet_on_the_artifact_port(tmp_path):
    root = _write(tmp_path / "platform", {"pom.xml": PARENT_POM, "orders/pom.xml": CHILD_POM})
    nodes, fragment = _ports(root, tmp_path / "cache")
    edges = _edges_to(fragment, "artifact:com.example:platform-parent")
    assert sorted(
        (_label(nodes, edge["source"]), edge["relation"], edge["confidence"]) for edge in edges
    ) == [
        ("com.example:orders-service", REQUIRES_RELATION, "EXTRACTED"),
        ("com.example:platform-parent", PROVIDES_RELATION, "EXTRACTED"),
    ]
    parent = next(edge for edge in edges if edge["relation"] == REQUIRES_RELATION)
    assert parent["metadata"]["service_port"]["relation"] == "parent"


def test_a_pom_with_a_doctype_is_skipped_and_reported(tmp_path):
    root = _write(
        tmp_path / "hostile",
        {
            "pom.xml": '<!DOCTYPE project [<!ENTITY x "y">]><project><artifactId>&x;</artifactId></project>'
        },
    )
    fragment = extract_service_ports(root, [])
    assert fragment["service_port_report"]["skipped_files"] == ["pom.xml"]


def test_file_walk_honours_graphifyignore(tmp_path):
    root = _write(
        tmp_path / "repo",
        {
            "src/main/java/A.java": "class A {}\n",
            "generated/src/main/java/B.java": "class B {}\n",
            "src/main/resources/application.properties": "a=b\n",
            ".graphifyignore": "generated/\n",
        },
    )
    found = [path.relative_to(root.resolve()).as_posix() for path in service_port_files(root)]
    assert found == ["src/main/java/A.java", "src/main/resources/application.properties"]


def test_explicit_paths_outside_the_root_are_ignored(tmp_path):
    root = _write(tmp_path / "repo", {"pom.xml": PARENT_POM})
    outside = _write(tmp_path / "other", {"pom.xml": CHILD_POM})
    fragment = extract_service_ports(root, [], paths=[outside / "pom.xml"])
    assert fragment["service_port_report"]["unanchored"] == []

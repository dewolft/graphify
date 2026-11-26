"""`merge-graphs` and `global add` link service ports that two repos key alike.

Node ids are repo-prefixed, so the topic one service publishes and another consumes arrives as two
unconnected port nodes. The merge adds a `same_port_as` edge between port nodes that carry the same
key and come from different repos.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import networkx as nx
import pytest

from graphify.cross_repo_ports import (
    CROSS_REPO_PORT_MARKER,
    SHARED_PORT_RELATION,
    link_shared_service_ports,
)

PYTHON = sys.executable


def _port(node_id: str, key: str, repo: str | None, source_file: str = "src/A.java") -> dict:
    node = {
        "id": node_id,
        "label": key,
        "file_type": "code",
        "type": "service_port",
        "source_file": source_file,
        "metadata": {"service_port": {"key": key, "kind": key.split(":", 1)[0]}},
    }
    if repo is not None:
        node["repo"] = repo
    return node


def _graph(*nodes: dict) -> nx.Graph:
    graph = nx.Graph()
    for node in nodes:
        graph.add_node(node["id"], **{name: value for name, value in node.items() if name != "id"})
    return graph


def _links(graph: nx.Graph) -> list[tuple[str, str]]:
    return sorted(
        tuple(sorted((u, v)))
        for u, v, data in graph.edges(data=True)
        if data.get("relation") == SHARED_PORT_RELATION
    )


def test_same_key_in_two_repos_is_linked_as_inferred():
    graph = _graph(_port("a::p", "topic:orders", "a"), _port("b::p", "topic:orders", "b"))
    assert link_shared_service_ports(graph) == 1
    data = graph.edges["a::p", "b::p"]
    assert (data["confidence"], data["context"], data[CROSS_REPO_PORT_MARKER]) == (
        "INFERRED",
        "cross_repo",
        True,
    )


def test_keys_are_compared_exactly():
    graph = _graph(_port("a::p", "topic:Orders", "a"), _port("b::p", "topic:orders", "b"))
    assert link_shared_service_ports(graph) == 0


def test_two_port_nodes_inside_one_repo_are_not_linked():
    graph = _graph(_port("a::p", "topic:orders", "a"), _port("a::q", "topic:orders", "a"))
    assert link_shared_service_ports(graph) == 0


def test_every_pair_across_three_repos_is_linked():
    graph = _graph(*(_port(f"{repo}::p", "grpc:orders.v1.OrderService", repo) for repo in "abc"))
    assert link_shared_service_ports(graph) == 3


@pytest.mark.parametrize(
    "broken",
    [
        {"type": "code"},
        {"source_file": ""},
        {"repo": None},
        {"metadata": {}},
        {"metadata": {"service_port": {"key": 7}}},
    ],
)
def test_nodes_that_are_not_sourced_tagged_ports_are_ignored(broken):
    node = {**_port("b::p", "topic:orders", "b"), **broken}
    graph = _graph(_port("a::p", "topic:orders", "a"), node)
    assert link_shared_service_ports(graph) == 0


def test_running_twice_does_not_duplicate_the_edge():
    graph = _graph(_port("a::p", "topic:orders", "a"), _port("b::p", "topic:orders", "b"))
    link_shared_service_ports(graph)
    assert link_shared_service_ports(graph) == 1
    assert _links(graph) == [("a::p", "b::p")]


def test_a_repo_that_stops_using_the_key_loses_the_edge():
    graph = _graph(_port("a::p", "topic:orders", "a"), _port("b::p", "topic:orders", "b"))
    link_shared_service_ports(graph)
    graph.nodes["b::p"]["metadata"] = {"service_port": {"key": "topic:refunds", "kind": "topic"}}
    assert link_shared_service_ports(graph) == 0
    assert _links(graph) == []


def test_an_existing_edge_between_the_two_ports_is_left_alone():
    graph = _graph(_port("a::p", "topic:orders", "a"), _port("b::p", "topic:orders", "b"))
    graph.add_edge("a::p", "b::p", relation="references", confidence="EXTRACTED")
    assert link_shared_service_ports(graph) == 0
    assert graph.edges["a::p", "b::p"]["relation"] == "references"


def _write_graph(path: Path, nodes: list[dict], links: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"directed": False, "multigraph": False, "graph": {}, "nodes": nodes, "links": links}
        ),
        encoding="utf-8",
    )
    return path


def _merge(tmp_path: Path, *graphs: Path) -> dict:
    out = tmp_path / "merged.json"
    result = subprocess.run(
        [PYTHON, "-m", "graphify", "merge-graphs", *map(str, graphs), "--out", str(out)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"merge failed: {result.stderr}"
    return {"data": json.loads(out.read_text(encoding="utf-8")), "stdout": result.stdout}


def test_merge_graphs_cli_links_the_ports(tmp_path: Path):
    a = _write_graph(
        tmp_path / "orders" / "graphify-out" / "graph.json", [_port("p", "topic:orders", None)], []
    )
    b = _write_graph(
        tmp_path / "billing" / "graphify-out" / "graph.json", [_port("p", "topic:orders", None)], []
    )
    merged = _merge(tmp_path, a, b)
    links = [
        edge for edge in merged["data"]["links"] if edge.get("relation") == SHARED_PORT_RELATION
    ]
    assert len(links) == 1, merged["stdout"]
    assert {links[0]["source"], links[0]["target"]} == {"orders::p", "billing::p"}
    assert "linked 1 service port(s) shared across repos" in merged["stdout"]


ORDERS = {
    "src/main/java/com/example/orders/OrderEvents.java": """package com.example.orders;

import org.eclipse.microprofile.reactive.messaging.Outgoing;

public class OrderEvents {

    @Outgoing("order-events")
    public String publish() {
        return "";
    }
}
""",
    "src/main/resources/application.properties": "mp.messaging.outgoing.order-events.topic=orders.created\n",
}
BILLING = {
    "src/main/java/com/example/billing/OrderListener.java": """package com.example.billing;

import org.springframework.kafka.annotation.KafkaListener;

public class OrderListener {

    @KafkaListener(topics = "orders.created")
    public void onOrder(String payload) {
    }
}
""",
}


def _build(tmp_path: Path, repo: str, files: dict[str, str]) -> Path:
    """Extract one repo the way a library caller would, add its service ports, and write its
    `graph.json`.
    """
    pytest.importorskip("tree_sitter_java")
    from graphify.extract import collect_files, extract
    from graphify.service_ports import extract_service_ports

    root = tmp_path / repo
    for relative, text in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    result = extract(
        collect_files(root), root=root, cache_root=tmp_path / f"{repo}-cache", parallel=False
    )
    ports = extract_service_ports(root, result["nodes"])
    return _write_graph(
        root / "graphify-out" / "graph.json",
        result["nodes"] + ports["nodes"],
        result["edges"] + ports["edges"],
    )


def test_a_producer_and_a_consumer_in_two_repos_are_connected_after_the_merge(tmp_path: Path):
    """Quarkus publishes on a channel whose topic is configured; Spring listens on the literal
    topic.
    """
    merged = _merge(
        tmp_path, _build(tmp_path, "orders", ORDERS), _build(tmp_path, "billing", BILLING)
    )
    graph = nx.Graph()
    for node in merged["data"]["nodes"]:
        graph.add_node(node["id"], label=node.get("label"))
    for edge in merged["data"]["links"]:
        graph.add_edge(edge["source"], edge["target"], relation=edge.get("relation"))
    publisher = next(
        n
        for n, d in graph.nodes(data=True)
        if n.startswith("orders::") and d["label"] == ".publish()"
    )
    listener = next(
        n
        for n, d in graph.nodes(data=True)
        if n.startswith("billing::") and d["label"] == ".onOrder()"
    )
    path = nx.shortest_path(graph, publisher, listener)
    relations = [graph.edges[u, v]["relation"] for u, v in zip(path, path[1:])]
    assert relations == ["provides_port", SHARED_PORT_RELATION, "requires_port"]


def test_global_add_one_repo_at_a_time_links_like_a_single_merge(tmp_path: Path):
    from unittest.mock import patch

    a = _write_graph(tmp_path / "a.json", [_port("p", "topic:orders", None)], [])
    b = _write_graph(tmp_path / "b.json", [_port("p", "topic:orders", None)], [])
    global_dir = tmp_path / ".graphify"
    with (
        patch("graphify.global_graph._GLOBAL_DIR", global_dir),
        patch("graphify.global_graph._GLOBAL_GRAPH", global_dir / "global-graph.json"),
        patch("graphify.global_graph._GLOBAL_MANIFEST", global_dir / "global-manifest.json"),
    ):
        from graphify.global_graph import _load_global_graph, global_add

        first = global_add(a, "orders")
        second = global_add(b, "billing")
        _write_graph(b, [_port("p", "topic:orders", None), _port("q", "topic:refunds", None)], [])
        third = global_add(b, "billing")
        graph = _load_global_graph()

    assert (first["cross_repo_ports"], second["cross_repo_ports"], third["cross_repo_ports"]) == (
        0,
        1,
        1,
    )
    assert _links(graph) == [("billing::p", "orders::p")]

"""Join service ports with the same interface key across repositories in a merged graph.

A single-repo build gives one ``service_port`` node per interface key (``graphify.service_ports``),
so a producer and a consumer of ``topic:orders`` in the same corpus already meet on it.
``merge-graphs`` and ``global add`` prefix every node id with its repo tag, so the same key
extracted in two repositories arrives as two unconnected nodes, and the hop that matters between two
services (the producer in one repo, the consumer in the other) has no path.

This pass adds a ``same_port_as`` edge between port nodes that carry the same key and come from
different repos, modelled on ``cross_repo_types``: edges only, no node merging, so each side keeps
its own evidence, environments and provenance. The edge is ``INFERRED``: equal keys say that both
sides name the same interface, not that they are wired to the same broker or server at runtime. It
clears its own previous output before recomputing, so composing repos one at a time (``global add``)
lands where a single ``merge-graphs`` of the same inputs would.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    import networkx as nx

SHARED_PORT_RELATION = "same_port_as"
CROSS_REPO_PORT_MARKER = "_cross_repo_port"
_PORT_NODE_TYPE = "service_port"


def _port_key(data: dict) -> str:
    metadata = data.get("metadata")
    port = metadata.get(_PORT_NODE_TYPE) if isinstance(metadata, dict) else None
    key = port.get("key") if isinstance(port, dict) else None
    return key if isinstance(key, str) else ""


def link_shared_service_ports(merged: "nx.Graph") -> int:
    """Link port nodes that share a key across repos. Returns the edge count added.

    A candidate is a sourced ``service_port`` node with a repo tag and a key in its metadata. Every
    pair of candidates with the same key and different repos gets one edge; pairs already connected
    are left alone.
    """
    stale = [(u, v) for u, v, data in merged.edges(data=True) if data.get(CROSS_REPO_PORT_MARKER)]
    merged.remove_edges_from(stale)

    by_key: dict[str, list[str]] = defaultdict(list)
    for node, data in merged.nodes(data=True):
        if (
            data.get("type") != _PORT_NODE_TYPE
            or not data.get("source_file")
            or not data.get("repo")
        ):
            continue
        key = _port_key(data)
        if key:
            by_key[key].append(node)

    added = 0
    for key in sorted(by_key):
        nodes = sorted(by_key[key])
        for index, left in enumerate(nodes):
            for right in nodes[index + 1 :]:
                if merged.nodes[left].get("repo") == merged.nodes[right].get("repo"):
                    continue
                if merged.has_edge(left, right):
                    continue
                merged.add_edge(
                    left,
                    right,
                    relation=SHARED_PORT_RELATION,
                    context="cross_repo",
                    confidence="INFERRED",
                    source_file=str(merged.nodes[left].get("source_file") or ""),
                    weight=1.0,
                    _src=left,
                    _tgt=right,
                    **{CROSS_REPO_PORT_MARKER: True},
                )
                added += 1
    return added

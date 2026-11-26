"""Service ports of a corpus as an extraction fragment: port nodes and the edges from the code that
owns them.

A port node stands for one interface key (``topic:orders``, ``grpc:orders.v1.OrderService``,
``artifact:com.example:platform-parent``), one node per key in the corpus, with an id derived from a
hash of the key (``make_id`` folds case, and topic names are case-sensitive). Its
``source_file``/``source_location`` is the first evidence in path order. Each piece of evidence
becomes an edge from the declaration that owns it to the port node: ``provides_port`` or
``requires_port``. A provider and a consumer in the same corpus therefore meet on the node.

The owner is looked up among the nodes the caller already extracted, never minted: a class or method
node with the same ``source_file``, ``source_location`` and name, or the ``manifest_ingest`` package
node of a ``pom.xml``. When there is not exactly one candidate the evidence gives no edge and is
counted as unanchored.

Confidence of an edge:

- ``EXTRACTED``: the key is written in the source (a literal, a constant, ``SERVICE_NAME`` of a
  generated gRPC class present in the corpus, the coordinates of a pom);
- ``INFERRED``: the key needs a deduction: configuration resolution (placeholders, a channel's topic
  key), the grpc-java naming convention for rpc names, or a Kafka Streams receiver taken from the
  start of a call chain;
- ``AMBIGUOUS``: the key is a framework default stated nowhere in the corpus (a channel without a
  topic key takes the channel name as topic).

Anything the recognizers could not resolve produces nothing in the graph; it is listed in the
report.
"""

from __future__ import annotations

import hashlib
import os
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from graphify.ids import make_id
from graphify.service_ports.annotations import ConstantIndex
from graphify.service_ports.config.bindings import (
    CONFIG_ORIGINS,
    FROM_DEFAULT,
    EnvironmentPort,
    bind_to_environments,
)
from graphify.service_ports.config.environments import (
    RepositoryConfig,
    is_config_file,
    load_repository_config,
)
from graphify.service_ports.maven import pom_ports
from graphify.service_ports.model import Direction, FileContext, LocalResolution, Port, PortKind
from graphify.service_ports.recognizers import RECOGNIZERS
from graphify.service_ports.recognizers.shared import JAVA_SUFFIX
from graphify.service_ports.recognizers.spring import RECEIVER_FROM_CHAIN

PORT_NODE_TYPE = "service_port"
PORT_CONTEXT = "service_port"
PROVIDES_RELATION = "provides_port"
REQUIRES_RELATION = "requires_port"
METADATA_KEY = "service_port"
POM_FILE = "pom.xml"
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_CONFIG_FILE_BYTES = 1024 * 1024
_MODULE_SOURCES = "src/main/"
_RELATIONS = {Direction.PROVIDES: PROVIDES_RELATION, Direction.REQUIRES: REQUIRES_RELATION}
_CONFIDENCE_ORDER = ("EXTRACTED", "INFERRED", "AMBIGUOUS")
# Port attributes worth keeping on an edge; the others are recognizer internals.
_EDGE_ATTRIBUTES = (
    "role",
    "channel",
    "config_key",
    "config_origins",
    "binding",
    "group_id",
    "stub_factory",
    "client_name",
    "rpc_name",
    "relation",
    "version",
    FROM_DEFAULT,
    RECEIVER_FROM_CHAIN,
)


@dataclass
class ServicePortReport:
    edges: int = 0
    port_nodes: int = 0
    unresolved: list[dict] = field(default_factory=list)
    unanchored: list[dict] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        reasons = Counter(entry["reason"] for entry in self.unresolved)
        return {
            "edges": self.edges,
            "port_nodes": self.port_nodes,
            "unresolved": self.unresolved,
            "unresolved_by_reason": dict(sorted(reasons.items())),
            "unanchored": self.unanchored,
            "skipped_files": sorted(self.skipped_files),
        }


def service_port_files(root: Path) -> list[Path]:
    """Java sources, ``pom.xml`` and application/Helm configuration under ``root``, with the scan's
    own exclusions (noise directories, ``.graphifyignore``, paths resolving outside ``root``).
    ``collect_files`` does not list ``.properties`` files, which is why this walk exists.
    """
    from graphify.detect import (
        _is_ignored,
        _is_noise_dir,
        _load_graphifyignore,
        _resolves_under_root,
    )

    root = root.resolve()
    patterns = _load_graphifyignore(root)
    cache: dict[Path, bool] = {}
    found: list[Path] = []
    for directory, subdirectories, files in os.walk(root):
        base = Path(directory)
        subdirectories[:] = sorted(
            name
            for name in subdirectories
            if not _is_noise_dir(name, base)
            and not (patterns and _is_ignored(base / name, root, patterns, _cache=cache))
        )
        for name in sorted(files):
            path = base / name
            relative = path.relative_to(root).as_posix()
            if not _is_service_port_file(relative):
                continue
            if patterns and _is_ignored(path, root, patterns, _cache=cache):
                continue
            if _resolves_under_root(path, root):
                found.append(path)
    return found


def extract_service_ports(
    root: Path, nodes: Iterable[Mapping], *, paths: Iterable[Path] | None = None
) -> dict:
    """``{"nodes", "edges", "service_port_report"}`` for the corpus at ``root``.

    ``nodes`` are the nodes already extracted from the same corpus with the same ``root``
    (``extract(...)["nodes"]``); ``paths`` defaults to :func:`service_port_files`. Nothing is read
    outside ``root`` and no input is mutated.
    """
    root = root.resolve()
    relatives = sorted(
        {
            relative
            for relative in (
                _relative(root, Path(path))
                for path in (service_port_files(root) if paths is None else paths)
            )
            if relative and _is_service_port_file(relative)
        }
    )
    report = ServicePortReport()
    evidence = _collect_ports(root, relatives, report)
    owners = _OwnerIndex(root, nodes)
    builder = _FragmentBuilder()
    for relative, bound in evidence:
        owner_id = owners.find(relative, bound.port)
        if owner_id is None:
            report.unanchored.append(_describe(relative, bound.port))
            continue
        builder.add(owner_id, relative, bound)
    fragment = builder.fragment()
    report.edges, report.port_nodes = len(fragment["edges"]), len(fragment["nodes"])
    return {**fragment, "service_port_report": report.as_dict()}


def port_node_id(key: str) -> str:
    return make_id(PORT_NODE_TYPE, hashlib.sha256(key.encode("utf-8")).hexdigest()[:16])


def _is_service_port_file(relative: str) -> bool:
    name = PurePosixPath(relative).name
    return relative.endswith(JAVA_SUFFIX) or name == POM_FILE or is_config_file(relative)


def _relative(root: Path, path: Path) -> str:
    try:
        return (path if path.is_absolute() else root / path).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return ""


def _node_source(root: Path, source_file: str) -> str:
    if not source_file:
        return ""
    if Path(source_file).is_absolute():
        return _relative(root, Path(source_file))
    return source_file.replace("\\", "/")


def _read(root: Path, relative: str, limit: int) -> bytes | None:
    path = root / relative
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _module_of(relative: str) -> str:
    """Directory prefix of the module a file belongs to: what precedes ``src/main/``, or the corpus
    root.
    """
    index = ("/" + relative).find("/" + _MODULE_SOURCES)
    return relative[: index - 1] if index > 0 else ""


def _collect_ports(
    root: Path, relatives: list[str], report: ServicePortReport
) -> list[tuple[str, EnvironmentPort]]:
    java = [relative for relative in relatives if relative.endswith(JAVA_SUFFIX)]
    configs = [relative for relative in relatives if is_config_file(relative)]
    index = ConstantIndex(java, lambda relative: _read(root, relative, MAX_SOURCE_BYTES))
    module_configs: dict[str, RepositoryConfig] = {}
    evidence: list[tuple[str, EnvironmentPort]] = []
    for relative in java:
        source = _read(root, relative, MAX_SOURCE_BYTES)
        if source is None:
            report.skipped_files.append(relative)
            continue
        module = _module_of(relative)
        if module not in module_configs:
            module_configs[module] = _module_config(root, module, configs, report)
        context = FileContext(relative, source)
        for recognize in RECOGNIZERS:
            for port in recognize(context, index):
                evidence.extend(
                    (relative, bound)
                    for bound in bind_to_environments(module_configs[module], port)
                )
    for relative in relatives:
        if PurePosixPath(relative).name != POM_FILE:
            continue
        reading = pom_ports(FileContext(relative, _read(root, relative, MAX_SOURCE_BYTES) or b""))
        if reading.malformed:
            report.skipped_files.append(relative)
        evidence.extend((relative, EnvironmentPort(port)) for port in reading.ports)
    resolved = []
    for relative, bound in evidence:
        if (
            bound.port.resolution is LocalResolution.UNRESOLVED
            or bound.port.kind is PortKind.CHANNEL
        ):
            report.unresolved.append(_describe(relative, bound.port))
        else:
            resolved.append((relative, bound))
    return resolved


def _module_config(
    root: Path, module: str, configs: list[str], report: ServicePortReport
) -> RepositoryConfig:
    prefix = f"{module}/" if module else ""
    config = load_repository_config(
        root,
        [relative for relative in configs if relative.startswith(prefix)],
        MAX_CONFIG_FILE_BYTES,
    )
    report.skipped_files.extend(
        file
        for file in (*config.report.too_large, *config.report.malformed)
        if file not in report.skipped_files
    )
    return config


def _describe(relative: str, port: Port) -> dict:
    """Names only, never node ids: the report must survive id remapping."""
    entry: dict[str, object] = {
        "source_file": relative,
        "source_location": f"L{port.line}",
        "kind": port.kind.value,
        "direction": port.direction.value,
        "owner": port.owner_name,
        "reason": port.unresolved_reason
        or ("channel_without_topic" if port.kind is PortKind.CHANNEL else ""),
    }
    for name in ("expression", "placeholder", "java_type", "generated_class", "missing_variables"):
        if name in port.attributes:
            entry[name] = _json_value(port.attributes[name])
    return entry


def _json_value(value: object) -> object:
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(getattr(value, "value", value))


class _OwnerIndex:
    def __init__(self, root: Path, nodes: Iterable[Mapping]) -> None:
        self._by_location: dict[tuple[str, str], list[Mapping]] = {}
        self._packages: dict[str, list[Mapping]] = {}
        for node in nodes:
            source = _node_source(root, str(node.get("source_file") or ""))
            if not source:
                continue
            if node.get("type") == "package":
                self._packages.setdefault(source, []).append(node)
            location = str(node.get("source_location") or "")
            if location:
                self._by_location.setdefault((source, location), []).append(node)

    def find(self, relative: str, port: Port) -> str | None:
        if port.kind is PortKind.ARTIFACT:
            candidates = self._packages.get(relative, [])
        else:
            labels = {port.owner_name, f".{port.owner_name}()"}
            candidates = [
                node
                for node in self._by_location.get((relative, f"L{port.owner_line}"), [])
                if node.get("label") in labels and node.get("type") != "package"
            ]
        return str(candidates[0]["id"]) if len(candidates) == 1 else None


def _confidence(port: Port) -> str:
    attributes = port.attributes
    if attributes.get(FROM_DEFAULT):
        return "AMBIGUOUS"
    if (
        port.kind is PortKind.GRPC_OPERATION
        or CONFIG_ORIGINS in attributes
        or attributes.get(RECEIVER_FROM_CHAIN)
    ):
        return "INFERRED"
    return "EXTRACTED"


class _FragmentBuilder:
    def __init__(self) -> None:
        self._nodes: dict[str, dict] = {}
        self._edges: dict[tuple[str, str, str], dict] = {}

    def add(self, owner_id: str, relative: str, bound: EnvironmentPort) -> None:
        port = bound.port
        key = str(port.key)
        node_id = port_node_id(key)
        location = f"L{port.line}"
        node = self._nodes.get(node_id)
        if node is None or (relative, port.line) < (
            node["source_file"],
            int(node["source_location"][1:]),
        ):
            self._nodes[node_id] = {
                "id": node_id,
                "label": key,
                "file_type": "code",
                "type": PORT_NODE_TYPE,
                "source_file": relative,
                "source_location": location,
                "metadata": {METADATA_KEY: {"key": key, "kind": port.kind.value}},
            }
        relation = _RELATIONS[port.direction]
        confidence = _confidence(port)
        edge_key = (owner_id, node_id, relation)
        existing = self._edges.get(edge_key)
        details: dict[str, object] = {
            name: _json_value(port.attributes[name])
            for name in _EDGE_ATTRIBUTES
            if name in port.attributes
        }
        if existing is not None:
            _merge_evidence(existing, confidence, bound, details)
            return
        details["environments"] = list(bound.environments)
        details["environments_unresolved"] = list(bound.environments_unresolved)
        edge = {
            "source": owner_id,
            "target": node_id,
            "relation": relation,
            "context": PORT_CONTEXT,
            "confidence": confidence,
            "source_file": relative,
            "source_location": location,
            "weight": 1.0,
            "metadata": {METADATA_KEY: details},
        }
        if confidence == "EXTRACTED":
            edge["confidence_score"] = 1.0
        self._edges[edge_key] = edge

    def fragment(self) -> dict:
        nodes = [self._nodes[node_id] for node_id in sorted(self._nodes)]
        edges = [self._edges[key] for key in sorted(self._edges)]
        return {"nodes": nodes, "edges": edges}


def _merge_evidence(
    edge: dict, confidence: str, bound: EnvironmentPort, details: dict[str, object]
) -> None:
    """The same owner reaching the same port twice (two annotations, two bindings) is one edge:
    environments are united (an empty list holds everywhere and absorbs the others), configuration
    origins too, and the weakest confidence wins.
    """
    current = edge["metadata"][METADATA_KEY]
    if not current["environments"] or not bound.environments:
        current["environments"] = []
    else:
        current["environments"] = sorted(set(current["environments"]) | set(bound.environments))
    current["environments_unresolved"] = sorted(
        set(current["environments_unresolved"]) | set(bound.environments_unresolved)
    )
    origins = details.get(CONFIG_ORIGINS)
    if isinstance(origins, list):
        current[CONFIG_ORIGINS] = list(dict.fromkeys([*current.get(CONFIG_ORIGINS, []), *origins]))
    if _CONFIDENCE_ORDER.index(confidence) > _CONFIDENCE_ORDER.index(edge["confidence"]):
        edge["confidence"] = confidence
        edge.pop("confidence_score", None)
        if details.get(FROM_DEFAULT):
            current[FROM_DEFAULT] = True

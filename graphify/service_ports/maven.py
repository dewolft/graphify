"""Maven ports: the artifact a pom produces, its ``<parent>`` and the BOMs it imports.

Ordinary dependencies are not read here: ``manifest_ingest`` already emits them as ``depends_on``
edges between package nodes keyed by ``groupId:artifactId``. The artifact key built here
(``artifact:<groupId>:<artifactId>``) carries the same ``groupId:artifactId``. Neither ``<parent>``
nor an imported BOM is a dependency there, so a module and the parent pom it inherits from stay
unconnected; these ports connect them, also across repositories.

The pom is parsed with the standard library after rejecting any DTD or entity declaration (a pom
never has one), as ``extract`` does for MSBuild and Lazarus project files.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import xml.etree.ElementTree as ElementTree

from graphify.service_ports.model import Direction, FileContext, Port, PortKind, artifact_key

PARENT_RELATION = "parent"
BOM_RELATION = "bom"
_PLACEHOLDER = re.compile(r"\$\{([^}]{1,200})\}")
_MAX_SUBSTITUTION_ROUNDS = 5
_RANGE_START = ("[", "(")
_FIRST_LINE = 1
MAX_POM_BYTES = 2 * 1024 * 1024
_FORBIDDEN_DECLARATIONS = (b"<!doctype", b"<!entity")


@dataclass(frozen=True)
class PomReading:
    ports: list[Port] = field(default_factory=list)
    malformed: bool = False


@dataclass(frozen=True)
class PomsSummary:
    ports: list[Port]
    skipped: int


def _unqualify(root) -> None:
    namespace_end = root.tag.find("}") if root.tag.startswith("{") else -1
    if namespace_end < 0:
        return
    for element in root.iter():
        if isinstance(element.tag, str) and element.tag.startswith("{"):
            element.tag = element.tag.split("}", 1)[1]


def _text(element, path: str) -> str:
    return (element.findtext(path) or "").strip() if element is not None else ""


def _properties(root) -> dict[str, str]:
    values = {
        child.tag: (child.text or "").strip()
        for child in root.findall("properties/*")
        if isinstance(child.tag, str) and child.text
    }
    parent_group, parent_version = _text(root, "parent/groupId"), _text(root, "parent/version")
    group = _text(root, "groupId") or parent_group
    version = _text(root, "version") or parent_version
    builtins = {
        "project.groupId": group,
        "project.artifactId": _text(root, "artifactId"),
        "project.version": version,
        "project.parent.groupId": parent_group,
        "project.parent.version": parent_version,
    }
    values.update({name: value for name, value in builtins.items() if value})
    return values


def _substitute(text: str, properties: Mapping[str, str]) -> str:
    for _ in range(_MAX_SUBSTITUTION_ROUNDS):
        replaced = _PLACEHOLDER.sub(
            lambda match: properties.get(match.group(1), match.group(0)), text
        )
        if replaced == text:
            break
        text = replaced
    return text


def _version_attributes(raw: str, properties: Mapping[str, str]) -> dict[str, object]:
    if not raw:
        return {}
    resolved = _substitute(raw, properties)
    if _PLACEHOLDER.search(resolved):
        return {"version_unresolved": raw}
    return {"version": resolved}


def _port(
    direction: Direction, group: str, artifact: str, owner: str, attributes: dict[str, object]
) -> Port:
    return Port(
        kind=PortKind.ARTIFACT,
        key=artifact_key(group, artifact),
        direction=direction,
        line=_FIRST_LINE,
        owner_name=owner,
        owner_line=_FIRST_LINE,
        attributes=attributes,
    )


def _coordinates(
    element, properties: Mapping[str, str], default_group: str = ""
) -> tuple[str, str]:
    group = _substitute(_text(element, "groupId"), properties) or default_group
    return group, _substitute(_text(element, "artifactId"), properties)


def _imported_boms(root) -> Iterable:
    for dependency in root.findall("dependencyManagement/dependencies/dependency"):
        if _text(dependency, "scope") == "import" and _text(dependency, "type") == "pom":
            yield dependency


def _parse(source: bytes):
    lowered = source.lower()
    if len(source) > MAX_POM_BYTES or any(
        declaration in lowered for declaration in _FORBIDDEN_DECLARATIONS
    ):
        return None
    try:
        root = ElementTree.fromstring(source)
    except (ElementTree.ParseError, ValueError):
        return None
    _unqualify(root)
    return root if root.tag == "project" else None


def pom_ports(context: FileContext) -> PomReading:
    root = _parse(context.source)
    if root is None:
        return PomReading(malformed=True)
    properties = _properties(root)
    parent = root.find("parent")
    parent_group, parent_artifact = (
        _coordinates(parent, properties) if parent is not None else ("", "")
    )
    group, artifact = _coordinates(root, properties, default_group=parent_group)
    ports: list[Port] = []
    if artifact:
        version = _version_attributes(
            _text(root, "version") or _text(parent, "version"), properties
        )
        ports.append(_port(Direction.PROVIDES, group, artifact, artifact, version))
    owner = artifact or context.relative
    if parent_artifact:
        attributes = {
            "relation": PARENT_RELATION,
            **_version_attributes(_text(parent, "version"), properties),
        }
        ports.append(_port(Direction.REQUIRES, parent_group, parent_artifact, owner, attributes))
    for bom in _imported_boms(root):
        bom_group, bom_artifact = _coordinates(bom, properties)
        if bom_artifact:
            attributes = {
                "relation": BOM_RELATION,
                **_version_attributes(_text(bom, "version"), properties),
            }
            ports.append(_port(Direction.REQUIRES, bom_group, bom_artifact, owner, attributes))
    return PomReading(ports=ports)


def read_poms(contexts: Iterable[FileContext]) -> PomsSummary:
    ports: list[Port] = []
    skipped = 0
    for context in contexts:
        reading = pom_ports(context)
        ports.extend(reading.ports)
        skipped += reading.malformed
    return PomsSummary(ports=ports, skipped=skipped)


def version_mismatch(required: str | None, provided: str | None) -> bool:
    """True when both versions are known, comparable (not a version range) and different."""
    required, provided = (required or "").strip(), (provided or "").strip()
    if not required or not provided or required.startswith(_RANGE_START):
        return False
    return required != provided

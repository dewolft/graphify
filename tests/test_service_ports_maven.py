from __future__ import annotations


import pytest

from graphify.service_ports.maven import PomReading, pom_ports, read_poms
from graphify.service_ports.model import Direction, FileContext, Port, PortKind, artifact_key

NAMESPACE = 'xmlns="http://maven.apache.org/POM/4.0.0"'

CHILD_POM = f"""<project {NAMESPACE}>
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>com.example</groupId>
    <artifactId>platform-parent</artifactId>
    <version>2.1.0</version>
  </parent>
  <artifactId>orders-service</artifactId>
  <properties>
    <bom.version>3.4.5</bom.version>
  </properties>
  <dependencyManagement>
    <dependencies>
      <dependency>
        <groupId>com.example</groupId>
        <artifactId>shared-bom</artifactId>
        <version>${{bom.version}}</version>
        <type>pom</type>
        <scope>import</scope>
      </dependency>
      <dependency>
        <groupId>com.example</groupId>
        <artifactId>pinned-only</artifactId>
        <version>1.0.0</version>
      </dependency>
    </dependencies>
  </dependencyManagement>
  <dependencies>
    <dependency>
      <groupId>com.example</groupId>
      <artifactId>billing-client</artifactId>
      <version>1.2.3</version>
    </dependency>
  </dependencies>
</project>
"""


def context(source: str, relative: str = "orders/pom.xml") -> FileContext:
    return FileContext(relative=relative, source=source.encode())


def ports_by_relation(reading: PomReading) -> dict[str, Port]:
    return {str(port.attributes.get("relation", "self")): port for port in reading.ports}


def test_artifact_inherits_group_and_version_from_parent():
    reading = pom_ports(context(CHILD_POM))
    provided = [port for port in reading.ports if port.direction is Direction.PROVIDES]
    assert len(provided) == 1
    assert provided[0].kind is PortKind.ARTIFACT
    assert provided[0].key == artifact_key("com.example", "orders-service")
    assert provided[0].attributes["version"] == "2.1.0"


def test_parent_is_required_with_relation_and_version():
    port = ports_by_relation(pom_ports(context(CHILD_POM)))["parent"]
    assert port.direction is Direction.REQUIRES
    assert port.key == artifact_key("com.example", "platform-parent")
    assert port.attributes["version"] == "2.1.0"


def test_imported_bom_is_required_with_property_resolved():
    port = ports_by_relation(pom_ports(context(CHILD_POM)))["bom"]
    assert port.direction is Direction.REQUIRES
    assert port.key == artifact_key("com.example", "shared-bom")
    assert port.attributes["version"] == "3.4.5"


def test_plain_dependencies_and_pinned_management_entries_are_not_ports():
    keys = {port.key for port in pom_ports(context(CHILD_POM)).ports}
    assert artifact_key("com.example", "billing-client") not in keys
    assert artifact_key("com.example", "pinned-only") not in keys


def test_project_version_placeholders_are_resolved():
    pom = f"""<project {NAMESPACE}>
  <groupId>com.example</groupId><artifactId>billing</artifactId><version>5.0.0</version>
  <parent><groupId>com.example</groupId><artifactId>root</artifactId><version>4.0.0</version></parent>
  <dependencyManagement><dependencies>
    <dependency><groupId>com.example</groupId><artifactId>own-bom</artifactId>
      <version>${{project.version}}</version><type>pom</type><scope>import</scope></dependency>
    <dependency><groupId>com.example</groupId><artifactId>old-bom</artifactId>
      <version>${{project.parent.version}}</version><type>pom</type><scope>import</scope></dependency>
  </dependencies></dependencyManagement>
</project>"""
    versions = {port.key: port.attributes["version"] for port in pom_ports(context(pom)).ports}
    assert versions[artifact_key("com.example", "billing")] == "5.0.0"
    assert versions[artifact_key("com.example", "own-bom")] == "5.0.0"
    assert versions[artifact_key("com.example", "old-bom")] == "4.0.0"


def test_unknown_placeholder_is_kept_as_unresolved_not_as_version():
    pom = f"""<project {NAMESPACE}>
  <groupId>com.example</groupId><artifactId>billing</artifactId><version>1</version>
  <dependencyManagement><dependencies>
    <dependency><groupId>com.example</groupId><artifactId>some-bom</artifactId>
      <version>${{missing.property}}</version><type>pom</type><scope>import</scope></dependency>
  </dependencies></dependencyManagement>
</project>"""
    port = ports_by_relation(pom_ports(context(pom)))["bom"]
    assert "version" not in port.attributes
    assert port.attributes["version_unresolved"] == "${missing.property}"


def test_pom_without_namespace_is_read():
    pom = "<project><groupId>com.example</groupId><artifactId>plain</artifactId><version>1.0</version></project>"
    port = pom_ports(context(pom)).ports[0]
    assert port.key == artifact_key("com.example", "plain")


def test_import_scope_without_pom_type_is_not_a_bom():
    pom = f"""<project {NAMESPACE}>
  <groupId>com.example</groupId><artifactId>billing</artifactId><version>1</version>
  <dependencyManagement><dependencies>
    <dependency><groupId>com.example</groupId><artifactId>library</artifactId>
      <version>1</version><scope>import</scope></dependency>
  </dependencies></dependencyManagement>
</project>"""
    assert "bom" not in ports_by_relation(pom_ports(context(pom)))


def test_malformed_pom_is_skipped_and_counted_without_raising():
    summary = read_poms(
        [context("<project><unclosed>"), context(CHILD_POM), context("not xml at all")]
    )
    assert summary.skipped == 2
    assert len(summary.ports) == 3


def test_xml_entity_attack_is_refused_not_expanded():
    attack = (
        '<?xml version="1.0"?><!DOCTYPE project [<!ENTITY secret SYSTEM "file:///etc/hostname">]>'
        "<project><groupId>com.example</groupId><artifactId>&secret;</artifactId></project>"
    )
    reading = pom_ports(context(attack))
    assert reading.malformed
    assert reading.ports == []


def test_non_project_root_counts_as_skipped():
    assert pom_ports(context("<settings/>")).malformed


def test_artifact_key_matches_frozen_graphify_package_id():
    """``manifest_ingest`` names a package node ``pkg_<normalized g:a>``; the artifact key carries
    the same g:a.
    """
    pom = f"<project {NAMESPACE}><groupId>com.example</groupId><artifactId>billing-client</artifactId></project>"
    key = pom_ports(context(pom)).ports[0].key
    assert key == "artifact:com.example:billing-client"
    assert key is not None
    assert key.removeprefix("artifact:") == "com.example:billing-client"
    assert "pkg_com_example_billing_client" == "pkg_" + key.removeprefix("artifact:").replace(
        ".", "_"
    ).replace(":", "_").replace("-", "_")


def test_no_duplicate_with_graphify_depends_on_same_key(tmp_path):
    from graphify.ids import make_id
    from graphify.manifest_ingest import extract_package_manifest

    consumer = tmp_path / "pom.xml"
    consumer.write_text(
        CHILD_POM.replace("<artifactId>orders-service", "<artifactId>consumer"), encoding="utf-8"
    )
    producer_dir = tmp_path / "billing"
    producer_dir.mkdir()
    producer = producer_dir / "pom.xml"
    producer.write_text(
        f"<project {NAMESPACE}><groupId>com.example</groupId><artifactId>billing-client</artifactId>"
        "<version>1.2.3</version></project>",
        encoding="utf-8",
    )
    consumer_graph = extract_package_manifest(consumer)
    producer_graph = extract_package_manifest(producer)
    dependency_target = consumer_graph["edges"][0]["target"]

    provided = pom_ports(FileContext(relative="billing/pom.xml", source=producer.read_bytes()))
    key = provided.ports[0].key
    assert key == artifact_key("com.example", "billing-client")
    assert key is not None
    group, artifact = key.removeprefix("artifact:").split(":")
    assert make_id("pkg", f"{group}:{artifact}") == dependency_target
    assert producer_graph["nodes"][0]["id"] == dependency_target
    assert producer_graph["nodes"][0]["label"] == f"{group}:{artifact}"

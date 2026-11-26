from __future__ import annotations

from pathlib import Path

import pytest

from graphify.service_ports.config.environments import RepositoryConfig, load_repository_config
from graphify.service_ports.config.resolve import (
    ValueStatus,
    ports_for_key,
    ports_for_raw_value,
    resolve_key,
    resolve_raw_value,
)

REPOSITORY = Path(__file__).parent / "fixtures" / "service_ports" / "config_repository"
MAX_BYTES = 1024 * 1024
ALL = ("base", "dev", "local", "preprod", "prod")


def _load(root: Path, max_bytes: int) -> RepositoryConfig:
    """Every file under ``root``: the loader itself picks the configuration files and skips the rest."""
    files = [
        path.relative_to(root).as_posix() for path in sorted(root.rglob("*")) if not path.is_dir()
    ]
    return load_repository_config(root, files, max_bytes)


@pytest.fixture(scope="module")
def config() -> RepositoryConfig:
    return _load(REPOSITORY, MAX_BYTES)


def _repository(tmp_path: Path, files: dict[str, str]) -> RepositoryConfig:
    for relative, text in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return _load(tmp_path, MAX_BYTES)


def _by_value(ports) -> dict[str | None, tuple[str, ...]]:
    return {port.value: port.environments for port in ports}


def _values(resolutions) -> dict[str, str | None]:
    return {environment: resolution.value for environment, resolution in resolutions.items()}


def test_topic_gives_one_port_per_distinct_value(config: RepositoryConfig) -> None:
    ports = ports_for_key(config, "mp.messaging.outgoing.orders-out.topic")
    assert _by_value(ports) == {
        "orders-created": ("base", "dev", "preprod"),
        "orders-created-prod": ("prod",),
        "orders-local": ("local",),
    }


def test_fully_resolved_ports_have_no_unresolved_environments(config: RepositoryConfig) -> None:
    ports = ports_for_key(config, "mp.messaging.outgoing.orders-out.topic")
    assert {port.environments_unresolved for port in ports} == {()}


def test_profile_wins_over_base_properties(config: RepositoryConfig) -> None:
    assert (
        resolve_key(config, "quarkus.grpc.clients.billing.host")["preprod"].value
        == "billing-preprod"
    )


def test_environment_variables_win_over_base_values(config: RepositoryConfig) -> None:
    assert (
        resolve_key(config, "quarkus.grpc.clients.billing.host")["prod"].value == "billing.prod.svc"
    )


def test_external_reference_is_unresolved_and_named(config: RepositoryConfig) -> None:
    base = resolve_key(config, "quarkus.grpc.clients.billing.host")["base"]
    assert (base.status, base.value, base.variables) == (
        ValueStatus.EXTERNAL_REFERENCE,
        None,
        ("BILLING_HOST",),
    )


def test_unresolved_environments_are_listed_on_every_port(config: RepositoryConfig) -> None:
    ports = ports_for_key(config, "quarkus.grpc.clients.billing.host")
    assert [(port.value, port.environments, port.environments_unresolved) for port in ports] == [
        ("billing-dev", ("dev",), ("base", "local")),
        ("billing-preprod", ("preprod",), ("base", "local")),
        ("billing.prod.svc", ("prod",), ("base", "local")),
    ]


def test_missing_variable_is_named(config: RepositoryConfig) -> None:
    ports = ports_for_key(config, "orders.audit.topic")
    assert [
        (port.value, port.environments, port.environments_unresolved, port.missing_variables)
        for port in ports
    ] == [("orders-audit", ("prod",), ("base", "dev", "local", "preprod"), ("AUDIT_PREFIX",))]


def test_missing_variable_status(config: RepositoryConfig) -> None:
    dev = resolve_key(config, "orders.audit.topic")["dev"]
    assert (dev.status, dev.value, dev.variables) == (
        ValueStatus.MISSING_VARIABLE,
        None,
        ("AUDIT_PREFIX",),
    )


def test_default_is_used_when_variable_is_missing(config: RepositoryConfig) -> None:
    ports = ports_for_key(config, "mp.messaging.incoming.billing-in.topic")
    assert _by_value(ports) == {"billing-events": ALL}


def test_value_from_base_variables_reaches_every_environment(config: RepositoryConfig) -> None:
    assert _by_value(ports_for_key(config, "kafka.bootstrap.servers")) == {"kafka:9092": ALL}


def test_absent_key_gives_no_ports(config: RepositoryConfig) -> None:
    assert ports_for_key(config, "no.such.key") == ()


def test_raw_value_without_placeholders_holds_everywhere(config: RepositoryConfig) -> None:
    assert _by_value(ports_for_raw_value(config, "orders-literal")) == {"orders-literal": ()}


def test_raw_value_resolved_per_environment(config: RepositoryConfig) -> None:
    ports = ports_for_raw_value(config, "${ORDERS_TOPIC}")
    assert _by_value(ports) == {
        "orders-created": ("base", "dev", "local", "preprod"),
        "orders-created-prod": ("prod",),
    }


def test_raw_value_can_refer_to_configuration_keys(config: RepositoryConfig) -> None:
    ports = ports_for_raw_value(config, "${mp.messaging.outgoing.orders-out.topic}")
    assert _by_value(ports)["orders-local"] == ("local",)


def test_variables_win_over_configuration_keys(tmp_path: Path) -> None:
    config = _repository(
        tmp_path,
        {
            "application.properties": "NAME=from-properties\n",
            "values.yaml": "env:\n  - name: NAME\n    value: from-helm\n",
        },
    )
    assert _values(resolve_raw_value(config, "${NAME}")) == {"base": "from-helm"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("${A:${B:fallback}}", "fallback"),
        ("${MISSING:${KNOWN}}", "known"),
        ("${KNOWN}-${OTHER}", "known-other"),
        ("prefix-${KNOWN}-suffix", "prefix-known-suffix"),
        ("${MISSING:}", ""),
        ("${MISSING:a:b}", "a:b"),
        ("${unclosed", "${unclosed"),
        ("plain {braces}", "plain {braces}"),
    ],
)
def test_placeholders(tmp_path: Path, raw: str, expected: str) -> None:
    config = _repository(
        tmp_path,
        {
            "values.yaml": "env:\n  - name: KNOWN\n    value: known\n"
            "  - name: OTHER\n    value: other\n"
        },
    )
    assert _values(resolve_raw_value(config, raw)) == {"base": expected}


def test_nested_property_references(tmp_path: Path) -> None:
    config = _repository(
        tmp_path,
        {
            "application.properties": "prefix=${ENV_NAME}\ntopic=${prefix}.orders\n",
            "values.yaml": "env:\n  - name: ENV_NAME\n    value: shop\n",
        },
    )
    assert _values(resolve_key(config, "topic")) == {"base": "shop.orders"}


def test_circular_references_are_unresolved(tmp_path: Path) -> None:
    config = _repository(tmp_path, {"application.properties": "a=${b}\nb=${a}\n"})
    assert resolve_key(config, "a")["base"].status is ValueStatus.CIRCULAR_REFERENCE


def test_templated_variable_is_unresolved(tmp_path: Path) -> None:
    config = _repository(
        tmp_path,
        {
            "application.properties": "topic=${T}\n",
            "values.yaml": "env:\n  - name: T\n    value: '{{ .Values.t }}'\n",
        },
    )
    assert resolve_key(config, "topic")["base"].status is ValueStatus.TEMPLATED


def test_single_environment_repository_holds_everywhere(tmp_path: Path) -> None:
    config = _repository(
        tmp_path,
        {
            "application.properties": "topic=${T}\n",
            "values.yaml": "env:\n  - name: T\n    value: orders\n",
        },
    )
    assert _by_value(ports_for_key(config, "topic")) == {"orders": ()}


def test_repository_without_configuration(tmp_path: Path) -> None:
    config = _repository(tmp_path, {"README.md": "nothing\n"})
    ports = ports_for_raw_value(config, "${T}")
    assert [(port.value, port.environments, port.environments_unresolved) for port in ports] == [
        (None, (), ("base",))
    ]


def test_origins_point_at_configuration_lines(config: RepositoryConfig) -> None:
    prod = resolve_key(config, "mp.messaging.outgoing.orders-out.topic")["prod"]
    assert [(origin.file, origin.line) for origin in prod.origins] == [
        ("src/main/resources/application.properties", 4),
        ("helm/orders/values-prod.yaml", 5),
    ]


def test_secret_keys_are_known_without_value(config: RepositoryConfig) -> None:
    resolutions = resolve_key(config, "quarkus.datasource.password")
    assert {(resolution.status, resolution.value) for resolution in resolutions.values()} == {
        (ValueStatus.SECRET, None)
    }


def test_secret_shaped_values_are_omitted(config: RepositoryConfig) -> None:
    resolutions = resolve_key(config, "quarkus.datasource.jdbc.url")
    assert {resolution.status for resolution in resolutions.values()} == {ValueStatus.SECRET}


def test_placeholder_on_a_secret_variable_is_omitted(config: RepositoryConfig) -> None:
    resolutions = resolve_raw_value(config, "user:${DB_PASSWORD}")
    assert {(resolution.status, resolution.value) for resolution in resolutions.values()} == {
        (ValueStatus.SECRET, None)
    }


def test_secret_ports_carry_no_value(config: RepositoryConfig) -> None:
    ports = ports_for_key(config, "quarkus.datasource.password")
    assert [(port.value, port.environments, port.environments_unresolved) for port in ports] == [
        (None, (), ALL)
    ]

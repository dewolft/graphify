from __future__ import annotations

from pathlib import Path

import pytest

from graphify.service_ports.config.environments import (
    BASE_ENVIRONMENT,
    environment_of_values_file,
    RepositoryConfig,
    load_repository_config,
    normalize_environment,
    profile_of_application_file,
)

REPOSITORY = Path(__file__).parent / "fixtures" / "service_ports" / "config_repository"
MAX_BYTES = 1024 * 1024


def _load(root: Path, max_bytes: int) -> RepositoryConfig:
    """Every file under ``root``: the loader itself picks the configuration files and skips the rest."""
    files = [
        path.relative_to(root).as_posix() for path in sorted(root.rglob("*")) if not path.is_dir()
    ]
    return load_repository_config(root, files, max_bytes)


@pytest.mark.parametrize(
    ("name", "normalized"),
    [
        ("Prod", "prod"),
        ("pre-prod", "preprod"),
        ("pre_prod", "preprod"),
        ("pre.prod", "preprod"),
        ("DEV", "dev"),
    ],
)
def test_normalize_environment(name: str, normalized: str) -> None:
    assert normalize_environment(name) == normalized


@pytest.mark.parametrize(
    ("file_name", "environment"),
    [
        ("values.yaml", BASE_ENVIRONMENT),
        ("values.yml", BASE_ENVIRONMENT),
        ("values-prod.yaml", "prod"),
        ("values_pre-prod.yaml", "preprod"),
        ("values.Stage.yml", "stage"),
        ("values-.yaml", None),
        ("values.schema.json", None),
        ("valuesprod.yaml", None),
        ("other.yaml", None),
    ],
)
def test_environment_of_values_file(file_name: str, environment: str | None) -> None:
    assert environment_of_values_file(file_name) == environment


@pytest.mark.parametrize(
    ("file_name", "profile"),
    [
        ("application.properties", BASE_ENVIRONMENT),
        ("application.yml", BASE_ENVIRONMENT),
        ("application-dev.yaml", "dev"),
        ("application-Pre_Prod.properties", "preprod"),
        ("application-.properties", None),
        ("bootstrap.yml", None),
        ("application.json", None),
    ],
)
def test_profile_of_application_file(file_name: str, profile: str | None) -> None:
    assert profile_of_application_file(file_name) == profile


def _census() -> dict[str, tuple[int, int]]:
    config = _load(REPOSITORY, MAX_BYTES)
    return {
        environment.name: (environment.helm_files, environment.profile_files)
        for environment in config.environments
    }


def test_census_of_the_fixture() -> None:
    assert _census() == {
        "base": (1, 1),
        "dev": (1, 0),
        "local": (0, 1),
        "preprod": (1, 1),
        "prod": (1, 0),
    }


def test_census_is_sorted() -> None:
    config = _load(REPOSITORY, MAX_BYTES)
    assert [environment.name for environment in config.environments] == [
        "base",
        "dev",
        "local",
        "preprod",
        "prod",
    ]


def test_test_resources_are_ignored() -> None:
    assert "test" not in _census()


def test_files_over_the_byte_cap_are_skipped_and_counted() -> None:
    config = _load(REPOSITORY, 300)
    assert config.report.too_large == (
        "helm/orders/values.yaml",
        "src/main/resources/application.properties",
    )


def test_skipped_files_do_not_contribute() -> None:
    config = _load(REPOSITORY, 300)
    assert [environment.name for environment in config.environments] == ["dev", "preprod", "prod"]


def test_malformed_files_are_skipped_and_counted(tmp_path: Path) -> None:
    (tmp_path / "values.yaml").write_text("env:\n  - name: A\n    value: 1\n")
    (tmp_path / "values-broken.yaml").write_text("env: [\n")
    config = _load(tmp_path, MAX_BYTES)
    assert (config.report.malformed, [environment.name for environment in config.environments]) == (
        ("values-broken.yaml",),
        ["base"],
    )


def test_unsupported_profile_documents_are_counted(tmp_path: Path) -> None:
    (tmp_path / "application.yml").write_text("a: 1\n---\nspring:\n  profiles: '!prod'\nb: 2\n")
    assert _load(tmp_path, MAX_BYTES).report.unsupported_profile_documents == 1


def test_profile_keys_create_environments(tmp_path: Path) -> None:
    (tmp_path / "application.properties").write_text("a=1\n%Q_A.a=2\n%dev,test.a=3\n")
    config = _load(tmp_path, MAX_BYTES)
    assert [
        (environment.name, environment.profile_files) for environment in config.environments
    ] == [("base", 1), ("dev", 1), ("qa", 1), ("test", 1)]


def test_symbolic_links_are_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "values-leak.yaml").write_text("env:\n  - name: A\n    value: 1\n")
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "values-leak.yaml").symlink_to(outside / "values-leak.yaml")
    assert _load(repository, MAX_BYTES).environments == ()


def test_secret_values_are_never_kept() -> None:
    text = repr(_load(REPOSITORY, MAX_BYTES))
    leaked = [
        secret
        for secret in ("fake-db-password-42", "fake-properties-password-7", "fake-url-password-9")
        if secret in text
    ]
    assert leaked == []

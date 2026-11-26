"""Census of the environments of a repository and loading of its configuration, layer by layer.

Environment names come from file names and profile keys, normalized (lower case, without ``-``,
``_``, ``.``) so that Helm and application profiles meet: ``values_pre-prod.yaml``,
``application-preprod.yml`` and ``%pre_prod.key`` all belong to ``preprod``.

- Helm: ``values.yaml`` is the ``base`` environment, ``values-<x>.yaml`` / ``values_<x>.yaml`` /
  ``values.<x>.yaml`` the environment ``x``;
- profiles: ``application.properties|yml|yaml`` is ``base``, ``application-<x>.*`` is ``x``, keys
  ``%x.key`` and YAML documents activated on ``x`` belong to ``x`` whatever file they are in.

The caller passes the files of the corpus (the corpus boundary is decided once, by the caller);
among them every matching file is merged (sorted paths, YAML before properties so that properties
win, as in Spring Boot). Files under test, build-output or hidden directories are skipped, symbolic
links are not followed, files larger than ``max_config_file_bytes`` are skipped and counted,
malformed files too.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path, PurePosixPath

from graphify.service_ports.config.entries import ConfigEntry, MalformedConfig, Origin, entry
from graphify.service_ports.config.helm import helm_variables
from graphify.service_ports.config.properties import parse_properties, split_profile
from graphify.service_ports.config.yaml_config import parse_application_yaml

BASE_ENVIRONMENT = "base"
_NAME_SEPARATORS = "-_."
_VALUES_STEM = "values"
_APPLICATION_STEM = "application"
_YAML_SUFFIXES = (".yaml", ".yml")
_PROPERTIES_SUFFIX = ".properties"
_SKIPPED_DIRECTORIES = frozenset(
    {"test", "tests", "target", "build", "node_modules", "dist", "out"}
)


class EnvironmentSource(str, Enum):
    HELM = "helm"
    PROFILE = "profile"


class _FileKind(Enum):
    """Load order: YAML application files before properties (properties win)."""

    APPLICATION_YAML = 0
    APPLICATION_PROPERTIES = 1
    HELM_VALUES = 2


@dataclass(frozen=True)
class Environment:
    name: str
    helm_files: int
    profile_files: int


@dataclass(frozen=True)
class LoadReport:
    too_large: tuple[str, ...]
    malformed: tuple[str, ...]
    unsupported_profile_documents: int


@dataclass(frozen=True)
class RepositoryConfig:
    """``properties`` and ``variables`` map an environment (``base`` included) to its own layer, not
    merged.
    """

    environments: tuple[Environment, ...]
    properties: dict[str, dict[str, ConfigEntry]]
    variables: dict[str, dict[str, ConfigEntry]]
    report: LoadReport

    def environment_names(self) -> tuple[str, ...]:
        return tuple(environment.name for environment in self.environments)


def normalize_environment(name: str) -> str:
    return "".join(character for character in name.lower() if character not in _NAME_SEPARATORS)


def environment_of_values_file(file_name: str) -> str | None:
    return _environment_of(file_name, _VALUES_STEM, _YAML_SUFFIXES)


def profile_of_application_file(file_name: str) -> str | None:
    return _environment_of(file_name, _APPLICATION_STEM, (*_YAML_SUFFIXES, _PROPERTIES_SUFFIX))


def _environment_of(file_name: str, stem: str, suffixes: tuple[str, ...]) -> str | None:
    path = PurePosixPath(file_name)
    if path.suffix not in suffixes or not path.stem.startswith(stem):
        return None
    rest = path.stem[len(stem) :]
    if not rest:
        return BASE_ENVIRONMENT
    if rest[0] not in _NAME_SEPARATORS:
        return None
    return normalize_environment(rest) or None


def load_repository_config(
    root: Path, files: Iterable[str], max_config_file_bytes: int
) -> RepositoryConfig:
    """``files`` are paths relative to ``root`` (``/`` separators); the configuration files among
    them are read.
    """
    loader = _Loader(root, max_config_file_bytes)
    for kind, relative in sorted(
        _candidates(root, files), key=lambda candidate: (candidate[0].value, candidate[1])
    ):
        loader.load(kind, relative)
    return loader.result()


def is_config_file(relative: str) -> bool:
    return _kind_of(PurePosixPath(relative)) is not None and not _in_skipped_directory(relative)


def _in_skipped_directory(relative: str) -> bool:
    directories = PurePosixPath(relative).parts[:-1]
    return any(name.startswith(".") or name in _SKIPPED_DIRECTORIES for name in directories)


def _candidates(root: Path, files: Iterable[str]) -> Iterable[tuple[_FileKind, str]]:
    for relative in dict.fromkeys(files):
        kind = _kind_of(PurePosixPath(relative))
        if kind is None or _in_skipped_directory(relative) or (root / relative).is_symlink():
            continue
        yield kind, relative


def _kind_of(path: PurePosixPath) -> _FileKind | None:
    if environment_of_values_file(path.name) is not None:
        return _FileKind.HELM_VALUES
    if profile_of_application_file(path.name) is not None:
        return (
            _FileKind.APPLICATION_PROPERTIES
            if path.suffix == _PROPERTIES_SUFFIX
            else _FileKind.APPLICATION_YAML
        )
    return None


@dataclass
class _Loader:
    root: Path
    max_config_file_bytes: int
    properties: dict[str, dict[str, ConfigEntry]] = field(default_factory=dict)
    variables: dict[str, dict[str, ConfigEntry]] = field(default_factory=dict)
    sources: dict[tuple[str, EnvironmentSource], int] = field(default_factory=dict)
    too_large: list[str] = field(default_factory=list)
    malformed: list[str] = field(default_factory=list)
    unsupported_profile_documents: int = 0

    def load(self, kind: _FileKind, relative: str) -> None:
        path = self.root / relative
        if not path.is_file():
            return
        if path.stat().st_size > self.max_config_file_bytes:
            self.too_large.append(relative)
            return
        text = path.read_text(encoding="utf-8", errors="replace")
        handlers = {
            _FileKind.APPLICATION_YAML: self._application_yaml,
            _FileKind.APPLICATION_PROPERTIES: self._application_properties,
            _FileKind.HELM_VALUES: self._helm_values,
        }
        try:
            handlers[kind](relative, text)
        except MalformedConfig:
            self.malformed.append(relative)

    def _application_properties(self, relative: str, text: str) -> None:
        file_profile = profile_of_application_file(PurePosixPath(relative).name) or BASE_ENVIRONMENT
        environments: set[str] = set()
        for found in parse_properties(text):
            profiles, key = split_profile(found.key)
            for environment in _environments_of(profiles, file_profile):
                self._set_property(
                    environment, entry(key, found.value, Origin(relative, found.line))
                )
                environments.add(environment)
        self._count(environments | {file_profile}, EnvironmentSource.PROFILE)

    def _application_yaml(self, relative: str, text: str) -> None:
        file_profile = profile_of_application_file(PurePosixPath(relative).name) or BASE_ENVIRONMENT
        environments: set[str] = set()
        for document in parse_application_yaml(text):
            if document.unsupported_profile:
                self.unsupported_profile_documents += 1
                continue
            for environment in _environments_of(document.profiles, file_profile):
                for key, (value, line) in document.entries.items():
                    self._set_property(environment, entry(key, value, Origin(relative, line)))
                environments.add(environment)
        self._count(environments | {file_profile}, EnvironmentSource.PROFILE)

    def _helm_values(self, relative: str, text: str) -> None:
        environment = environment_of_values_file(PurePosixPath(relative).name) or BASE_ENVIRONMENT
        layer = self.variables.setdefault(environment, {})
        for variable in helm_variables(text, relative):
            layer[variable.name] = variable
        self._count({environment}, EnvironmentSource.HELM)

    def _set_property(self, environment: str, found: ConfigEntry) -> None:
        self.properties.setdefault(environment, {})[found.name] = found

    def _count(self, environments: set[str], source: EnvironmentSource) -> None:
        for environment in environments:
            self.sources[environment, source] = self.sources.get((environment, source), 0) + 1

    def result(self) -> RepositoryConfig:
        names = sorted({environment for environment, _source in self.sources})
        environments = tuple(
            Environment(
                name,
                self.sources.get((name, EnvironmentSource.HELM), 0),
                self.sources.get((name, EnvironmentSource.PROFILE), 0),
            )
            for name in names
        )
        report = LoadReport(
            tuple(sorted(self.too_large)),
            tuple(sorted(self.malformed)),
            self.unsupported_profile_documents,
        )
        return RepositoryConfig(environments, self.properties, self.variables, report)


def _environments_of(profiles: tuple[str, ...], file_profile: str) -> list[str]:
    if not profiles:
        return [file_profile]
    return [name for name in (normalize_environment(profile) for profile in profiles) if name]

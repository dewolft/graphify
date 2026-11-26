"""Values of configuration keys per environment, and one port per distinct value.

For an environment ``e`` the properties are those of ``base`` overlaid by the profile ``e`` (the
profile wins), the variables those of ``values.yaml`` overlaid by ``values-e`` (the environment
wins). Placeholders ``${NAME}`` and ``${NAME:default}`` (nested, several in one value) take the Helm
variable ``NAME`` of the same environment first, then the configuration key ``NAME`` (itself
resolved, cycles detected), then the default.

A value is never guessed: when a variable is missing, comes from outside the repository
(``valueFrom``), is a Helm template, or is secret, the environment is unresolved and the variable is
named. Secret values are never returned.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum

from graphify.service_ports.config.entries import (
    ConfigEntry,
    EntryKind,
    Origin,
    looks_like_secret_value,
)
from graphify.service_ports.config.environments import BASE_ENVIRONMENT, RepositoryConfig

MAX_REFERENCE_DEPTH = 32
_PLACEHOLDER_OPEN = "${"
_DEFAULT_SEPARATOR = ":"


class ValueStatus(str, Enum):
    RESOLVED = "resolved"
    SECRET = "secret"
    EXTERNAL_REFERENCE = "external_reference"
    TEMPLATED = "templated"
    CIRCULAR_REFERENCE = "circular_reference"
    REFERENCE_TOO_DEEP = "reference_too_deep"
    MISSING_VARIABLE = "missing_variable"


# When a value has several problems, the first of this order is reported.
_STATUS_PRIORITY = tuple(status for status in ValueStatus if status is not ValueStatus.RESOLVED)
_STATUS_OF_KIND = {
    EntryKind.SECRET: ValueStatus.SECRET,
    EntryKind.EXTERNAL_REFERENCE: ValueStatus.EXTERNAL_REFERENCE,
    EntryKind.TEMPLATED: ValueStatus.TEMPLATED,
}


@dataclass(frozen=True)
class EnvironmentValue:
    status: ValueStatus
    value: str | None
    variables: tuple[str, ...] = ()
    origins: tuple[Origin, ...] = ()

    def __post_init__(self) -> None:
        if (self.status is ValueStatus.RESOLVED) != (self.value is not None):
            raise ValueError("only a resolved value carries a value")


@dataclass(frozen=True)
class DistinctValue:
    """One port: a value with the environments where it holds (empty = every environment).

    ``value`` is ``None`` only for the single port of a value unresolved in every environment where
    it is set.
    """

    value: str | None
    environments: tuple[str, ...]
    environments_unresolved: tuple[str, ...]
    missing_variables: tuple[str, ...]
    origins: tuple[Origin, ...]

    def __post_init__(self) -> None:
        if self.value is None and (self.environments or not self.environments_unresolved):
            raise ValueError("a port without value has no environments and some unresolved ones")


def resolve_key(config: RepositoryConfig, key: str) -> dict[str, EnvironmentValue]:
    """Environment → value of ``key``; environments where the key is not set are left out."""
    resolutions: dict[str, EnvironmentValue] = {}
    for environment in _evaluated_environments(config):
        properties, variables = _layers(config, environment)
        found = properties.get(key)
        if found is None:
            continue
        if found.kind is not EntryKind.VALUE:
            resolutions[environment] = EnvironmentValue(
                _STATUS_OF_KIND[found.kind], None, (), (found.origin,)
            )
            continue
        resolver = _Resolver(properties, variables, origins=[found.origin])
        resolutions[environment] = resolver.resolve(found.value or "", frozenset({key}))
    return resolutions


def resolve_key_or_default(
    config: RepositoryConfig, key: str, default: str
) -> dict[str, EnvironmentValue]:
    """Like :func:`resolve_key`, with ``default`` in the environments where the key is not set (the
    way frameworks fall back to a name, e.g. SmallRye's topic = channel name).
    """
    resolutions = resolve_key(config, key)
    for environment in _evaluated_environments(config):
        resolutions.setdefault(environment, EnvironmentValue(ValueStatus.RESOLVED, default))
    return resolutions


def resolve_raw_value(config: RepositoryConfig, raw: str) -> dict[str, EnvironmentValue]:
    """Environment → value of a raw text with placeholders (e.g. an annotation argument
    ``"${topic}"``).
    """
    resolutions: dict[str, EnvironmentValue] = {}
    for environment in _evaluated_environments(config):
        properties, variables = _layers(config, environment)
        resolutions[environment] = _Resolver(properties, variables).resolve(raw, frozenset())
    return resolutions


def ports_for_key(config: RepositoryConfig, key: str) -> tuple[DistinctValue, ...]:
    return distinct_values(resolve_key(config, key), len(config.environments))


def ports_for_key_or_default(
    config: RepositoryConfig, key: str, default: str
) -> tuple[DistinctValue, ...]:
    return distinct_values(resolve_key_or_default(config, key, default), len(config.environments))


def ports_for_raw_value(config: RepositoryConfig, raw: str) -> tuple[DistinctValue, ...]:
    if _PLACEHOLDER_OPEN not in raw:
        if looks_like_secret_value(raw):
            return ()
        return (DistinctValue(raw, (), (), (), ()),)
    return distinct_values(resolve_raw_value(config, raw), len(config.environments))


def distinct_values(
    resolutions: Mapping[str, EnvironmentValue], environment_count: int
) -> tuple[DistinctValue, ...]:
    """One port per distinct resolved value. With at most one environment in the repository, the
    configuration is the same everywhere and the ports hold in every environment (``environments``
    empty).
    """
    by_value: dict[str, list[str]] = {}
    origins: dict[str | None, list[Origin]] = {}
    for environment, resolution in sorted(resolutions.items()):
        if resolution.value is not None:
            by_value.setdefault(resolution.value, []).append(environment)
        origins.setdefault(resolution.value, []).extend(resolution.origins)
    unresolved = tuple(
        sorted(
            environment
            for environment, resolution in resolutions.items()
            if resolution.value is None
        )
    )
    missing = tuple(
        sorted(
            {
                name
                for resolution in resolutions.values()
                if resolution.value is None
                for name in resolution.variables
            }
        )
    )
    everywhere = environment_count <= 1
    ports = [
        DistinctValue(
            value,
            () if everywhere else tuple(environments),
            unresolved,
            missing,
            _unique(origins[value]),
        )
        for value, environments in by_value.items()
    ]
    if not ports and unresolved:
        ports.append(DistinctValue(None, (), unresolved, missing, _unique(origins[None])))
    return tuple(sorted(ports, key=lambda port: (port.environments, port.value or "")))


def _evaluated_environments(config: RepositoryConfig) -> tuple[str, ...]:
    return config.environment_names() or (BASE_ENVIRONMENT,)


def _layers(
    config: RepositoryConfig, environment: str
) -> tuple[dict[str, ConfigEntry], dict[str, ConfigEntry]]:
    properties = dict(config.properties.get(BASE_ENVIRONMENT, {}))
    variables = dict(config.variables.get(BASE_ENVIRONMENT, {}))
    if environment != BASE_ENVIRONMENT:
        properties.update(config.properties.get(environment, {}))
        variables.update(config.variables.get(environment, {}))
    return properties, variables


def _unique(origins: list[Origin]) -> tuple[Origin, ...]:
    return tuple(dict.fromkeys(origins))


@dataclass
class _Resolver:
    properties: Mapping[str, ConfigEntry]
    variables: Mapping[str, ConfigEntry]
    origins: list[Origin] = field(default_factory=list)
    problems: dict[ValueStatus, list[str]] = field(default_factory=dict)

    def resolve(self, raw: str, active: frozenset[str]) -> EnvironmentValue:
        text = self._expand(raw, active)
        if not self.problems and looks_like_secret_value(text):
            self.problems[ValueStatus.SECRET] = []
        origins = _unique(self.origins)
        if not self.problems:
            return EnvironmentValue(ValueStatus.RESOLVED, text, (), origins)
        status = next(status for status in _STATUS_PRIORITY if status in self.problems)
        names = tuple(sorted({name for found in self.problems.values() for name in found}))
        return EnvironmentValue(status, None, names, origins)

    def _expand(self, raw: str, active: frozenset[str]) -> str:
        output: list[str] = []
        index = 0
        while True:
            start = raw.find(_PLACEHOLDER_OPEN, index)
            end = -1 if start < 0 else _closing_brace(raw, start + len(_PLACEHOLDER_OPEN))
            if end < 0:
                output.append(raw[index:])
                return "".join(output)
            output.append(raw[index:start])
            output.append(self._placeholder(raw[start + len(_PLACEHOLDER_OPEN) : end], active))
            index = end + 1

    def _placeholder(self, body: str, active: frozenset[str]) -> str:
        name, default = _split_default(body)
        found = self._lookup(name, active)
        if found is not None:
            return found
        if default is not None:
            return self._expand(default, active)
        self._problem(ValueStatus.MISSING_VARIABLE, name)
        return ""

    def _lookup(self, name: str, active: frozenset[str]) -> str | None:
        """Text of ``name`` (empty when it exists but cannot be read), or ``None`` when it does not
        exist.
        """
        variable = self.variables.get(name)
        if variable is not None:
            return self._entry_text(variable, name)
        found = self.properties.get(name)
        if found is None:
            return None
        if name in active:
            self._problem(ValueStatus.CIRCULAR_REFERENCE, name)
            return ""
        if len(active) >= MAX_REFERENCE_DEPTH:
            self._problem(ValueStatus.REFERENCE_TOO_DEEP, name)
            return ""
        text = self._entry_text(found, name)
        return text if found.kind is not EntryKind.VALUE else self._expand(text, active | {name})

    def _entry_text(self, found: ConfigEntry, name: str) -> str:
        self.origins.append(found.origin)
        if found.kind is not EntryKind.VALUE:
            self._problem(_STATUS_OF_KIND[found.kind], name)
            return ""
        return found.value or ""

    def _problem(self, status: ValueStatus, name: str) -> None:
        self.problems.setdefault(status, []).append(name)


def _closing_brace(text: str, index: int) -> int:
    depth = 1
    for position in range(index, len(text)):
        if text[position] == "{":
            depth += 1
        elif text[position] == "}":
            depth -= 1
            if depth == 0:
                return position
    return -1


def _split_default(body: str) -> tuple[str, str | None]:
    depth = 0
    for position, character in enumerate(body):
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
        elif character == _DEFAULT_SEPARATOR and depth == 0:
            return body[:position], body[position + 1 :]
    return body, None

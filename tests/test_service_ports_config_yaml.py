from __future__ import annotations

import pytest

from graphify.service_ports.config.entries import MalformedConfig
from graphify.service_ports.config.yaml_config import parse_application_yaml


def _flat(document) -> dict[str, str]:
    return {key: value for key, (value, _line) in document.entries.items()}


def test_nested_mappings_become_dotted_keys_with_lines() -> None:
    [document] = parse_application_yaml(
        "quarkus:\n  grpc:\n    clients:\n      billing:\n        host: b\n"
    )
    assert document.entries == {"quarkus.grpc.clients.billing.host": ("b", 5)}


def test_scalars_are_kept_as_written() -> None:
    [document] = parse_application_yaml(
        "enabled: true\nport: 8080\nempty: ~\nmissing:\ntext: '${X}'\n"
    )
    assert _flat(document) == {
        "enabled": "true",
        "port": "8080",
        "empty": "",
        "missing": "",
        "text": "${X}",
    }


def test_lists_use_indexes() -> None:
    [document] = parse_application_yaml("servers:\n  - a\n  - b\nnested:\n  - name: x\n")
    assert _flat(document) == {"servers[0]": "a", "servers[1]": "b", "nested[0].name": "x"}


def test_merge_keys_are_flattened_in_place() -> None:
    text = "defaults: &defaults\n  timeout: 5\nclient:\n  <<: *defaults\n  host: h\n"
    [document] = parse_application_yaml(text)
    assert _flat(document)["client.timeout"] == "5"


def test_document_without_activation_is_base() -> None:
    [document] = parse_application_yaml("a: 1\n")
    assert document.profiles == ()


@pytest.mark.parametrize(
    ("activation", "profiles"),
    [
        ("spring:\n  config:\n    activate:\n      on-profile: dev\n", ("dev",)),
        ("spring:\n  config:\n    activate:\n      on-profile: dev, test\n", ("dev", "test")),
        (
            "spring:\n  config:\n    activate:\n      on-profile:\n        - dev\n        - test\n",
            ("dev", "test"),
        ),
        ("spring:\n  profiles: prod\n", ("prod",)),
    ],
)
def test_spring_profile_documents(activation: str, profiles: tuple[str, ...]) -> None:
    documents = parse_application_yaml(f"a: 1\n---\n{activation}b: 2\n")
    assert [(document.profiles, _flat(document)) for document in documents] == [
        ((), {"a": "1"}),
        (profiles, {"b": "2"}),
    ]


def test_profile_expressions_are_not_supported_and_counted() -> None:
    text = "a: 1\n---\nspring:\n  config:\n    activate:\n      on-profile: '!prod'\nb: 2\n"
    documents = parse_application_yaml(text)
    assert [document.unsupported_profile for document in documents] == [False, True]


def test_unsupported_document_has_no_entries() -> None:
    text = "spring:\n  config:\n    activate:\n      on-profile: 'dev & cloud'\nb: 2\n"
    [document] = parse_application_yaml(text)
    assert document.entries == {}


def test_spring_profiles_active_is_an_ordinary_key() -> None:
    [document] = parse_application_yaml("spring:\n  profiles:\n    active: dev\n")
    assert (document.profiles, _flat(document)) == ((), {"spring.profiles.active": "dev"})


def test_quarkus_profile_sections() -> None:
    documents = parse_application_yaml('a: 1\n"%dev":\n  a: 2\n  quarkus:\n    port: 1\n')
    assert [(document.profiles, _flat(document)) for document in documents] == [
        ((), {"a": "1"}),
        (("dev",), {"a": "2", "quarkus.port": "1"}),
    ]


def test_malformed_yaml_raises() -> None:
    with pytest.raises(MalformedConfig):
        parse_application_yaml("a: [1, 2\n")


def test_alias_expansion_is_bounded() -> None:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [
        f"a{index}: &a{index} [{', '.join(f'*a{index - 1}' for _ in range(10))}]"
        for index in range(1, 7)
    ]
    with pytest.raises(MalformedConfig):
        parse_application_yaml("\n".join(lines) + "\n")

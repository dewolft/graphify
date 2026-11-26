from __future__ import annotations

import pytest

from graphify.service_ports.config.entries import EntryKind, MalformedConfig
from graphify.service_ports.config.helm import helm_variables

VALUES_FILE = "helm/orders/values.yaml"


def _variables(text: str) -> dict[str, tuple[EntryKind, str | None]]:
    return {entry.name: (entry.kind, entry.value) for entry in helm_variables(text, VALUES_FILE)}


def test_variables_under_env() -> None:
    text = "env:\n  - name: A\n    value: one\n  - name: B\n    value: 2\n"
    assert _variables(text) == {"A": (EntryKind.VALUE, "one"), "B": (EntryKind.VALUE, "2")}


def test_variables_from_any_list_at_any_depth() -> None:
    text = "app:\n  containers:\n    - image: x\n      settings:\n        - name: A\n          value: deep\n"
    assert _variables(text) == {"A": (EntryKind.VALUE, "deep")}


def test_variable_lines_and_file() -> None:
    [entry] = helm_variables("env:\n  - name: A\n    value: one\n", VALUES_FILE)
    assert (entry.origin.file, entry.origin.line) == (VALUES_FILE, 2)


def test_value_from_is_an_external_reference_never_read() -> None:
    text = "env:\n  - name: HOST\n    valueFrom:\n      secretKeyRef:\n        name: s\n        key: k\n"
    assert _variables(text) == {"HOST": (EntryKind.EXTERNAL_REFERENCE, None)}


def test_secret_variables_are_present_without_value() -> None:
    entries = helm_variables("env:\n  - name: DB_PASSWORD\n    value: hunter2-fake\n", VALUES_FILE)
    assert [(entry.name, entry.kind, entry.value) for entry in entries] == [
        ("DB_PASSWORD", EntryKind.SECRET, None)
    ]


def test_secret_variable_value_never_kept() -> None:
    entries = helm_variables("env:\n  - name: API_TOKEN\n    value: hunter2-fake\n", VALUES_FILE)
    assert "hunter2-fake" not in repr(entries)


def test_secret_shaped_value_is_omitted() -> None:
    text = "env:\n  - name: JDBC\n    value: jdbc:postgresql://db/x?password=hunter2-fake\n"
    assert _variables(text) == {"JDBC": (EntryKind.SECRET, None)}


def test_templated_values_are_marked() -> None:
    assert _variables("env:\n  - name: A\n    value: '{{ .Values.a }}'\n") == {
        "A": (EntryKind.TEMPLATED, None)
    }


def test_lists_that_are_not_variables_are_ignored() -> None:
    assert _variables("ports:\n  - name: http\n    containerPort: 80\n") == {}


def test_mixed_lists_are_not_variables() -> None:
    assert _variables("items:\n  - name: A\n    value: 1\n  - plain\n") == {}


def test_empty_value_is_an_empty_string() -> None:
    assert _variables("env:\n  - name: A\n    value:\n") == {"A": (EntryKind.VALUE, "")}


def test_malformed_values_raise() -> None:
    with pytest.raises(MalformedConfig):
        helm_variables("env: [\n", VALUES_FILE)

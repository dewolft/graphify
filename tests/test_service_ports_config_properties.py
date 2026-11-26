from __future__ import annotations

import pytest

from graphify.service_ports.config.properties import parse_properties, split_profile


def _values(text: str) -> dict[str, str]:
    return {entry.key: entry.value for entry in parse_properties(text)}


@pytest.mark.parametrize(
    ("line", "key", "value"),
    [
        ("a=1", "a", "1"),
        ("b:2", "b", "2"),
        ("c 3", "c", "3"),
        ("d = 4", "d", "4"),
        ("e\t:\t5", "e", "5"),
        ("f", "f", ""),
        ("g=x#y", "g", "x#y"),
        ("h = =value", "h", "=value"),
        ("  indented=yes", "indented", "yes"),
    ],
)
def test_separators(line: str, key: str, value: str) -> None:
    assert _values(line) == {key: value}


def test_comments_and_blank_lines_are_skipped() -> None:
    text = "# comment\n! another\n\n   \n   # indented comment\nkey=value\n"
    assert _values(text) == {"key": "value"}


def test_continuation_lines_join_and_drop_leading_whitespace() -> None:
    entries = parse_properties("first=1\nlist=one, \\\n     two, \\\n     three\nlast=3\n")
    assert [(entry.key, entry.value, entry.line) for entry in entries] == [
        ("first", "1", 1),
        ("list", "one, two, three", 2),
        ("last", "3", 5),
    ]


def test_even_backslashes_do_not_continue() -> None:
    assert _values("path=c:\\\\temp\\\\\nnext=1") == {"path": "c:\\temp\\", "next": "1"}


def test_comment_marker_inside_continuation_is_value() -> None:
    assert _values("key=a \\\n  # not a comment") == {"key": "a # not a comment"}


@pytest.mark.parametrize(
    ("text", "key", "value"),
    [
        ("key\\ with\\ spaces=v", "key with spaces", "v"),
        ("k\\:x=1", "k:x", "1"),
        ("k\\=x=1", "k=x", "1"),
        ("u=\\u0041\\tB", "u", "A\tB"),
        ("n=line\\nbreak", "n", "line\nbreak"),
        ("other=\\q", "other", "q"),
    ],
)
def test_escapes(text: str, key: str, value: str) -> None:
    assert _values(text) == {key: value}


def test_invalid_unicode_escape_is_kept_literally() -> None:
    assert _values("bad=\\u00zz") == {"bad": "u00zz"}


def test_trailing_backslash_at_end_of_file() -> None:
    assert _values("key=value\\") == {"key": "value"}


@pytest.mark.parametrize(
    ("key", "profiles", "rest"),
    [
        ("%dev.a.b", ("dev",), "a.b"),
        ("%dev,test.x", ("dev", "test"), "x"),
        ("a.b", (), "a.b"),
        ("%nodot", (), "%nodot"),
        ("%.x", (), "%.x"),
    ],
)
def test_split_profile(key: str, profiles: tuple[str, ...], rest: str) -> None:
    assert split_profile(key) == (profiles, rest)

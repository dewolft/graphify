"""``application*.properties`` read character by character, with the rules of
``java.util.Properties``.

Logical lines join physical lines ending with an odd number of backslashes (leading whitespace of
the next line dropped); lines starting with ``#`` or ``!`` are comments; the key ends at the first
unescaped ``=``, ``:`` or whitespace; escapes ``\\t \\n \\r \\f \\uXXXX`` are decoded and any other
escaped character stands for itself. Trailing whitespace of a value is dropped, as Spring and
Quarkus do. Profile keys ``%dev.key`` (and ``%dev,test.key``) are split by :func:`split_profile`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

_WHITESPACE = " \t\f"
_SEPARATORS = "=:"
_COMMENT_MARKERS = "#!"
_ESCAPE = "\\"
_PROFILE_MARKER = "%"
_PROFILE_SEPARATOR = ","
_UNICODE_MARKER = "u"
_UNICODE_DIGITS = 4
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_CONTROL_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}


@dataclass(frozen=True)
class PropertyEntry:
    key: str
    value: str
    line: int


def parse_properties(text: str) -> list[PropertyEntry]:
    """Entries in file order; a repeated key appears twice (the later one wins when the caller
    builds a map).
    """
    return [_entry(logical, line) for line, logical in _logical_lines(text)]


def split_profile(key: str) -> tuple[tuple[str, ...], str]:
    """``%dev,test.a.b`` → ``(("dev", "test"), "a.b")``; a key without a profile → ``((), key)``."""
    if not key.startswith(_PROFILE_MARKER):
        return (), key
    dot = key.find(".")
    if dot <= 1:
        return (), key
    profiles = tuple(name.strip() for name in key[1:dot].split(_PROFILE_SEPARATOR) if name.strip())
    return (profiles, key[dot + 1 :]) if profiles else ((), key)


def _logical_lines(text: str) -> Iterator[tuple[int, str]]:
    pieces: list[str] = []
    start = 0
    for number, physical in enumerate(text.splitlines(), start=1):
        line = physical.lstrip(_WHITESPACE)
        if not pieces:
            if not line or line[0] in _COMMENT_MARKERS:
                continue
            start = number
        if _ends_with_continuation(line):
            pieces.append(line[:-1])
            continue
        pieces.append(line)
        yield start, "".join(pieces)
        pieces.clear()
    if pieces:
        yield start, "".join(pieces)


def _ends_with_continuation(line: str) -> bool:
    backslashes = len(line) - len(line.rstrip(_ESCAPE))
    return backslashes % 2 == 1


def _entry(logical: str, line: int) -> PropertyEntry:
    index = 0
    while index < len(logical):
        character = logical[index]
        if character == _ESCAPE:
            index += 2
            continue
        if character in _SEPARATORS or character in _WHITESPACE:
            break
        index += 1
    rest = logical[index:].lstrip(_WHITESPACE)
    if rest[:1] and rest[0] in _SEPARATORS:
        rest = rest[1:].lstrip(_WHITESPACE)
    return PropertyEntry(_unescape(logical[:index]), _unescape(rest.rstrip(_WHITESPACE)), line)


def _unescape(text: str) -> str:
    output: list[str] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character != _ESCAPE:
            output.append(character)
            index += 1
            continue
        if index + 1 >= len(text):
            break
        decoded, consumed = _escape_at(text, index + 1)
        output.append(decoded)
        index += 1 + consumed
    return "".join(output)


def _escape_at(text: str, index: int) -> tuple[str, int]:
    """The character an escape stands for and how many characters after the backslash it uses."""
    character = text[index]
    if character == _UNICODE_MARKER:
        digits = text[index + 1 : index + 1 + _UNICODE_DIGITS]
        if len(digits) == _UNICODE_DIGITS and all(digit in _HEX_DIGITS for digit in digits):
            return chr(int(digits, 16)), 1 + _UNICODE_DIGITS
    return _CONTROL_ESCAPES.get(character, character), 1

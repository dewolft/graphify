"""Configuration entries shared by the parsers, and the rules that keep secrets out of them.

A secret is recognised by the name of its key (the last word is ``password``, ``secret``, ``token``,
``key``, ``credentials`` …) or by the shape of its value (``password=`` inside a URL, user and
password before ``@``, a PEM block, a JWT, a bearer header). Its value is never stored: the entry
records that the key exists, nothing more.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

_SECRET_LAST_WORDS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "secrets",
        "token",
        "tokens",
        "key",
        "apikey",
        "credential",
        "credentials",
        "privatekey",
        "secretkey",
        "accesskey",
    }
)
_SECRET_ASSIGNMENTS = ("password=", "passwd=", "pwd=", "secret=", "token=", "apikey=", "api_key=")
_SECRET_MARKERS = ("-----begin", "bearer ", "basic ")
_WORD_SEPARATORS = frozenset("._-[]/: ")
_JWT_PREFIX = "eyj"
_JWT_DOTS = 2
_SCHEME_SEPARATOR = "://"


class MalformedConfig(ValueError):
    """A configuration file that cannot be parsed; the caller skips it and counts it."""


class EntryKind(str, Enum):
    VALUE = "value"
    SECRET = "secret"
    EXTERNAL_REFERENCE = "external_reference"
    TEMPLATED = "templated"


@dataclass(frozen=True, order=True)
class Origin:
    file: str
    line: int


@dataclass(frozen=True)
class ConfigEntry:
    """A key or variable as found in one file; ``value`` is set only for :attr:`EntryKind.VALUE`."""

    name: str
    kind: EntryKind
    value: str | None
    origin: Origin

    def __post_init__(self) -> None:
        if (self.kind is EntryKind.VALUE) != (self.value is not None):
            raise ValueError("only a plain value entry carries a value")


def entry(name: str, value: str, origin: Origin) -> ConfigEntry:
    """Entry for a value read from a file, with the value dropped when the key or the value looks
    secret.
    """
    if is_secret_key(name) or looks_like_secret_value(value):
        return ConfigEntry(name, EntryKind.SECRET, None, origin)
    return ConfigEntry(name, EntryKind.VALUE, value, origin)


def key_words(name: str) -> list[str]:
    """``quarkus.datasource.apiKey`` → ``["quarkus", "datasource", "api", "key"]``."""
    words: list[str] = []
    current: list[str] = []
    for index, character in enumerate(name):
        if character in _WORD_SEPARATORS:
            _close_word(words, current)
            continue
        if character.isupper() and current and not name[index - 1].isupper():
            _close_word(words, current)
        current.append(character.lower())
    _close_word(words, current)
    return words


def _close_word(words: list[str], current: list[str]) -> None:
    if current:
        words.append("".join(current))
        current.clear()


def is_secret_key(name: str) -> bool:
    words = key_words(name)
    return bool(words) and words[-1] in _SECRET_LAST_WORDS


def looks_like_secret_value(value: str) -> bool:
    lowered = value.lower()
    if any(marker in lowered for marker in _SECRET_ASSIGNMENTS + _SECRET_MARKERS):
        return True
    if lowered.startswith(_JWT_PREFIX) and lowered.count(".") >= _JWT_DOTS:
        return True
    return _has_password_in_url(value)


def _has_password_in_url(value: str) -> bool:
    start = value.find(_SCHEME_SEPARATOR)
    if start < 0:
        return False
    authority = value[start + len(_SCHEME_SEPARATOR) :].split("/", 1)[0]
    user_information, at, _host = authority.rpartition("@")
    return bool(at) and ":" in user_information

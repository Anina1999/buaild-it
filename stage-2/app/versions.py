"""Versions of the four ecosystems (spec stage 2, "Versions"): what is a version, and the key
it sorts by. Two versions are the same version exactly when their keys are equal; keys are
compared only within one ecosystem.
"""
from __future__ import annotations

import functools
import re

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
LONGEST = 64                                       # characters of a version
NUMBER = r"(?:0|[1-9][0-9]{0,8})"                  # spec: a number

PLAIN = re.compile(rf"({NUMBER})\.({NUMBER})\.({NUMBER})")
IDENTIFIERS = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
WREN = re.compile(rf"({NUMBER})\.({NUMBER})\.({NUMBER})(?:-({IDENTIFIERS}))?(?:\+{IDENTIFIERS})?")
HERON = re.compile(rf"(?:({NUMBER})!)?({NUMBER}(?:\.{NUMBER}){{0,4}})"
                   rf"(?:(a|b|rc)({NUMBER})|\.(post|dev)({NUMBER}))?")
CRANE = re.compile(rf"(?:({NUMBER}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
DIGITS = re.compile(r"[0-9]+")
RUNS = re.compile(r"([^0-9]*)([0-9]*)")
SUFFIX = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}   # heron, oldest first


def _plain(text: str):
    found = PLAIN.fullmatch(text)
    return tuple(int(n) for n in found.groups()) if found else None


def _wren(text: str):
    """Core; then 1 for no pre-release (newer) or 0; then the identifiers, a numeric one as
    (1, number) and an alphanumeric one as (0, text), so numeric is newer."""
    found = WREN.fullmatch(text)
    if not found:
        return None
    core = tuple(int(n) for n in found.groups()[:3])
    if found[4] is None:
        return core, 1, ()
    identifiers = []
    for identifier in found[4].split("."):
        if identifier.isdigit():
            if not re.fullmatch(NUMBER, identifier):
                return None
            identifiers.append((1, int(identifier)))
        else:
            identifiers.append((0, identifier))
    return core, 0, tuple(identifiers)


def _heron(text: str):
    """Epoch; release without trailing zeros (the shorter is followed by zeros); suffix
    rank; suffix number."""
    found = HERON.fullmatch(text)
    if not found:
        return None
    epoch, release, letters, letters_n, dotted, dotted_n = found.groups()
    numbers = [int(n) for n in release.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    kind, number = (letters, letters_n) if letters else (dotted, dotted_n)
    return int(epoch or 0), tuple(numbers), SUFFIX[kind], int(number or 0)


def _weight(char: str) -> int:
    """crane: `~` < end of a run (0) < letters < `.` < `+`."""
    if char == "~":
        return -1
    if char == ".":
        return 1000
    if char == "+":
        return 1001
    return ord(char)


def _part(text: str) -> tuple:
    """A crane part as its runs: (non-digit run as weights ending in the end-of-run 0,
    digit run as a number), then an end that compares as an empty run and 0."""
    runs = [(tuple(map(_weight, letters)) + (0,), int(digits or 0))
            for letters, digits in RUNS.findall(text) if letters or digits]
    return tuple(runs) + (((0,), 0),)


def _crane(text: str):
    found = CRANE.fullmatch(text)
    if not found or any(len(run) > 9 for run in DIGITS.findall(text)):
        return None
    epoch, upstream, revision = found.groups()
    return int(epoch or 0), _part(upstream), _part(revision or "0")


PARSERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


def key(ecosystem: str, text) -> tuple | None:
    """The key version `text` of `ecosystem` sorts by, or None when it is not one. Anything
    but a string is not a version; it is checked before the cache, which hashes its
    arguments (a list or an object from a request body cannot be hashed)."""
    if not isinstance(text, str) or not text.isascii() or len(text) > LONGEST:
        return None
    return _key(ecosystem, text)


@functools.lru_cache(maxsize=65536)
def _key(ecosystem: str, text: str) -> tuple | None:
    return PARSERS[ecosystem](text)

"""Request validation (spec §3, §4, §5–§10, §12): every check here is stateless.

A failed check raises `Invalid`, which the pipeline answers as `422 validation_failed`.
Validators return plain Python values; they never read or change service state.
"""
from __future__ import annotations

import json
import re

from . import versions

PACKAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
IDENT = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
KEY_MAX = 200


class Invalid(Exception):
    """A request that is malformed, misses a field, has a wrong type or an out-of-range
    value, or names a field it should not."""


# --- JSON --------------------------------------------------------------------------------

def _no_duplicates(pairs):
    seen = {}
    for name, value in pairs:
        if name in seen:
            raise Invalid(f"field {name!r} given twice")
        seen[name] = value
    return seen


def _no_constant(name):
    raise Invalid(f"{name} is not JSON")


def parse_json(raw: bytes):
    """The JSON value of a request body. Anything the parser cannot take is `Invalid`,
    including nesting deep enough to exhaust the interpreter's recursion."""
    try:
        text = raw.decode("utf-8")
        return json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except Invalid:
        raise
    except (ValueError, RecursionError, UnicodeDecodeError, MemoryError) as error:
        raise Invalid(f"body is not JSON: {type(error).__name__}") from None


# --- primitives --------------------------------------------------------------------------

def obj(value, required: tuple, optional: tuple = (), what: str = "body") -> dict:
    """`value` as an object holding every `required` field, maybe `optional` ones, and
    nothing else."""
    if not isinstance(value, dict):
        raise Invalid(f"{what} must be an object")
    if all(n in value for n in required) and all(n in required or n in optional for n in value):
        return value
    names = set(value)
    missing = [n for n in required if n not in names]
    if missing:
        raise Invalid(f"{what} misses {missing[0]!r}")
    extra = sorted(names - set(required) - set(optional))
    if extra:
        raise Invalid(f"{what} has a field not named for it: {extra[0]!r}")
    return value


def integer(value, low: int | None, high: int | None, what: str) -> int:
    """An integer (not a bool, not a float) within [low, high]."""
    if type(value) is not int:  # pylint: disable=unidiomatic-typecheck  # bool is an int subclass
        raise Invalid(f"{what} must be an integer")
    if (low is not None and value < low) or (high is not None and value > high):
        raise Invalid(f"{what} is out of range")
    return value


def day(value) -> int:
    """A day: an integer 0 or more (spec §3)."""
    return integer(value, 0, None, "day")


def text(value, what: str) -> str:
    """A non-empty string."""
    if not isinstance(value, str) or not value:
        raise Invalid(f"{what} must be a non-empty string")
    return value


def ident(value, what: str) -> str:
    """An id (spec §3, Names)."""
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise Invalid(f"{what} is not an id")
    return value


def package(value) -> str:
    """A package name (spec §3, Names)."""
    if not isinstance(value, str) or not PACKAGE.fullmatch(value):
        raise Invalid("package is not a package name")
    return value


def ecosystem(body: dict) -> str:
    """A body's `ecosystem`: absent means `plain`; anything but the four names is invalid
    (spec stage 2, Ecosystems)."""
    if "ecosystem" not in body:
        return "plain"
    if not isinstance(body["ecosystem"], str) or body["ecosystem"] not in versions.ECOSYSTEMS:
        raise Invalid("ecosystem is not one of plain, wren, heron, crane")
    return body["ecosystem"]


def version(value, kind: str, what: str = "version") -> tuple:
    """A version of ecosystem `kind` (spec stage 2, Versions), as its key."""
    found = versions.key(kind, value)
    if found is None:
        raise Invalid(f"{what} is not a {kind} version")
    return found


def windows(value) -> list[int]:
    """A non-empty list of distinct integers 0..6 (spec §4)."""
    if not isinstance(value, list) or not value:
        raise Invalid("windows must be a non-empty list")
    for one in value:
        integer(one, 0, 6, "a window")
    if len(set(value)) != len(value):
        raise Invalid("windows must be distinct")
    return value


def criticality(value) -> int:
    """An integer 1..5 (spec §4)."""
    return integer(value, 1, 5, "criticality")


def idempotency_key(values: list[str]) -> str:
    """The one `Idempotency-Key` header of 1 to 200 characters (spec §12)."""
    if len(values) != 1:
        raise Invalid("Idempotency-Key is required, once")
    if not 1 <= len(values[0]) <= KEY_MAX:
        raise Invalid("Idempotency-Key must be 1 to 200 characters")
    return values[0]


# --- request bodies ----------------------------------------------------------------------

def reset_body(body) -> dict:
    """`POST /_test/reset` (spec §4)."""
    obj(body, ("teams", "deployments", "feed_token", "scanner_token", "ops_token"))
    if not isinstance(body["teams"], list) or not isinstance(body["deployments"], list):
        raise Invalid("teams and deployments must be lists")
    tokens = [text(body[f"{r}_token"], f"{r}_token") for r in ("feed", "scanner", "ops")]
    teams = set()
    for team in body["teams"]:
        obj(team, ("team_id", "token"), what="a team")
        teams.add(ident(team["team_id"], "team_id"))
        tokens.append(text(team["token"], "a team's token"))
    if len(teams) != len(body["teams"]):
        raise Invalid("team ids must be unique")
    if len(set(tokens)) != len(tokens):
        raise Invalid("tokens must be unique")
    seen = set()
    for row in body["deployments"]:
        obj(row, ("deployment_id", "team_id", "criticality", "windows"), what="a deployment")
        seen.add(ident(row["deployment_id"], "deployment_id"))
        if ident(row["team_id"], "team_id") not in teams:
            raise Invalid("a deployment's team_id is not a listed team")
        criticality(row["criticality"])
        windows(row["windows"])
    if len(seen) != len(body["deployments"]):
        raise Invalid("deployment ids must be unique")
    return body


def token_body(body) -> dict:
    """`POST /tokens` (spec §5): exactly one of `role` (feed or scanner) and `team_id`."""
    if not isinstance(body, dict):
        raise Invalid("body must be an object")
    if ("role" in body) == ("team_id" in body):
        raise Invalid("name exactly one of role and team_id")
    if "role" in body:
        obj(body, ("role", "token", "day"))
        if body["role"] not in ("feed", "scanner"):
            raise Invalid("role must be feed or scanner")
    else:
        obj(body, ("team_id", "token", "day"))
        ident(body["team_id"], "team_id")
    text(body["token"], "token")
    day(body["day"])
    return body


def release_body(body) -> dict:
    """`POST /releases` (spec §6, stage 2, stage 3 Requirements)."""
    obj(body, ("package", "version", "day"), ("ecosystem", "requires"))
    kind = ecosystem(body)
    package(body["package"])
    version(body["version"], kind)
    day(body["day"])
    if "requires" in body:
        requires(body["requires"], kind, body["package"])
    return body


def requires(value, kind: str, own: str) -> None:
    """Up to 10 requirements, each naming another package of ecosystem `kind`, once, and a
    range of its versions (stage 3)."""
    if not isinstance(value, list) or len(value) > 10:
        raise Invalid("requires must be a list of at most 10 requirements")
    named = set()
    for entry in value:
        obj(entry, ("package", "range"), what="a requirement")
        name = package(entry["package"])
        if name == own:
            raise Invalid("a release cannot require its own package")
        if name in named:
            raise Invalid("a requirement names a package twice")
        named.add(name)
        ranges([entry["range"]], kind)


def yank_body(body) -> dict:
    """`POST /yanks` (spec stage 2, Yanked releases)."""
    obj(body, ("package", "version", "day"), ("ecosystem",))
    package(body["package"])
    version(body["version"], ecosystem(body))
    day(body["day"])
    return body


def freeze_body(body) -> dict:
    """`POST /freezes` (spec stage 2, Freezes): `from` at least `day`, `until` at least
    `from`."""
    obj(body, ("deployment_id", "from", "until", "day"))
    ident(body["deployment_id"], "deployment_id")
    day(body["day"])
    integer(body["from"], body["day"], None, "from")
    integer(body["until"], body["from"], None, "until")
    return body


def ranges(value, kind: str) -> list[tuple]:
    """1 to 10 ranges (spec §3, §7) in ecosystem `kind`, as (introduced, fixed) keys or
    None."""
    if not isinstance(value, list) or not 1 <= len(value) <= 10:
        raise Invalid("ranges must hold 1 to 10 ranges")
    parsed = []
    for one in value:
        obj(one, ("introduced", "fixed"), what="a range")
        low = None if one["introduced"] is None else version(one["introduced"], kind, "introduced")
        high = None if one["fixed"] is None else version(one["fixed"], kind, "fixed")
        if low is not None and high is not None and not low < high:
            raise Invalid("introduced must be older than fixed")
        parsed.append((low, high))
    return parsed


def advisory_body(body) -> dict:
    """`POST /advisories` (spec §7, stage 2)."""
    obj(body, ("advisory_id", "package", "ranges", "severity", "likelihood", "day"),
        ("ecosystem",))
    ident(body["advisory_id"], "advisory_id")
    package(body["package"])
    ranges(body["ranges"], ecosystem(body))
    integer(body["severity"], 0, 100, "severity")
    integer(body["likelihood"], 0, 1000, "likelihood")
    day(body["day"])
    return body


def day_body(body) -> dict:
    """A body of `day` only: `POST /advisories/{id}/withdrawal` (stage 4)."""
    obj(body, ("day",))
    day(body["day"])
    return body


def exploit_body(body) -> dict:
    """`POST /advisories/{id}/exploited` (spec §7); `since` (stage 4) a day from 0 to the
    flag's `day`."""
    obj(body, ("day",), ("since",))
    day(body["day"])
    if "since" in body:
        integer(body["since"], 0, body["day"], "since")
    return body


def amendment_body(body, kind: str) -> dict:
    """`POST /advisories/{id}/amendments` (stage 4): `day` and at least one of `ranges`
    (in the advisory's ecosystem `kind`) and `severity`, each as in §7."""
    obj(body, ("day",), ("ranges", "severity"))
    day(body["day"])
    if "ranges" not in body and "severity" not in body:
        raise Invalid("an amendment needs ranges or severity")
    if "ranges" in body:
        ranges(body["ranges"], kind)
    if "severity" in body:
        integer(body["severity"], 0, 100, "severity")
    return body


def acceptance_body(body) -> dict:
    """`POST /acceptances` (stage 4): `until` a day, at least `day`."""
    obj(body, ("deployment_id", "advisory_id", "until", "day"))
    ident(body["deployment_id"], "deployment_id")
    ident(body["advisory_id"], "advisory_id")
    day(body["day"])
    integer(body["until"], body["day"], None, "until")
    return body


def scan_body(body) -> dict:
    """`POST /deployments/{id}/scans` (spec §8)."""
    obj(body, ("day", "packages"))
    day(body["day"])
    if not isinstance(body["packages"], list):
        raise Invalid("packages must be a list")
    names = set()
    for entry in body["packages"]:
        obj(entry, ("package", "version"), ("ecosystem",), what="a scanned package")
        kind = ecosystem(entry)
        names.add((kind, package(entry["package"])))
        version(entry["version"], kind)
    if len(names) != len(body["packages"]):
        raise Invalid("a package is listed twice")
    return body


def change_body(body) -> dict:
    """`POST /deployments/{id}/changes` (spec §8)."""
    obj(body, ("day",), ("criticality", "windows"))
    day(body["day"])
    if "criticality" not in body and "windows" not in body:
        raise Invalid("a change needs criticality or windows")
    if "criticality" in body:
        criticality(body["criticality"])
    if "windows" in body:
        windows(body["windows"])
    return body


def plan_body(body) -> dict:
    """`POST /plans` (spec §10)."""
    obj(body, ("day", "slots"))
    day(body["day"])
    integer(body["slots"], 0, 1000, "slots")
    return body


# --- query -------------------------------------------------------------------------------

def exposure_query(query: dict[str, list[str]]) -> tuple[int, tuple[str, str] | None, str | None]:
    """`GET /exposures`'s `limit`, `after` (spec §9) and `ecosystem` (stage 2).
    `deployment_id` is checked as an id of the path, before this."""
    for name in ("limit", "after", "deployment_id", "ecosystem", "as_of", "known"):
        if len(query.get(name, ())) > 1:
            raise Invalid(f"{name} given twice")
    limit = 100
    if "limit" in query:
        raw = query["limit"][0]
        if not raw.isascii() or not raw.isdigit() or len(raw) > 9:
            raise Invalid("limit must be 1 to 500")
        limit = integer(int(raw), 1, 500, "limit")
    after = None
    if "after" in query:
        parts = query["after"][0].split("/")
        if len(parts) != 2 or not all(IDENT.fullmatch(p) for p in parts):
            raise Invalid("after must be two ids joined by /")
        after = (parts[0], parts[1])
    kind = query["ecosystem"][0] if "ecosystem" in query else None
    if kind is not None and kind not in versions.ECOSYSTEMS:
        raise Invalid("ecosystem is not one of plain, wren, heron, crane")
    return limit, after, kind


def as_of(query: dict[str, list[str]], name: str = "as_of") -> int | None:
    """The `as_of` query parameter (stage 3), or `known` (stage 4): a day written as
    digits, given once, or None. Its bounds (the highest accepted day, the floor of a
    takeover) are the state's."""
    given = query.get(name)
    if given is None:
        return None
    if len(given) != 1 or not given[0].isascii() or not given[0].isdigit() or len(given[0]) > 9:
        raise Invalid(f"{name} must be a day")
    return int(given[0])

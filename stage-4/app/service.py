"""The service without sockets: `App.handle(method, target, headers, body)` answers one
request (spec §4–§13, stages 2, 3 and 4).

Every request runs under one lock. A request is checked in the order of spec §4: the
token, what the caller may do, the ids in the path, the body, a repeated key, `stale_time`,
then the state the request needs. Every response from the repeated-key check on is stored
under the caller's key and written to the log. The fsync happens after the lock is let go
(group commit, `store.Log.wait`), and no response is sent before every record written up
to the moment it was made is durable: an answer never rests on a change a kill could undo.
"""
from __future__ import annotations

import functools
import gc
import hashlib
import json
import os
import pathlib
import sys
import threading
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, unquote

from . import planner, snapshot, validate
from .state import LATE, Refusal, State
from .store import Log
from .validate import Invalid

FORMAT = "exposure-state/4"
EARLIER = ("exposure-state/1", "exposure-state/2", "exposure-state/3")   # takeovers
OWN_TEXT = "exposure-state/3"               # from stage 3 on, records are their log text
FLOOR = '{"floor":'                         # the log record of a takeover's first readable day
# The state lives as long as the process; the collector is told so (`gc.freeze`) after a
# rebuild and every SETTLED records, so a full collection never walks it mid-request.
SETTLED = 2000
ID = object()          # a path segment that is an id
JSON, HTML = "application/json", "text/html; charset=utf-8"
DASHBOARD = (pathlib.Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8")


def dumps(value) -> str:
    """A response body."""
    return json.dumps(value, separators=(",", ":"))


def canon(value) -> str:
    """The one spelling of a JSON value: what the log, the export and key matching use."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def error(status: int, code: str, message: str) -> tuple[int, str]:
    """An error response (spec §4)."""
    return status, dumps({"error": {"code": code, "message": message}})


class ReplayError(Exception):
    """A logged or imported record that does not replay to its own response."""


@dataclass(frozen=True)
class Route:
    """One endpoint: who may call it, what its path holds, how its body is checked."""
    method: str
    shape: tuple
    callers: tuple
    status: int = 200
    body: Callable | None = None        # the body validator of a keyed POST


ROUTES = {
    "tokens": Route("POST", ("tokens",), ("ops",), 200, validate.token_body),
    "release": Route("POST", ("releases",), ("feed",), 201, validate.release_body),
    "advise": Route("POST", ("advisories",), ("feed",), 201, validate.advisory_body),
    "exploit": Route("POST", ("advisories", ID, "exploited"), ("feed",), 200, validate.exploit_body),
    "amend": Route("POST", ("advisories", ID, "amendments"), ("feed",), 200, validate.amendment_body),
    "withdraw": Route("POST", ("advisories", ID, "withdrawal"), ("feed",), 200, validate.day_body),
    "advisory": Route("GET", ("advisories", ID), ("ops",)),
    "scan": Route("POST", ("deployments", ID, "scans"), ("scanner",), 200, validate.scan_body),
    "change": Route("POST", ("deployments", ID, "changes"), ("ops",), 200, validate.change_body),
    "yank": Route("POST", ("yanks",), ("feed",), 200, validate.yank_body),
    "freeze": Route("POST", ("freezes",), ("team", "ops"), 201, validate.freeze_body),
    "accept": Route("POST", ("acceptances",), ("team", "ops"), 201, validate.acceptance_body),
    "deployment": Route("GET", ("deployments", ID), ("team", "ops")),
    "exposures": Route("GET", ("exposures",), ("team", "ops")),
    "plan": Route("POST", ("plans",), ("ops",), 201, validate.plan_body),
    "summary": Route("GET", ("summary",), ("ops",)),
}
OPEN = {("health",): "GET", ("dashboard",): "GET", ("_test", "reset"): "POST",
        ("_test", "export"): "GET", ("_test", "import"): "POST"}


def match(segments: list[str]) -> list[tuple[str, Route, list[str]]]:
    """The routes whose path has the shape of `segments`, with the ids in it."""
    found = []
    for name, route in ROUTES.items():
        if len(route.shape) != len(segments):
            continue
        ids = []
        for part, segment in zip(route.shape, segments):
            if part is ID:
                ids.append(segment)
            elif part != segment:
                break
        else:
            found.append((name, route, ids))
    return found


@functools.lru_cache(maxsize=4096)
def posts(path: str) -> tuple:
    """The POST routes a logged path matches (a replay asks for the same paths often)."""
    return tuple(f for f in match([unquote(s) for s in path.split("/")[1:]])
                 if f[1].method == "POST")


def kind(caller: str) -> str:
    """`feed`, `scanner`, `ops` or `team`."""
    return caller.split(":", 1)[0]


UNWRITTEN = {"ecosystem": "plain", "requires": [], "amended_day": None, "withdrawn_day": None}


def plainless(value):
    """`value` without its `"ecosystem": "plain"`, `"requires": []`, `"amended_day": null`
    and `"withdrawn_day": null` members, at every depth: an earlier stage never wrote
    them."""
    if isinstance(value, dict):
        return {k: plainless(v) for k, v in value.items()
                if k not in UNWRITTEN or v != UNWRITTEN[k]}
    if isinstance(value, list):
        return [plainless(v) for v in value]
    return value


def projection(status: int, text: str):
    """What replaying a record must give back: the status and the body without what an
    earlier stage never wrote (`plainless`), and of an error only its code."""
    body = json.loads(text)
    if status >= 400:
        return status, body["error"]["code"]
    return status, plainless(body)


class App:
    """The service: its state, its log and the lock every request takes."""

    def __init__(self, directory: str, policy: Callable = planner.POLICY):
        self.lock = threading.Lock()
        self.policy = policy
        self.log = Log(directory)
        records = [r.decode() for r in self.log.load()]
        self.base: str | None = records[0] if records else None
        self.floor = 0
        if len(records) > 1 and records[1].startswith(FLOOR):
            self.floor = json.loads(records.pop(1))["floor"]
        self.records: list[str] = records[1:]
        self.state = self.replay(self.base, self.records, self.floor, trusted=True)   # its own log
        gc.freeze()

    # ---- the entry point -----------------------------------------------------------------

    def handle(self, method: str, target: str, headers: Callable[[str], list[str]],
               body: bytes) -> tuple[int, str, str]:
        """Answer one request: (status, body text, content type); the text is empty for
        204."""
        path, _, query = target.partition("?")
        segments = [unquote(s) for s in path.split("/")[1:]] if path.startswith("/") else []
        if tuple(segments) in OPEN:
            if OPEN[tuple(segments)] != method:
                return (*error(405, "method_not_allowed", "method not allowed"), JSON)
            if segments == ["health"]:
                return 200, dumps({"status": "ok"}), JSON
            if segments == ["dashboard"]:
                return 200, DASHBOARD, HTML
            with self.lock:
                answer, upto = self.testing(segments[1], body), self.log.mark()
            self.durable(upto)
            return (*answer, JSON)
        found = match(segments)
        if not found:
            return (*error(404, "not_found", "no such endpoint"), JSON)
        chosen = [f for f in found if f[1].method == method]
        if not chosen:
            return (*error(405, "method_not_allowed", "method not allowed"), JSON)
        name, route, ids = chosen[0]
        with self.lock:
            answer = self.call(name, route, ids, path, query, headers, body)
            upto = self.log.mark()
        self.durable(upto)
        return (*answer, JSON)

    def durable(self, upto: int) -> None:
        """Wait until the log is durable up to record `upto`."""
        try:
            self.log.wait(upto)
        except OSError as failure:
            # The state holds changes the disk may not: never answer from it.
            print(f"log fsync failed: {failure}", file=sys.stderr, flush=True)
            os._exit(70)

    def call(self, name: str, route: Route, ids: list[str], path: str, query: str,  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-return-statements
             headers: Callable[[str], list[str]], body: bytes) -> tuple[int, str]:
        """An API request, in the order of spec §4."""
        state = self.state
        given = headers("Authorization")
        scheme, _, token = given[0].partition(" ") if len(given) == 1 else ("", "", "")
        caller = state.caller(token) if scheme.lower() == "bearer" and token else None
        if caller is None:
            return error(401, "unauthenticated", "missing or unknown token")
        if kind(caller) not in route.callers:
            return error(403, "forbidden", "this caller may not make this call")
        params = parse_qs(query, keep_blank_values=True)
        missing = unknown_ids(state, name, ids, caller, params)
        if missing:
            return error(404, "not_found", missing)
        try:
            if route.method == "GET":
                return 200, dumps(read(state, name, ids, caller, params))
            parsed = checked(state, name, ids, validate.parse_json(body))
            key = validate.idempotency_key(headers("Idempotency-Key"))
        except Invalid as problem:
            return error(422, "validation_failed", str(problem))
        who = caller if kind(caller) == "team" else kind(caller)    # whose keys (spec §12)
        status, text, record = execute(state, who, key, path, name, ids, parsed, self.policy)
        if record is not None:
            try:
                self.log.append(record.encode())
            except OSError as failure:
                # The state holds a change the log does not: never answer from it.
                print(f"log write failed: {failure}", file=sys.stderr, flush=True)
                os._exit(70)  # pylint: disable=protected-access
            self.records.append(record)
            if len(self.records) % SETTLED == 0:
                gc.freeze()
        return status, text

    def replay(self, base: str | None, records: list[str], floor: int | None,  # pylint: disable=too-many-arguments,too-many-positional-arguments
               parsed: list | None = None, trusted: bool = False) -> State:
        """The state `base` and `records` make; `ReplayError` (or `Invalid`) when a record
        does not give back its own response (unless `trusted`, see `redo`). Its `as_of`
        floor is `floor`, or, for a takeover of an earlier stage (None), the highest day
        the records accepted."""
        state = State(validate.reset_body(json.loads(base)) if base is not None else None)
        collecting = gc.isenabled()
        gc.disable()                  # a replay only builds what lives on; no garbage to find
        try:
            for index, text in enumerate(records):
                record = parsed[index] if parsed is not None else                     json.loads(text) if trusted else validate.parse_json(text.encode())
                redo(state, record, trusted)
        finally:
            if collecting:
                gc.enable()
        state.floor = state.day if floor is None else floor
        return state

    # ---- /_test/ (spec §4, §13) ----------------------------------------------------------

    def testing(self, name: str, body: bytes) -> tuple[int, str]:
        """`POST /_test/reset`, `GET /_test/export`, `POST /_test/import`."""
        if name == "export":
            return 200, self.export()
        try:
            if name == "reset":
                base = canon(validate.reset_body(validate.parse_json(body)))
                state, records = self.replay(base, [], 0), []
            else:
                document, texts, written = read_document(body)
                base, records, floor, parsed, data = self.imported(document, texts, written)
                if data is not None:          # its own format with the state the records made
                    state = restored(base, records, floor, parsed, data)
                else:
                    # its own format is trusted on its digest; an earlier stage's is
                    # replayed and every answer compared
                    state = self.replay(base, records, floor, parsed, trusted=floor is not None)
        except Exception as problem:  # pylint: disable=broad-exception-caught  # spec §13: anything else is 422
            return error(422, "validation_failed", f"{type(problem).__name__}: {problem}"[:300])
        kept = ([base] if base is not None else []) + \
            ([canon({"floor": state.floor})] if state.floor else []) + records
        self.log.replace([r.encode() for r in kept])
        self.state, self.base, self.records, self.floor = state, base, records, state.floor
        gc.freeze()           # the state replaced is freed as it goes; the new one lives on
        return 204, ""

    def export(self) -> str:
        """The state as a document `POST /_test/import` takes. Each record is the text of
        the log's record, written as the JSON object it is (stage 3 wrote it as a JSON
        string), so an import reads it once and can check the digest and write the log
        without spelling it again."""
        made = canon(snapshot.dump(self.state))
        return (f'{{"format":"{FORMAT}","base":{self.base or "null"},"floor":{self.floor},'
                f'"records":[{",".join(self.records)}],"state":{made},'
                f'"digest":"{digest(self.base, self.records, self.floor, made)}"}}')

    @staticmethod
    def imported(document, texts: list[str] | None = None, written: str | None = None
                 ) -> tuple[str | None, list[str], int | None, list | None, dict | None]:
        """The base, records, floor and parsed records of an exported document: for this
        service's format its floor and no parsed records (it replays on trust); for an
        earlier stage's no floor (it takes the highest day it accepted) and the records to
        replay and compare. `Invalid` for anything else."""
        validate.obj(document, ("format", "base", "records", "digest"), ("floor", "state"),
                     what="document")
        given = document["format"]
        if "state" in document and (given != FORMAT or not isinstance(document["state"], dict)):
            raise Invalid("only this service's own document carries its state")
        if (given != FORMAT and given not in EARLIER) or not isinstance(document["records"], list):
            raise Invalid("not a document this service exported")
        floor = None
        if given in (FORMAT, OWN_TEXT):
            floor = validate.integer(document.get("floor"), 0, None, "floor")
        elif "floor" in document:
            raise Invalid("a stage-1 or stage-2 document has no floor")
        base = None if document["base"] is None else canon(document["base"])
        made, checked = None, False
        if given == FORMAT:
            if not all(isinstance(r, dict) for r in document["records"]):
                raise Invalid("a record is not a record")
            made = None if "state" not in document else written
            records = texts
            checked = texts is not None and len(texts) == len(document["records"]) and \
                document["digest"] == digest(base, texts, floor, made)
            if not checked:
                records = [canon(r) for r in document["records"]]          # written another way
                made = None if "state" not in document else canon(document["state"])
        elif floor is None:
            records = [canon(r) for r in document["records"]]
        elif all(isinstance(r, str) for r in document["records"]):
            records = document["records"]
        else:
            raise Invalid("a record is not a record's text")
        if base is None and records:
            raise Invalid("records without a reset")
        if not checked and document["digest"] != digest(base, records, floor, made):
            raise Invalid("the document's digest does not match")
        if given == FORMAT:
            return base, records, floor, document["records"], document.get("state")
        parsed = document["records"] if given != OWN_TEXT else \
            [validate.parse_json(r.encode()) for r in records]
        return base, records, None, parsed, None


def read_document(body: bytes) -> tuple[object, list[str] | None, str | None]:
    """A document's JSON value; when it is an object holding a list `records` at its top
    level, the text of each of those records as written (else None); and the text of its
    `state` as written (else None)."""
    text = body.decode("utf-8")
    decoder = json.JSONDecoder()
    found: dict = {}
    texts: list[str] | None = None
    written: str | None = None
    end, at = len(text), skip(text, 0)
    if at >= end or text[at] != "{":
        return json.loads(text), None, None
    at = skip(text, at + 1)
    while at < end and text[at] != "}":
        name, at = decoder.raw_decode(text, at)
        at = skip(text, at)
        if not isinstance(name, str) or name in found or text[at] != ":":
            raise Invalid("not a document this service exported")
        at = skip(text, at + 1)
        if name == "records" and text[at] == "[":
            values, texts, at = [], [], skip(text, at + 1)
            while text[at] != "]":
                value, after = decoder.raw_decode(text, at)
                values.append(value)
                texts.append(text[at:after])
                at = skip(text, after)
                if text[at] == ",":
                    at = skip(text, at + 1)
                elif text[at] != "]":
                    raise Invalid("not a document this service exported")
            found[name], at = values, at + 1
        else:
            found[name], after = decoder.raw_decode(text, at)
            if name == "state":
                written = text[at:after]
            at = after
        at = skip(text, at)
        if text[at] == ",":
            at = skip(text, at + 1)
        elif text[at] != "}":
            raise Invalid("not a document this service exported")
    if skip(text, at + 1) != end:
        raise Invalid("not a document this service exported")
    return found, texts, written


RECORD = {"caller", "key", "path", "body", "status", "response"}


def restored(base: str | None, records: list[str], floor: int, parsed: list, data: dict) -> State:
    """The state a document of this service's own format carries, its keys table taken
    from its records; `Invalid` when it is not the state those records made: as many
    requests, the same highest accepted day and floor."""
    state = snapshot.restore(validate.reset_body(json.loads(base)) if base is not None else None, data)
    top = 0
    for record in parsed:
        if type(record) is not dict or record.keys() != RECORD:  # pylint: disable=unidiomatic-typecheck
            raise Invalid("a record is malformed")
        who, key, path = record["caller"], record["key"], record["path"]
        if not all(isinstance(v, str) for v in (who, key, path, record["response"])) \
                or not isinstance(record["body"], dict) or (who, key) in state.keys:
            raise Invalid("a record is malformed")
        state.keys[(who, key)] = (path, record["body"], record["status"], record["response"])
        if record["status"] < 300:
            top = max(top, record["body"]["day"])
    if state.n != len(records) or state.day != top or state.floor != floor:
        raise Invalid("the state is not the one the records made")
    return state


def skip(text: str, at: int) -> int:
    """The first position from `at` that is not JSON whitespace."""
    while at < len(text) and text[at] in " \t\n\r":
        at += 1
    return at


def unknown_ids(state: State, name: str, ids: list[str], caller: str, params: dict) -> str:
    """Why an id of the path is unknown to this caller, or "" (spec §4, §5, §9)."""
    if name in ("scan", "change", "deployment"):
        wanted = [ids[0]]
    elif name == "exposures" and len(params.get("deployment_id", ())) == 1:
        wanted = params["deployment_id"]
    else:
        wanted = []
    for deployment_id in wanted:
        found = state.deployments.get(deployment_id)
        if found is None or (kind(caller) == "team" and caller != f"team:{found.team_id}"):
            return "no such deployment"
    if name in ("exploit", "advisory", "amend", "withdraw") and ids[0] not in state.advisories:
        return "no such advisory"
    return ""


def read(state: State, name: str, ids: list[str], caller: str, params: dict) -> dict:
    """A GET's answer; `Invalid` for a bad query."""
    if name == "advisory":
        return {"advisory": state.advisories[ids[0]].record()}
    if name == "deployment":
        day = past(state, params)
        return {"deployment": state.deployments[ids[0]].record(
            None if day is None or day >= state.day else day)}
    if name == "summary":
        day = past(state, params)
        return state.summary(day, known(state, params, day))
    limit, after, ecosystem = validate.exposure_query(params)
    day = past(state, params)
    cut = known(state, params, day)
    if "deployment_id" in params:
        scope = params["deployment_id"]
    elif kind(caller) == "team":
        scope = state.by_team[caller.split(":", 1)[1]]
    else:
        scope = state.order
    return state.list_exposures(scope, limit, after, ecosystem, day, cut)


def past(state: State, params: dict) -> int | None:
    """The day an `as_of` names (stage 3): from the takeover's floor to the highest accepted
    day, else `Invalid`; None without `as_of`."""
    day = validate.as_of(params)
    if day is not None and not state.floor <= day <= state.day:
        raise Invalid("as_of must be a day from the first readable day to the highest accepted day")
    return day


def known(state: State, params: dict, day: int | None) -> float:
    """The cut a `known` names (stage 4): with `as_of`, a day from `as_of` to the highest
    accepted day, else `Invalid`; everything known now without it."""
    found = validate.as_of(params, "known")
    if found is None:
        return state.cut(None)
    if day is None or not day <= found <= state.day:
        raise Invalid("known needs as_of and must be a day from as_of to the highest accepted day")
    return state.cut(found)


def checked(state: State, name: str, ids: list[str], body) -> dict:
    """A keyed POST's body, checked; an amendment's ranges in its advisory's ecosystem."""
    if name == "amend":
        return validate.amendment_body(body, state.advisories[ids[0]].ecosystem)
    return ROUTES[name].body(body)


def execute(state: State, who: str, key: str, path: str, name: str, ids: list[str],  # pylint: disable=too-many-arguments,too-many-positional-arguments
            body: dict, policy: Callable, logged: bool = True) -> tuple[int, str, str | None]:
    """A validated keyed POST from the repeated-key check on (spec §4, §12): (status, body,
    the log record to write, or None when nothing new is stored or `logged` is false, as
    when the log is being replayed)."""
    spelled = canon(body)
    stored = state.keys.get((who, key))
    if stored is not None:
        if stored[0] == path and spelled_as(stored[1]) == spelled:
            return stored[2], stored[3], None
        return (*error(409, "idempotency_key_reuse",
                       "this key was used with another body or path"), None)
    state.stored()
    if stale(state, name, body["day"]):
        status, text = error(409, "stale_time", "day is older than the service accepts")
    else:
        try:
            status, text = ROUTES[name].status, dumps(apply(state, who, name, ids, body, policy))
        except Refusal as refusal:
            status, text = error(refusal.status, refusal.code, refusal.message)
    if status < 300:
        state.accepted(body["day"])
    state.keys[(who, key)] = (path, spelled, status, text)
    if not logged:
        return status, text, None
    return status, text, canon({"caller": who, "key": key, "path": path, "body": body,
                                "status": status, "response": text})


def stale(state: State, name: str, day: int) -> bool:
    """Spec §3, stage 4: a scan may be dated up to 14 days before the highest accepted day,
    never before a takeover's floor; every other request not before that day."""
    if name == "scan":
        return day < state.day - LATE or day < state.floor
    return day < state.day


def spelled_as(body) -> str:
    """A stored body's canonical text: replay stores the body and spells it only when its
    key is repeated."""
    return body if isinstance(body, str) else canon(body)


def apply(state: State, who: str, name: str, ids: list[str], body: dict,  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-return-statements
          policy: Callable) -> dict:
    """The state change of a keyed POST by `who`; `Refusal` when the state does not allow
    it."""
    if name == "tokens":
        return state.new_token(body)
    if name == "release":
        return state.release(body)
    if name == "advise":
        return state.advise(body)
    if name == "exploit":
        return state.exploit(ids[0], body)
    if name == "amend":
        return state.amend(ids[0], body)
    if name == "withdraw":
        return state.withdraw(ids[0], body)
    if name == "accept":
        return state.accept(who, body)
    if name == "scan":
        return state.scan(ids[0], body)
    if name == "change":
        return state.change(ids[0], body)
    if name == "yank":
        return state.yank(body)
    if name == "freeze":
        return state.freeze(who, body)
    state.planned(body["day"])
    return state.plan(body, policy(state, body["day"], body["slots"]))


def redo(state: State, record, trusted: bool = False) -> None:
    """Apply one logged request to `state` again and check it answers as it did. A record of
    an earlier stage replays to the same answer but for what that stage never wrote
    (`projection`); the logged answer, not the replayed one, is what a repeat returns.

    A `trusted` record is this service's own (its log, or a document whose digest it
    checked): its body is not validated again and its answer not rendered again; a refusal,
    which changed nothing, only takes its key."""
    validate.obj(record, ("caller", "key", "path", "body", "status", "response"),
                 what="a record")
    path, response, who = record["path"], record["response"], record["caller"]
    if not isinstance(path, str) or not isinstance(response, str) or not path.startswith("/") \
            or not isinstance(who, str) or not (who in ("feed", "scanner", "ops") or (
                kind(who) == "team" and who.split(":", 1)[1] in state.teams)):
        raise ReplayError("a record is malformed")
    found = posts(path)
    if len(found) != 1 or kind(who) not in found[0][1].callers:
        raise ReplayError("a record names no endpoint its caller may call")
    name, _, ids = found[0]
    if unknown_ids(state, name, ids, who, {}):
        raise ReplayError("a record names an unknown id")
    body = record["body"] if trusted else checked(state, name, ids, record["body"])
    key = validate.idempotency_key([record["key"]] if isinstance(record["key"], str) else [])
    if (who, key) in state.keys:
        raise ReplayError("a record repeats a key")

    def logged(*_):
        return [{"deployment_id": u["deployment_id"], "ecosystem": u.get("ecosystem", "plain"),
                 "package": u["package"], "version": u["version"]}
                for u in json.loads(response)["plan"]["upgrades"]]

    if trusted:
        status = record["status"]
        state.stored()
        if status < 300:
            if name == "scan":
                state.scan(ids[0], body, answer=False)     # the most frequent record by far
            else:
                apply(state, who, name, ids, body, logged)
            state.accepted(body["day"])
        state.keys[(who, key)] = (path, body, status, response)    # spelled when repeated
        return
    status, text, _ = execute(state, who, key, path, name, ids, body, logged, False)
    if (status, text) != (record["status"], response) and             projection(status, text) != projection(record["status"], response):
        raise ReplayError("a record does not replay to its own response")
    stored = state.keys[(who, key)]
    state.keys[(who, key)] = (*stored[:3], response)


def digest(base: str | None, records: list[str], floor: int | None = None,
           made: str | None = None) -> str:
    """A checksum over a document's base, records and, from stage 3 on, floor; and the
    state's text when it carries one (stage 4)."""
    hashed = hashlib.sha256((base or "null").encode())
    for record in records:
        hashed.update(b"\n")
        hashed.update(record.encode())
    if floor is not None:
        hashed.update(f"\nfloor {floor}".encode())
    if made is not None:
        hashed.update(b"\nstate ")
        hashed.update(made.encode())
    return hashed.hexdigest()

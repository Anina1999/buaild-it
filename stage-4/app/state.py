"""The service's state and its operations (spec §1, §3, §5–§11; stages 2, 3 and 4), in
memory, without I/O.

Every operation checks the state it needs before it changes anything: a `Refusal` leaves
the state as it was. Operations take bodies that `validate` has already accepted.

Moments (stage 4): every request the service stores gets the next ordinal `n`; requests are
ordered by `day`, then by `n`. Only a scan can be dated below the highest accepted day (a
late scan); every other change happens at the latest moment. So:

- a deployment keeps its scans in moment order, and what it runs at a moment is what its
  last scan up to that moment reported;
- an advisory keeps its revisions (publication, amendments) and its withdrawal, appended;
- every exposure ever held is a span `[opened, closed, deployment, advisory, born, dead]`:
  open at the end of each day from `opened` until before `closed`. A request in moment
  order opens and closes spans in place (`born` 0). A late scan works the deployment's
  exposures out again from its first moment (`relive`): a span it no longer finds gets
  `dead` = the late scan's ordinal, a span it finds anew gets `born` = that ordinal.

What the service knew at the end of day K (`known`) is what the requests before the first
request with a day above K made: a cut `t`, an ordinal. A read of day A with cut t sees a
span when `born < t <= dead` and `opened <= A < closed`, a scan when `n < t`, a flag when
its `n < t`. Every other request with an ordinal at or after t is dated after K, so after
A, and cannot reach day A.
"""
from __future__ import annotations

import bisect
import json
from collections import Counter, OrderedDict

from . import versions
from .catalog import Package

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))       # spec §9: severity floor, days to fix
EXPLOITED, OVERDUE = 10, 5                             # spec §11
BEFORE = -1                                            # the day of what the reset set up
LATER = float("inf")                                   # the closing day of an open exposure;
                                                       # the cut that sees everything
LATE = 14                                              # stage 4: how far back a scan may be dated
CACHED_DAYS = 16                                       # past (day, cut) exposure lists kept
CACHED_SUMMARIES = 64                                  # past (day, cut) summaries kept


class Refusal(Exception):
    """A request the state refuses: an HTTP status and an error code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def band(severity: int) -> int:
    """Days from opening to the fix-by day for `severity` (spec §9)."""
    return next(days for floor, days in BANDS if severity >= floor)


def fix_by(opened_day: int, severity: int) -> int:
    """The fix-by day of an exposure opened on `opened_day` (spec §9)."""
    return opened_day + band(severity)


def inside(version: tuple, low: tuple | None, high: tuple | None) -> bool:
    """Whether version key `version` lies in the range [low, high) (spec §3)."""
    return (low is None or version >= low) and (high is None or version < high)


class Snapshot:  # pylint: disable=too-few-public-methods
    """What one scan reported a deployment runs: (ecosystem, package) -> (text as the scan
    wrote it, version key). Never changed once made; `via` is worked out once."""

    def __init__(self, running: dict):
        self.running = running
        self.via: dict[tuple, list[str]] | None = None
        self.holders: dict[tuple, list[tuple]] | None = None   # package -> what requires it


class Deployment:  # pylint: disable=too-many-instance-attributes
    """A deployment as reset, changed and scanned, and its history."""

    def __init__(self, row: dict):
        self.deployment_id = row["deployment_id"]
        self.team_id = row["team_id"]
        self.criticality = row["criticality"]
        self.windows = list(row["windows"])
        self.snapshot = Snapshot({})
        self.last_scan_day: int | None = None
        self.exposures: dict[str, int] = {}            # advisory id -> opened day
        self.freezes: list[tuple[int, int]] = []       # (from, until), stage 2
        self._order: list[str] | None = None
        # history (stage 3): days, and what each request left
        self.setting_days, self.settings = [BEFORE], [(self.criticality, list(self.windows))]
        # stage 4: scans in moment order, (day, n, snapshot); spans of this deployment
        self.scans: list[tuple[int, int, Snapshot]] = [(BEFORE, 0, self.snapshot)]
        self.spans: list[list] = []

    @property
    def running(self) -> dict:
        """(ecosystem, package) -> (text as the latest scan wrote it, version key)."""
        return self.snapshot.running

    def windowed(self, day: int) -> bool:
        """Spec §3: whether `day` is in the deployment's windows."""
        return day % 7 in self.windows

    def frozen(self, day: int) -> bool:
        """Spec stage 2, Freezes: whether `day` is in one of the deployment's freezes."""
        return any(start <= day <= until for start, until in self.freezes)

    def ordered(self) -> list[str]:
        """The advisory ids of the open exposures, in order."""
        if self._order is None:
            self._order = sorted(self.exposures)
        return self._order

    def open(self, advisory_id: str, day: int) -> None:
        """Open an exposure."""
        self.exposures[advisory_id] = day
        self._order = None

    def close(self, advisory_id: str) -> None:
        """Close an exposure."""
        del self.exposures[advisory_id]
        self._order = None

    def scanned(self, day: int, n: int, running: dict) -> bool:
        """A scan dated `day` with ordinal `n`, put in its moment order; whether it is the
        last one now (what the deployment runs from now on)."""
        entry = (day, n, Snapshot(running))
        if (day, n) > self.scans[-1][:2]:
            self.scans.append(entry)
        else:
            self.scans.insert(bisect.bisect(self.scans, (day, n)), entry)
        self.snapshot = self.scans[-1][2]
        self.last_scan_day = self.scans[-1][0]          # the highest day: the list is by day
        return self.scans[-1] is entry

    def changed(self, day: int) -> None:
        """A change of criticality or windows on `day`, after it is made."""
        self.setting_days.append(day)
        self.settings.append((self.criticality, list(self.windows)))

    def criticality_on(self, day: int) -> int:
        """The criticality at the end of `day`."""
        return self.settings[bisect.bisect_right(self.setting_days, day) - 1][0]

    def scan_at(self, day: int, cut: float = LATER) -> tuple[int, int, Snapshot]:
        """The last scan by moment dated `day` or before and stored before `cut`."""
        index = bisect.bisect_left(self.scans, (day + 1,)) - 1
        while self.scans[index][1] >= cut:
            index -= 1
        return self.scans[index]

    def record(self, day: int | None = None) -> dict:
        """`GET /deployments/{id}`'s record (spec §8), at the end of `day` when given."""
        if day is None:
            criticality, windows, snapshot, scanned = (self.criticality, self.windows,
                                                       self.snapshot, self.last_scan_day)
        else:
            criticality, windows = self.settings[bisect.bisect_right(self.setting_days, day) - 1]
            scanned, _, snapshot = self.scan_at(day)
            scanned = None if scanned == BEFORE else scanned
        running = snapshot.running
        return {"deployment_id": self.deployment_id, "team_id": self.team_id,
                "criticality": criticality, "windows": list(windows),
                "packages": [{"ecosystem": e, "package": p, "version": running[e, p][0]}
                             for e, p in sorted(running)],
                "last_scan_day": scanned}


class Advisory:  # pylint: disable=too-many-instance-attributes
    """A published advisory, its revisions (stage 4) and its flag."""

    def __init__(self, body: dict, bit: int, n: int, ranges: list[tuple]):
        self.advisory_id = body["advisory_id"]
        self.ecosystem = body.get("ecosystem", "plain")
        self.package = body["package"]
        self.key = (self.ecosystem, self.package)
        self.ranges = [{"introduced": r["introduced"], "fixed": r["fixed"]} for r in body["ranges"]]
        self.severity = body["severity"]
        self.likelihood = body["likelihood"]
        self.published_day = body["day"]
        self.exploited_day: int | None = None
        self.flag_n = 0                                 # the flag's ordinal
        self.amended_day: int | None = None
        self.withdrawn: tuple[int, int] | None = None   # (day, n) of the withdrawal
        self.bit = bit
        # (day, n, range keys, severity, ranges as written): the publication, then each
        # amendment
        self.revisions: list[tuple] = [(body["day"], n, ranges, body["severity"], self.ranges)]
        self.revision_days = [body["day"]]

    @property
    def days(self) -> int:
        """Days from opening to the fix-by day, at the current severity (spec §9)."""
        return band(self.severity)

    def severity_on(self, day: int) -> int:
        """The severity at the end of `day` (from its publication on)."""
        return self.revisions[max(0, bisect.bisect_right(self.revision_days, day) - 1)][3]

    def covering(self, day: int, n: int) -> list[tuple] | None:
        """The range keys at moment (day, n): None before the publication or from the
        withdrawal on."""
        if self.withdrawn is not None and self.withdrawn <= (day, n):
            return None
        found = None
        for revision in self.revisions:
            if revision[:2] > (day, n):
                break
            found = revision[2]
        return found

    def flagged(self, day: int, cut: float = LATER) -> bool:
        """Whether the advisory had an exploited day by the end of `day`, as known before
        `cut`."""
        return self.exploited_day is not None and self.exploited_day <= day and self.flag_n < cut

    def record(self) -> dict:
        """The advisory as the API shows it (spec §7, stage 4)."""
        return {"advisory_id": self.advisory_id, "ecosystem": self.ecosystem,
                "package": self.package,
                "ranges": self.ranges, "severity": self.severity,
                "likelihood": self.likelihood, "published_day": self.published_day,
                "exploited_day": self.exploited_day, "amended_day": self.amended_day,
                "withdrawn_day": None if self.withdrawn is None else self.withdrawn[0]}


class State:  # pylint: disable=too-many-instance-attributes,too-many-public-methods
    """Everything the service knows, rebuilt from a reset body and the requests after it."""

    def __init__(self, base: dict | None = None):
        base = base or {"teams": [], "deployments": []}
        self.day = 0                                     # the highest accepted day
        self.floor = 0                                   # the first day `as_of` may read
        self.n = 0                                       # the ordinal of the latest request
        self.marks_days: list[int] = []                 # requests that raised the highest day:
        self.marks_n: list[int] = []                    # their days and ordinals (stage 4)
        self.callers: dict[str, str] = {}               # token -> caller
        self.tokens: dict[str, str] = {}                # caller -> its token
        self.held: set[str] = set()                     # every token ever held
        self.teams = {t["team_id"] for t in base["teams"]}
        for team in base["teams"]:
            self._give(f"team:{team['team_id']}", team["token"])
        for role in ("feed", "scanner", "ops"):
            if f"{role}_token" in base:
                self._give(role, base[f"{role}_token"])
        self.deployments = {row["deployment_id"]: Deployment(row) for row in base["deployments"]}
        self.order = sorted(self.deployments)
        self.by_team: dict[str, list[str]] = {t: [] for t in self.teams}
        for deployment_id in self.order:
            self.by_team[self.deployments[deployment_id].team_id].append(deployment_id)
        self.packages: dict[tuple[str, str], Package] = {}   # (ecosystem, name) -> package
        self.advisories: dict[str, Advisory] = {}
        self.runs: dict[tuple[str, str], set[str]] = {}       # package -> deployments running it
        # package -> (days, (day, n, 1, advisory)) of its advisories' publications,
        # amendments and withdrawals, in moment order (stage 4)
        self.events: dict[tuple[str, str], tuple[list, list]] = {}
        self.plans: dict[int, dict] = {}
        # (caller kind, key) -> (path, canonical body, status, response): spec §12; or,
        # restored from a document and not read yet, the index of its record in `texts`
        self.keys: dict[tuple[str, str], tuple | int] = {}
        self.texts: list[str] = []
        # (deployment, advisory) -> [(from, until)] (stage 4)
        self.acceptances: dict[tuple[str, str], list[tuple[int, int]]] = {}
        self.accepting: set[str] = set()                # deployments with an acceptance
        self.spans: list[list] = []          # [opened, closed, deployment, advisory, born, dead]
        self.current: dict[tuple[str, str], list] = {}      # open exposure -> its span
        self._days: OrderedDict[tuple, list] = OrderedDict()   # (past day, cut) -> exposures
        self._rows: dict[tuple, dict[int, dict]] = {}          # (past day, cut) -> records
        self._summaries: OrderedDict[tuple, dict] = OrderedDict()   # (past day, cut) -> summary
        # past day -> the spans open at its end in some account, living or dead (as many as
        # the spans there are now; a late scan adds some)
        self._spans_of: OrderedDict[int, list] = OrderedDict()

    # ---- moments (stage 4) ---------------------------------------------------------------

    def stored(self) -> int:
        """The next request's ordinal: every request the service stores takes one."""
        self.n += 1
        return self.n

    def accepted(self, day: int) -> None:
        """The request just stored was accepted: the highest day, and its marks."""
        if day > self.day:
            self.day = day
            self.marks_days.append(day)
            self.marks_n.append(self.n)

    def cut(self, known: int | None) -> float:
        """The ordinal of the first request accepted with a day above `known`, or LATER."""
        if known is None:
            return LATER
        index = bisect.bisect_right(self.marks_days, known)
        return self.marks_n[index] if index < len(self.marks_n) else LATER

    def unpack(self, who: str, key: str, index: int) -> tuple:
        """A restored key's (path, body, status, response), read from its record."""
        record = json.loads(self.texts[index])
        found = self.keys[who, key] = (record["path"], record["body"], record["status"],
                                       record["response"])
        return found

    def forget(self) -> None:
        """Drop the kept past days as known now: a late scan or flag can change them (and a
        late scan the spans a past day can hold)."""
        for key in [k for k in self._days if k[1] == LATER]:
            del self._days[key]
            self._rows.pop(key, None)
        for key in [k for k in self._summaries if k[1] == LATER]:
            del self._summaries[key]
        self._spans_of.clear()

    # ---- callers (spec §5) ---------------------------------------------------------------

    def _give(self, caller: str, token: str) -> None:
        old = self.tokens.get(caller)
        if old is not None:
            del self.callers[old]
        self.tokens[caller] = token
        self.callers[token] = caller
        self.held.add(token)

    def caller(self, token: str) -> str | None:
        """The caller a token acts as, or None."""
        return self.callers.get(token)

    def new_token(self, body: dict) -> dict:
        """`POST /tokens`."""
        if "team_id" in body:
            if body["team_id"] not in self.teams:
                raise Refusal(404, "not_found", "no such team")
            caller, shown = f"team:{body['team_id']}", {"team_id": body["team_id"]}
        else:
            caller, shown = body["role"], {"role": body["role"]}
        if body["token"] in self.held:
            raise Refusal(409, "token_taken", "that token is or was held")
        self._give(caller, body["token"])
        return {"token": {**shown, "day": body["day"]}}

    # ---- the feed (spec §6, §7; stage 4) -------------------------------------------------

    def package(self, key: tuple[str, str]) -> Package:
        """The package (ecosystem, name), created on first mention."""
        found = self.packages.get(key)
        if found is None:
            found = self.packages[key] = Package(*key)
        return found

    def release(self, body: dict) -> dict:
        """`POST /releases`: a version written another way is the same release. What it
        requires (stage 3) is kept with it, as published."""
        kind = body.get("ecosystem", "plain")
        version = versions.key(kind, body["version"])
        known = self.packages.get((kind, body["package"]))
        if known is not None and version in known.released:
            raise Refusal(409, "already_released", "that version is already released")
        shown = [{"package": r["package"], "range": {"introduced": r["range"]["introduced"],
                                                     "fixed": r["range"]["fixed"]}}
                 for r in body.get("requires", ())]
        needs = tuple(((kind, r["package"]), bound(kind, r["range"]["introduced"]),
                       bound(kind, r["range"]["fixed"])) for r in shown)
        self.package((kind, body["package"])).add_release(version, body["version"], needs)
        return {"release": {"ecosystem": kind, "package": body["package"],
                            "version": body["version"], "day": body["day"], "requires": shown}}

    def released(self, body: dict) -> tuple[Package, tuple]:
        """The package and version key of the released version a body names, or
        `unknown_release`."""
        kind = body.get("ecosystem", "plain")
        known = self.packages.get((kind, body["package"]))
        version = None if known is None else known.spellings.get(body["version"])
        if version is None:
            version = versions.key(kind, body["version"])
            if known is None or version not in known.released:
                raise Refusal(409, "unknown_release", "that package and version are not released")
            known.spellings[body["version"]] = version      # a release stays released
        return known, version

    def needs(self, key: tuple[str, str], version: tuple) -> tuple:
        """What the release `version` of package `key` requires: ((dependency key, low,
        high), ...)."""
        return self.packages[key].requires.get(version, ())

    def yank(self, body: dict) -> dict:
        """`POST /yanks` (stage 2): the release stays released; no plan moves to it."""
        package, version = self.released(body)
        if version in package.yanked:
            raise Refusal(409, "already_yanked", "that release is already yanked")
        package.yank(version)
        return {"yank": {"ecosystem": package.ecosystem, "package": package.name,
                         "version": package.released[version], "day": body["day"]}}

    def advise(self, body: dict) -> dict:
        """`POST /advisories`: the advisory opens an exposure on every deployment that runs
        a version inside it."""
        if body["advisory_id"] in self.advisories:
            raise Refusal(409, "already_exists", "that advisory is already published")
        kind = body.get("ecosystem", "plain")
        package = self.package((kind, body["package"]))
        ranges = [(bound(kind, r["introduced"]), bound(kind, r["fixed"])) for r in body["ranges"]]
        bit = package.add_advisory(body["advisory_id"], ranges)
        advisory = self.advisories[body["advisory_id"]] = Advisory(body, bit, self.n, ranges)
        self.happened(advisory, body["day"])
        self.recover(advisory, body["day"])
        return {"advisory": advisory.record()}

    def amend(self, advisory_id: str, body: dict) -> dict:
        """`POST /advisories/{id}/amendments` (stage 4): new ranges, a new severity or both,
        from now on."""
        advisory = self.unwithdrawn(advisory_id)
        ranges = advisory.revisions[-1][2]
        if "ranges" in body:
            kind = advisory.ecosystem
            ranges = [(bound(kind, r["introduced"]), bound(kind, r["fixed"])) for r in body["ranges"]]
            advisory.ranges = [{"introduced": r["introduced"], "fixed": r["fixed"]}
                               for r in body["ranges"]]
        if "severity" in body:
            advisory.severity = body["severity"]
        advisory.amended_day = body["day"]
        advisory.revisions.append((body["day"], self.n, ranges, advisory.severity, advisory.ranges))
        self.happened(advisory, body["day"])
        advisory.revision_days.append(body["day"])
        if "ranges" in body:
            self.packages[advisory.key].change_ranges(advisory.bit, ranges)
            self.recover(advisory, body["day"])
        return {"advisory": advisory.record()}

    def withdraw(self, advisory_id: str, body: dict) -> dict:
        """`POST /advisories/{id}/withdrawal` (stage 4): from now on it exposes nothing."""
        advisory = self.unwithdrawn(advisory_id)
        advisory.withdrawn = (body["day"], self.n)
        self.happened(advisory, body["day"])
        self.packages[advisory.key].change_ranges(advisory.bit, [])
        self.recover(advisory, body["day"])
        return {"advisory": advisory.record()}

    def happened(self, advisory: Advisory, day: int) -> None:
        """Note a publication, amendment or withdrawal of `advisory` at the latest moment,
        dated `day`, among its package's advisory events (in moment order)."""
        days, found = self.events.setdefault(advisory.key, ([], []))
        days.append(day)
        found.append((day, self.n, 1, advisory))

    def unwithdrawn(self, advisory_id: str) -> Advisory:
        """The advisory, or `409 withdrawn` (stage 4)."""
        advisory = self.advisories[advisory_id]
        if advisory.withdrawn is not None:
            raise Refusal(409, "withdrawn", "that advisory is withdrawn")
        return advisory

    def recover(self, advisory: Advisory, day: int) -> None:
        """Open and close the advisory's exposures on every deployment that runs its package,
        by its current ranges, at the latest moment, dated `day`."""
        ranges = [] if advisory.withdrawn is not None else advisory.revisions[-1][2]
        covered: dict[tuple, bool] = {}                     # version key -> inside it now
        for deployment_id in sorted(self.runs.get(advisory.key, ())):
            deployment = self.deployments[deployment_id]
            version = deployment.running[advisory.key][1]
            covers = covered.get(version)
            if covers is None:
                covers = covered[version] = any(inside(version, low, high) for low, high in ranges)
            held = advisory.advisory_id in deployment.exposures
            if covers and not held:
                self.open(deployment, advisory.advisory_id, day)
            elif held and not covers:
                self.close(deployment, advisory.advisory_id, day)

    def exploit(self, advisory_id: str, body: dict) -> dict:
        """`POST /advisories/{id}/exploited`; with `since` (stage 4), exploited from then."""
        advisory = self.unwithdrawn(advisory_id)
        if advisory.exploited_day is not None:
            raise Refusal(409, "already_exploited", "that advisory is already flagged")
        since = body.get("since", body["day"])
        if since < advisory.published_day:
            raise Refusal(409, "before_publication", "since is before the advisory's publication")
        advisory.exploited_day, advisory.flag_n = since, self.n
        if since < self.day:
            self.forget()
        return {"advisory": advisory.record()}

    # ---- deployments (spec §8; stage 4 late scans) ---------------------------------------

    def scan(self, deployment_id: str, body: dict, answer: bool = True) -> dict | None:
        """`POST /deployments/{id}/scans`: what the deployment runs from the scan's moment
        on, as the scan writes it, and the exposures that follow from it (spec §1 rules 1
        and 2, §9). A scan dated before the highest accepted day (stage 4) is put in its
        moment order and the deployment's exposures are worked out again (`relive`). A
        replay that keeps the logged answer asks for none (`answer`)."""
        deployment = self.deployments[deployment_id]
        before = deployment.running
        running = {}
        for entry in body["packages"]:
            key = (entry.get("ecosystem", "plain"), entry["package"])
            was = before.get(key)
            if was is not None and was[0] == entry["version"]:
                running[key] = was                    # the same release, already resolved
            else:
                package, version = self.released(entry)
                running[key] = (entry["version"], version)
        if body["day"] < self.day:
            deployment.scanned(body["day"], self.n, running)
            self.rerun(deployment, before)
            self.relive(deployment, body["day"])
            self.forget()
            return {"deployment": deployment.record()} if answer else None
        deployment.scanned(body["day"], self.n, running)
        self.rerun(deployment, before)
        # The exposures held are those of the packages run (an advisory names one package):
        # only the packages whose version changed can open or close one.
        leaving, coming = set(), set()
        for key in before.keys() | running.keys():
            old, new = before.get(key), running.get(key)
            if old is not None and new is not None and old[1] == new[1]:
                continue
            if old is not None:
                leaving.update(self.packages[key].holding(old[1]))
            if new is not None:
                coming.update(self.packages[key].holding(new[1]))
        for advisory_id in sorted(leaving - coming):
            if advisory_id in deployment.exposures:
                self.close(deployment, advisory_id, body["day"])
        for advisory_id in sorted(coming):
            if advisory_id not in deployment.exposures:
                self.open(deployment, advisory_id, body["day"])
        return {"deployment": deployment.record()} if answer else None

    def rerun(self, deployment: Deployment, before: dict) -> None:
        """Keep `runs` (package -> deployments running it) after what the deployment runs
        changed from `before`."""
        running = deployment.running
        for key in before:
            if key not in running:
                self.runs[key].discard(deployment.deployment_id)
        for key in running:
            if key not in before:
                self.runs.setdefault(key, set()).add(deployment.deployment_id)

    def relive(self, deployment: Deployment, late: int) -> None:  # pylint: disable=too-many-locals,too-many-branches
        """A late scan, dated `late`: the deployment's exposures worked out again from its
        moment on, with every advisory as it was at each moment. Every other request stored
        is dated `late` or before (so it came before this one) or after `late`: the account
        up to the end of day `late` stands, and what was open then is where the work starts.
        Spans found again keep their ordinals; the others die or are born at this request's
        ordinal."""
        n = self.n
        scans = deployment.scans
        index = bisect.bisect_left(scans, (late, n))
        running = scans[index - 1][2].running             # what ran just before this scan
        touched = [span for span in deployment.spans
                   if span[5] == LATER and span[0] != span[1] and span[1] > late]
        held: dict[str, list] = {}                         # advisory -> [opened, closed, advisory]
        for span in touched:
            if span[0] <= late:
                held[span[3]] = [span[0], LATER, span[3]]
        made: list[list] = list(held.values())
        events: list[tuple] = [(day, m, 0, snapshot) for day, m, snapshot in scans[index:]]
        packages = set(running).union(*(snapshot.running for _, _, snapshot in scans[index:]))
        window: dict[tuple, list] = {}           # package -> advisories changed after `late`
        for key in packages:
            days, found = self.events.get(key, ((), ()))
            tail = found[bisect.bisect_right(days, late):]
            events += tail
            if tail:
                window[key] = sorted({event[3].advisory_id for event in tail})
        events.sort(key=lambda e: e[:2])
        # An advisory with no change after `late` has, at every moment from it on, the
        # ranges it has now: the package's cells say what it covers.
        changed = {a for found in window.values() for a in found}
        holds: dict[tuple, set] = {}               # package -> advisories held now
        for advisory_id in held:
            holds.setdefault(self.advisories[advisory_id].key, set()).add(advisory_id)
        for day, m, what, thing in events:
            if what == 0:
                check = set()
                for key in sorted(thing.running.keys() | running.keys()):   # one order, any process
                    old, new = running.get(key), thing.running.get(key)
                    if old is not None and new is not None and old[1] == new[1]:
                        continue
                    have = holds.get(key, set())
                    want = set() if new is None else \
                        {a for a in self.packages[key].holding(new[1]) if a not in changed}
                    for advisory_id in sorted(have - want - changed):
                        held.pop(advisory_id)[1] = day
                        have.discard(advisory_id)
                    for advisory_id in sorted(want - have):
                        span = held[advisory_id] = [day, LATER, advisory_id]
                        made.append(span)
                        holds.setdefault(key, set()).add(advisory_id)
                    check.update(window.get(key, ()))
                running = thing.running
                check = [self.advisories[a] for a in sorted(check)]
            else:
                check = [thing]
            for advisory in check:
                version = running.get(advisory.key)
                ranges = None if version is None else advisory.covering(day, m)
                covers = ranges is not None and any(inside(version[1], low, high)
                                                    for low, high in ranges)
                span = held.get(advisory.advisory_id)
                if covers and span is None:
                    span = held[advisory.advisory_id] = [day, LATER, advisory.advisory_id]
                    made.append(span)
                    holds.setdefault(advisory.key, set()).add(advisory.advisory_id)
                elif span is not None and not covers:
                    span[1] = day
                    del held[advisory.advisory_id]
                    holds[advisory.key].discard(advisory.advisory_id)
        found = Counter((a, opened, closed) for opened, closed, a in made if opened != closed)
        deployment_id = deployment.deployment_id
        kept: dict[tuple, list] = {}
        for span in touched:
            triple = (span[3], span[0], span[1])
            if found[triple] > 0:
                found[triple] -= 1
                kept.setdefault(triple, []).append(span)
            else:
                span[5] = n
        for advisory_id in list(deployment.exposures):
            del self.current[deployment_id, advisory_id]
        deployment.exposures = {}
        deployment._order = None              # pylint: disable=protected-access
        for opened, closed, advisory_id in made:
            if opened == closed:
                continue
            triple = (advisory_id, opened, closed)
            if kept.get(triple):
                span = kept[triple].pop()
            else:
                span = [opened, closed, deployment_id, advisory_id, n, LATER]
                self.spans.append(span)
                deployment.spans.append(span)
            if closed == LATER:
                deployment.exposures[advisory_id] = opened
                self.current[deployment_id, advisory_id] = span

    def change(self, deployment_id: str, body: dict) -> dict:
        """`POST /deployments/{id}/changes`."""
        deployment = self.deployments[deployment_id]
        if "criticality" in body:
            deployment.criticality = body["criticality"]
        if "windows" in body:
            deployment.windows = list(body["windows"])
        deployment.changed(body["day"])
        return {"deployment": deployment.record()}

    def mine(self, caller: str, deployment_id: str) -> Deployment:
        """A deployment a team may act on (its own), or any for ops; else `404`."""
        deployment = self.deployments.get(deployment_id)
        if deployment is None or (caller.startswith("team:")
                                  and caller != f"team:{deployment.team_id}"):
            raise Refusal(404, "not_found", "no such deployment")
        return deployment

    def freeze(self, caller: str, body: dict) -> dict:
        """`POST /freezes` (stage 2): a team freezes its own deployments, ops any."""
        deployment = self.mine(caller, body["deployment_id"])
        deployment.freezes.append((body["from"], body["until"]))
        return {"freeze": {"deployment_id": body["deployment_id"], "from": body["from"],
                           "until": body["until"], "day": body["day"]}}

    def accept(self, caller: str, body: dict) -> dict:
        """`POST /acceptances` (stage 4): a team accepts the risk of an open exposure of its
        own deployment, ops of any, from `day` to `until`."""
        deployment = self.mine(caller, body["deployment_id"])
        if body["advisory_id"] not in deployment.exposures:
            raise Refusal(409, "not_exposed", "the deployment has no open exposure to that advisory")
        self.acceptances.setdefault((deployment.deployment_id, body["advisory_id"]), []).append(
            (body["day"], body["until"]))
        self.accepting.add(deployment.deployment_id)
        return {"acceptance": {"deployment_id": deployment.deployment_id,
                               "advisory_id": body["advisory_id"], "from": body["day"],
                               "until": body["until"]}}

    def accepted_until(self, deployment_id: str, advisory_id: str, day: int) -> int | None:
        """The highest `until` of the acceptances of the pair covering `day`, or None."""
        found = self.acceptances.get((deployment_id, advisory_id))
        if not found:
            return None
        return max((until for start, until in found if start <= day <= until), default=None)

    # ---- plans (spec §10) ----------------------------------------------------------------

    def planned(self, day: int) -> None:
        """Refuse a second plan for `day`."""
        if day in self.plans:
            raise Refusal(409, "already_planned", "that day already has a plan")

    def plan(self, body: dict, upgrades: list[dict]) -> dict:
        """Record the plan for a day; `upgrades` come from the planner, or from the log."""
        self.planned(body["day"])
        plan = {"day": body["day"], "slots": body["slots"], "upgrades": upgrades}
        self.plans[body["day"]] = plan
        return {"plan": plan}

    # ---- exposures and their spans (stages 3 and 4) --------------------------------------

    def open(self, deployment: Deployment, advisory_id: str, day: int) -> None:
        """Open an exposure, and its span, at the latest moment."""
        deployment.open(advisory_id, day)
        span = [day, LATER, deployment.deployment_id, advisory_id, 0, LATER]
        self.spans.append(span)
        deployment.spans.append(span)
        self.current[deployment.deployment_id, advisory_id] = span

    def close(self, deployment: Deployment, advisory_id: str, day: int) -> None:
        """Close an exposure, and its span, at the latest moment."""
        deployment.close(advisory_id)
        self.current.pop((deployment.deployment_id, advisory_id))[1] = day

    # ---- top-level packages (stage 3) ----------------------------------------------------

    def via(self, snapshot: Snapshot) -> dict[tuple, list[str]]:
        """For each package of `snapshot`, the names of the top-level packages that reach it
        by requirements between packages it runs (whether the ranges hold or not)."""
        if snapshot.via is None:
            running = snapshot.running
            edges = {key: [dep for dep, _, _ in self.needs(key, version) if dep in running]
                     for key, (_, version) in running.items()}
            required = {dep for found in edges.values() for dep in found}
            reached: dict[tuple, set] = {key: set() for key in running}
            for top in sorted(set(running) - required):
                seen, stack = set(), [top]
                while stack:
                    key = stack.pop()
                    if key not in seen:
                        seen.add(key)
                        reached[key].add(top[1])
                        stack.extend(edges[key])
            snapshot.via = {key: sorted(names) for key, names in reached.items()}
        return snapshot.via

    def holders(self, snapshot: Snapshot) -> dict[tuple, list[tuple]]:
        """For each package of `snapshot`, the packages it runs whose release requires it."""
        if snapshot.holders is None:
            found: dict[tuple, list[tuple]] = {}
            for key, (_, version) in sorted(snapshot.running.items()):
                for dep, _, _ in self.needs(key, version):
                    if dep in snapshot.running:
                        found.setdefault(dep, []).append(key)
            snapshot.holders = found
        return snapshot.holders

    # ---- reads (spec §9, §11; stage 3 as_of; stage 4 known) ------------------------------

    def exposure(self, deployment: Deployment, advisory_id: str) -> dict:
        """One exposure record (spec §9) as it is now."""
        advisory = self.advisories[advisory_id]
        opened = deployment.exposures[advisory_id]
        return self.row(deployment, advisory, opened, deployment.snapshot, self.day)

    def row(self, deployment: Deployment, advisory: Advisory, opened: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments
            snapshot: Snapshot, day: int, cut: float = LATER) -> dict:
        """An exposure record as it stood at the end of `day`, as known before `cut`."""
        due = opened + band(advisory.severity_on(day))
        until = self.accepted_until(deployment.deployment_id, advisory.advisory_id, day)
        return {"deployment_id": deployment.deployment_id, "advisory_id": advisory.advisory_id,
                "ecosystem": advisory.ecosystem, "package": advisory.package,
                "version": snapshot.running[advisory.key][0],
                "via": self.via(snapshot)[advisory.key],
                "opened_day": opened, "fix_by": due,
                "exploited": advisory.flagged(day, cut),
                "overdue": day > due and until is None, "accepted_until": until}

    def present(self, day: int | None, cut: float) -> bool:
        """Whether a read of `day` with `cut` is a read of now."""
        return day is None or (day >= self.day and cut == LATER)

    def list_exposures(self, deployment_ids: list[str], limit: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                       after: tuple[str, str] | None, kind: str | None = None,
                       day: int | None = None, cut: float = LATER) -> dict:
        """A page of open exposures of `deployment_ids` (sorted), in order (spec §9); only
        those of ecosystem `kind` when it is given (stage 2); at the end of `day` when it is
        given and before the highest accepted day (stage 3), as known before `cut` (stage
        4)."""
        if not self.present(day, cut):
            return self.past_page(deployment_ids, limit, after, kind, day, cut)
        rows: list[dict] = []
        start = 0 if after is None else bisect.bisect_left(deployment_ids, after[0])
        for deployment_id in deployment_ids[start:]:
            deployment = self.deployments[deployment_id]
            ordered = deployment.ordered()
            first = 0
            if after is not None and deployment_id == after[0]:
                first = bisect.bisect_right(ordered, after[1])
            for advisory_id in ordered[first:]:
                if kind is not None and self.advisories[advisory_id].ecosystem != kind:
                    continue
                if len(rows) == limit:
                    return {"exposures": rows, "has_more": True}
                rows.append(self.exposure(deployment, advisory_id))
        return {"exposures": rows, "has_more": False}

    def open_at(self, day: int, cut: float = LATER) -> list:
        """(deployment_id, advisory_id, opened day) of every exposure open at the end of a
        past `day` as known before `cut`, in order: the spans living at the cut, opened by
        then and not closed by then (one opened and closed the same day was never open at a
        day's end). A few are kept: one with a finite cut never changes; one seen now
        changes only by a late scan or flag (`forget`)."""
        key = (day, cut)
        found = self._days.get(key)
        if found is None:
            found = sorted((d, a, opened) for opened, _, d, a, born, dead in self.candidates(day)
                           if born < cut <= dead)
            self._days[key] = found
            self._rows[key] = {}
            if len(self._days) > CACHED_DAYS:
                gone, _ = self._days.popitem(last=False)
                self._rows.pop(gone, None)
        else:
            self._days.move_to_end(key)
        return found

    def candidates(self, day: int) -> list[list]:
        """The spans open at the end of a past `day` in some account (living or dead), kept
        for a few days until a late scan adds spans."""
        found = self._spans_of.get(day)
        if found is None:
            found = self._spans_of[day] = [span for span in self.spans if span[0] <= day < span[1]]
            if len(self._spans_of) > CACHED_DAYS // 2:
                self._spans_of.popitem(last=False)
        return found

    def past_page(self, deployment_ids: list[str], limit: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                  after: tuple[str, str] | None, kind: str | None, day: int,
                  cut: float = LATER) -> dict:
        """A page of the exposures open at the end of a past `day`, as known before `cut`."""
        found = self.open_at(day, cut)
        wanted = set(deployment_ids) if len(deployment_ids) != len(self.order) else None
        start = 0 if after is None else bisect.bisect_right(found, (after[0], after[1], float("inf")))
        built = self._rows[day, cut]                  # records of the day, as they are asked for
        rows: list[dict] = []
        for index in range(start, len(found)):
            deployment_id, advisory_id, opened = found[index]
            if wanted is not None and deployment_id not in wanted:
                continue
            advisory = self.advisories[advisory_id]
            if kind is not None and advisory.ecosystem != kind:
                continue
            if len(rows) == limit:
                return {"exposures": rows, "has_more": True}
            row = built.get(index)
            if row is None:
                deployment = self.deployments[deployment_id]
                row = built[index] = self.row(deployment, advisory, opened,
                                              deployment.scan_at(day, cut)[2], day, cut)
            rows.append(row)
        return {"exposures": rows, "has_more": False}

    def weight(self, deployment: Deployment, advisory_id: str, day: int) -> int:
        """An open exposure's weight on `day` (spec §11, stage 4), with the current
        criticality: 0 while accepted."""
        if self.accepted_until(deployment.deployment_id, advisory_id, day) is not None:
            return 0
        advisory = self.advisories[advisory_id]
        late = day > deployment.exposures[advisory_id] + advisory.days
        return (deployment.criticality * advisory.severity
                * (EXPLOITED if advisory.flagged(day) else 1) * (OVERDUE if late else 1))

    def summary(self, day: int | None = None, cut: float = LATER) -> dict:
        """`GET /summary` (spec §11), as of the highest accepted day, or as of the end of a
        past `day` (stage 3) as known before `cut` (stage 4)."""
        if self.present(day, cut):
            day = self.day if day is None else day
            pairs = ((d, a, opened) for d in self.order
                     for a, opened in self.deployments[d].exposures.items())
            criticality = {d: self.deployments[d].criticality for d in self.order}
        else:
            kept = self._summaries.get((day, cut))
            if kept is not None:
                self._summaries.move_to_end((day, cut))
                return dict(kept)
            pairs = ((d, a, opened) for opened, _, d, a, born, dead in self.candidates(day)
                     if born < cut <= dead)                  # no order needed to count them
            criticality = {d: self.deployments[d].criticality_on(day) for d in self.order}
        count, overdue, exploited, risk = 0, 0, 0, 0
        accepting, accepted = self.accepting, self.accepted_until
        seen: dict[str, tuple] = {}                 # advisory -> (severity, days to fix, flagged)
        for deployment_id, advisory_id, opened in pairs:
            known = seen.get(advisory_id)
            if known is None:
                advisory = self.advisories[advisory_id]
                severity = advisory.severity_on(day)
                known = seen[advisory_id] = (severity, band(severity), advisory.flagged(day, cut))
            severity, days, flagged = known
            count += 1
            exploited += flagged
            if deployment_id in accepting and accepted(deployment_id, advisory_id, day) is not None:
                continue
            late = day > opened + days
            overdue += late
            risk += (criticality[deployment_id] * severity
                     * (EXPLOITED if flagged else 1) * (OVERDUE if late else 1))
        found = {"day": day, "open_exposures": count, "overdue": overdue,
                 "exploited_open": exploited, "risk": risk}
        if not self.present(day, cut):
            self._summaries[day, cut] = dict(found)
            if len(self._summaries) > CACHED_SUMMARIES:
                self._summaries.popitem(last=False)
        return found


def bound(kind: str, text) -> tuple | None:
    """A range bound's version key, or None for an open bound."""
    return None if text is None else versions.key(kind, text)

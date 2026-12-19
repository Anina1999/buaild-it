"""The service's state and its operations (spec §1, §3, §5–§11; stage 2; stage 3), in
memory, without I/O.

Every operation checks the state it needs before it changes anything: a `Refusal` leaves
the state as it was. Operations take bodies that `validate` has already accepted.

History (stage 3, reading the past): accepted requests come in non-decreasing `day` order,
so the fleet at the end of day D is what the requests with `day <= D` made. Each deployment
keeps its settings and its scans as day-ordered lists, which a read of day D bisects; every
exposure ever opened is a span (opened, closed) in one list, which a read of day D filters.
"""
from __future__ import annotations

import bisect
from collections import OrderedDict

from . import versions
from .catalog import Package

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))       # spec §9: severity floor, days to fix
EXPLOITED, OVERDUE = 10, 5                             # spec §11
BEFORE = -1                                            # the day of what the reset set up
LATER = float("inf")                                   # the closing day of an open exposure
CACHED_DAYS = 4                                        # past days whose exposure lists are kept


class Refusal(Exception):
    """A request the state refuses: an HTTP status and an error code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def fix_by(opened_day: int, severity: int) -> int:
    """The fix-by day of an exposure opened on `opened_day` (spec §9)."""
    return opened_day + next(days for floor, days in BANDS if severity >= floor)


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
        self.scan_days, self.scans = [BEFORE], [self.snapshot]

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

    def scanned(self, running: dict, day: int) -> None:
        """A scan: what runs from `day` on."""
        self.snapshot = Snapshot(running)
        self.last_scan_day = day
        self.scan_days.append(day)
        self.scans.append(self.snapshot)

    def changed(self, day: int) -> None:
        """A change of criticality or windows on `day`, after it is made."""
        self.setting_days.append(day)
        self.settings.append((self.criticality, list(self.windows)))

    def at(self, day: int) -> tuple[int, list[int], Snapshot, int | None]:
        """(criticality, windows, scan snapshot, last scan day) at the end of `day`."""
        criticality, windows = self.settings[bisect.bisect_right(self.setting_days, day) - 1]
        index = bisect.bisect_right(self.scan_days, day) - 1
        scanned = self.scan_days[index]
        return criticality, windows, self.scans[index], None if scanned == BEFORE else scanned

    def record(self, day: int | None = None) -> dict:
        """`GET /deployments/{id}`'s record (spec §8), at the end of `day` when given."""
        if day is None:
            criticality, windows, snapshot, scanned = (self.criticality, self.windows,
                                                       self.snapshot, self.last_scan_day)
        else:
            criticality, windows, snapshot, scanned = self.at(day)
        running = snapshot.running
        return {"deployment_id": self.deployment_id, "team_id": self.team_id,
                "criticality": criticality, "windows": list(windows),
                "packages": [{"ecosystem": e, "package": p, "version": running[e, p][0]}
                             for e, p in sorted(running)],
                "last_scan_day": scanned}


class Advisory:  # pylint: disable=too-few-public-methods,too-many-instance-attributes
    """A published advisory."""

    def __init__(self, body: dict, bit: int):
        self.advisory_id = body["advisory_id"]
        self.ecosystem = body.get("ecosystem", "plain")
        self.package = body["package"]
        self.key = (self.ecosystem, self.package)
        self.ranges = [{"introduced": r["introduced"], "fixed": r["fixed"]} for r in body["ranges"]]
        self.severity = body["severity"]
        self.likelihood = body["likelihood"]
        self.published_day = body["day"]
        self.exploited_day: int | None = None
        self.bit = bit
        self.days = fix_by(0, self.severity)            # from opening to the fix-by day

    def flagged(self, day: int) -> bool:
        """Whether the advisory had an exploited day by the end of `day`."""
        return self.exploited_day is not None and self.exploited_day <= day

    def record(self) -> dict:
        """The advisory as the API shows it (spec §7)."""
        return {"advisory_id": self.advisory_id, "ecosystem": self.ecosystem,
                "package": self.package,
                "ranges": self.ranges, "severity": self.severity,
                "likelihood": self.likelihood, "published_day": self.published_day,
                "exploited_day": self.exploited_day}


class State:  # pylint: disable=too-many-instance-attributes,too-many-public-methods
    """Everything the service knows, rebuilt from a reset body and the requests after it."""

    def __init__(self, base: dict | None = None):
        base = base or {"teams": [], "deployments": []}
        self.day = 0                                     # the highest accepted day
        self.floor = 0                                   # the first day `as_of` may read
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
        self.plans: dict[int, dict] = {}
        # (caller kind, key) -> (path, canonical body, status, response): spec §12
        self.keys: dict[tuple[str, str], tuple[str, str, int, str]] = {}
        self.spans: list[list] = []                          # [opened, closed, deployment, advisory]
        self.current: dict[tuple[str, str], list] = {}      # open exposure -> its span
        self._days: OrderedDict[int, list] = OrderedDict()   # past day -> its open exposures
        self._rows: dict[int, dict[int, dict]] = {}          # past day -> records built so far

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

    # ---- the feed (spec §6, §7) ----------------------------------------------------------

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
        version = versions.key(kind, body["version"])
        known = self.packages.get((kind, body["package"]))
        if known is None or version not in known.released:
            raise Refusal(409, "unknown_release", "that package and version are not released")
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
        advisory = self.advisories[body["advisory_id"]] = Advisory(body, bit)
        for deployment_id in sorted(self.runs.get(advisory.key, ())):
            deployment = self.deployments[deployment_id]
            if package.mask(deployment.running[advisory.key][1]) & bit:
                self.open(deployment, advisory.advisory_id, body["day"])
        return {"advisory": advisory.record()}

    def exploit(self, advisory_id: str, body: dict) -> dict:
        """`POST /advisories/{id}/exploited`."""
        advisory = self.advisories[advisory_id]
        if advisory.exploited_day is not None:
            raise Refusal(409, "already_exploited", "that advisory is already flagged")
        advisory.exploited_day = body["day"]
        return {"advisory": advisory.record()}

    # ---- deployments (spec §8) -----------------------------------------------------------

    def scan(self, deployment_id: str, body: dict, answer: bool = True) -> dict | None:
        """`POST /deployments/{id}/scans`: what the deployment runs from now on, as the scan
        writes it, and the exposures that follow from it (spec §1 rules 1 and 2, §9). A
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
        for key in before:
            if key not in running:
                self.runs[key].discard(deployment_id)
        for key in running:
            if key not in before:
                self.runs.setdefault(key, set()).add(deployment_id)
        deployment.scanned(running, body["day"])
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

    def change(self, deployment_id: str, body: dict) -> dict:
        """`POST /deployments/{id}/changes`."""
        deployment = self.deployments[deployment_id]
        if "criticality" in body:
            deployment.criticality = body["criticality"]
        if "windows" in body:
            deployment.windows = list(body["windows"])
        deployment.changed(body["day"])
        return {"deployment": deployment.record()}

    def freeze(self, caller: str, body: dict) -> dict:
        """`POST /freezes` (stage 2): a team freezes its own deployments, ops any."""
        deployment = self.deployments.get(body["deployment_id"])
        if deployment is None or (caller.startswith("team:")
                                  and caller != f"team:{deployment.team_id}"):
            raise Refusal(404, "not_found", "no such deployment")
        deployment.freezes.append((body["from"], body["until"]))
        return {"freeze": {"deployment_id": body["deployment_id"], "from": body["from"],
                           "until": body["until"], "day": body["day"]}}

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

    # ---- exposures and their spans (stage 3) ----

    def open(self, deployment: Deployment, advisory_id: str, day: int) -> None:
        """Open an exposure, and its span."""
        deployment.open(advisory_id, day)
        span = [day, LATER, deployment.deployment_id, advisory_id]
        self.spans.append(span)
        self.current[deployment.deployment_id, advisory_id] = span

    def close(self, deployment: Deployment, advisory_id: str, day: int) -> None:
        """Close an exposure, and its span."""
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

    # ---- reads (spec §9, §11; stage 3 as_of) ---------------------------------------------

    def exposure(self, deployment: Deployment, advisory_id: str) -> dict:
        """One exposure record (spec §9) as it is now."""
        advisory = self.advisories[advisory_id]
        opened = deployment.exposures[advisory_id]
        return self.row(deployment, advisory, opened, deployment.snapshot, self.day)

    def row(self, deployment: Deployment, advisory: Advisory, opened: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments
            snapshot: Snapshot, day: int) -> dict:
        """An exposure record as it stood at the end of `day`."""
        due = opened + advisory.days
        return {"deployment_id": deployment.deployment_id, "advisory_id": advisory.advisory_id,
                "ecosystem": advisory.ecosystem, "package": advisory.package,
                "version": snapshot.running[advisory.key][0],
                "via": self.via(snapshot)[advisory.key],
                "opened_day": opened, "fix_by": due,
                "exploited": advisory.flagged(day), "overdue": day > due}

    def list_exposures(self, deployment_ids: list[str], limit: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                       after: tuple[str, str] | None, kind: str | None = None,
                       day: int | None = None) -> dict:
        """A page of open exposures of `deployment_ids` (sorted), in order (spec §9); only
        those of ecosystem `kind` when it is given (stage 2); at the end of `day` when it is
        given and before the highest accepted day (stage 3)."""
        if day is not None and day < self.day:
            return self.past_page(deployment_ids, limit, after, kind, day)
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

    def open_at(self, day: int) -> list:
        """(deployment_id, advisory_id, opened day) of every exposure open at the end of a
        past `day`, in order: the spans opened by then and not closed by then (one opened
        and closed the same day was never open at a day's end). A past day can no longer
        change, so a few are kept."""
        found = self._days.get(day)
        if found is None:
            found = sorted((d, a, opened) for opened, closed, d, a in self.spans
                           if opened <= day < closed)
            self._days[day] = found
            self._rows[day] = {}
            if len(self._days) > CACHED_DAYS:
                gone, _ = self._days.popitem(last=False)
                self._rows.pop(gone, None)
        else:
            self._days.move_to_end(day)
        return found

    def past_page(self, deployment_ids: list[str], limit: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                  after: tuple[str, str] | None, kind: str | None, day: int) -> dict:
        """A page of the exposures open at the end of a past `day`."""
        found = self.open_at(day)
        wanted = set(deployment_ids) if len(deployment_ids) != len(self.order) else None
        start = 0 if after is None else bisect.bisect_right(found, (after[0], after[1], float("inf")))
        built = self._rows[day]                       # records of the day, as they are asked for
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
                row = built[index] = self.row(deployment, advisory, opened, deployment.at(day)[2], day)
            rows.append(row)
        return {"exposures": rows, "has_more": False}

    def weight(self, deployment: Deployment, advisory_id: str, day: int) -> int:
        """An open exposure's weight on `day` (spec §11), with the current criticality."""
        advisory = self.advisories[advisory_id]
        late = day > deployment.exposures[advisory_id] + advisory.days
        return (deployment.criticality * advisory.severity
                * (EXPLOITED if advisory.flagged(day) else 1) * (OVERDUE if late else 1))

    def summary(self, day: int | None = None) -> dict:
        """`GET /summary` (spec §11), as of the highest accepted day, or as of the end of a
        past `day` (stage 3)."""
        if day is None or day >= self.day:
            day = self.day if day is None else day
            pairs = ((d, a, opened) for d in self.order
                     for a, opened in self.deployments[d].exposures.items())
            criticality = {d: self.deployments[d].criticality for d in self.order}
        else:
            pairs = self.open_at(day)
            criticality = {d: self.deployments[d].at(day)[0] for d in self.order}
        count, overdue, exploited, risk = 0, 0, 0, 0
        advisories = self.advisories
        for deployment_id, advisory_id, opened in pairs:
            advisory = advisories[advisory_id]
            late = day > opened + advisory.days
            flagged = advisory.flagged(day)
            count += 1
            overdue += late
            exploited += flagged
            risk += (criticality[deployment_id] * advisory.severity
                     * (EXPLOITED if flagged else 1) * (OVERDUE if late else 1))
        return {"day": day, "open_exposures": count, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}


def bound(kind: str, text) -> tuple | None:
    """A range bound's version key, or None for an open bound."""
    return None if text is None else versions.key(kind, text)

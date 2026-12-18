"""The service's state and its operations (spec §1, §3, §5–§11), in memory, without I/O.

Every operation checks the state it needs before it changes anything: a `Refusal` leaves
the state as it was. Operations take bodies that `validate` has already accepted.
"""
from __future__ import annotations

import bisect

from . import versions
from .catalog import Package

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))       # spec §9: severity floor, days to fix
EXPLOITED, OVERDUE = 10, 5                             # spec §11


class Refusal(Exception):
    """A request the state refuses: an HTTP status and an error code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def fix_by(opened_day: int, severity: int) -> int:
    """The fix-by day of an exposure opened on `opened_day` (spec §9)."""
    return opened_day + next(days for floor, days in BANDS if severity >= floor)


class Deployment:  # pylint: disable=too-few-public-methods
    """A deployment as reset, changed and scanned."""

    def __init__(self, row: dict):
        self.deployment_id = row["deployment_id"]
        self.team_id = row["team_id"]
        self.criticality = row["criticality"]
        self.windows = list(row["windows"])
        # (ecosystem, package) -> (version text as the latest scan wrote it, version key)
        self.running: dict[tuple[str, str], tuple[str, tuple]] = {}
        self.last_scan_day: int | None = None
        self.exposures: dict[str, int] = {}            # advisory id -> opened day
        self.freezes: list[tuple[int, int]] = []       # (from, until), stage 2
        self._order: list[str] | None = None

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

    def record(self) -> dict:
        """`GET /deployments/{id}`'s record (spec §8)."""
        return {"deployment_id": self.deployment_id, "team_id": self.team_id,
                "criticality": self.criticality, "windows": list(self.windows),
                "packages": [{"ecosystem": e, "package": p, "version": self.running[e, p][0]}
                             for e, p in sorted(self.running)],
                "last_scan_day": self.last_scan_day}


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

    def record(self) -> dict:
        """The advisory as the API shows it (spec §7)."""
        return {"advisory_id": self.advisory_id, "ecosystem": self.ecosystem,
                "package": self.package,
                "ranges": self.ranges, "severity": self.severity,
                "likelihood": self.likelihood, "published_day": self.published_day,
                "exploited_day": self.exploited_day}


class State:  # pylint: disable=too-many-instance-attributes
    """Everything the service knows, rebuilt from a reset body and the requests after it."""

    def __init__(self, base: dict | None = None):
        base = base or {"teams": [], "deployments": []}
        self.day = 0                                     # the highest accepted day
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
        """`POST /releases`: a version written another way is the same release."""
        kind = body.get("ecosystem", "plain")
        version = versions.key(kind, body["version"])
        known = self.packages.get((kind, body["package"]))
        if known is not None and version in known.released:
            raise Refusal(409, "already_released", "that version is already released")
        self.package((kind, body["package"])).add_release(version, body["version"])
        return {"release": {"ecosystem": kind, "package": body["package"],
                            "version": body["version"], "day": body["day"]}}

    def released(self, body: dict) -> tuple[Package, tuple]:
        """The package and version key of the released version a body names, or
        `unknown_release`."""
        kind = body.get("ecosystem", "plain")
        version = versions.key(kind, body["version"])
        known = self.packages.get((kind, body["package"]))
        if known is None or version not in known.released:
            raise Refusal(409, "unknown_release", "that package and version are not released")
        return known, version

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
        ranges = [(None if r["introduced"] is None else versions.key(kind, r["introduced"]),
                   None if r["fixed"] is None else versions.key(kind, r["fixed"]))
                  for r in body["ranges"]]
        bit = package.add_advisory(body["advisory_id"], ranges)
        advisory = self.advisories[body["advisory_id"]] = Advisory(body, bit)
        for deployment_id in sorted(self.runs.get(advisory.key, ())):
            deployment = self.deployments[deployment_id]
            if package.mask(deployment.running[advisory.key][1]) & bit:
                deployment.open(advisory.advisory_id, body["day"])
        return {"advisory": advisory.record()}

    def exploit(self, advisory_id: str, body: dict) -> dict:
        """`POST /advisories/{id}/exploited`."""
        advisory = self.advisories[advisory_id]
        if advisory.exploited_day is not None:
            raise Refusal(409, "already_exploited", "that advisory is already flagged")
        advisory.exploited_day = body["day"]
        return {"advisory": advisory.record()}

    # ---- deployments (spec §8) -----------------------------------------------------------

    def scan(self, deployment_id: str, body: dict) -> dict:
        """`POST /deployments/{id}/scans`: what the deployment runs from now on, as the scan
        writes it, and the exposures that follow from it (spec §1 rules 1 and 2, §9)."""
        running = {}
        for entry in body["packages"]:
            package, version = self.released(entry)
            running[package.ecosystem, package.name] = (entry["version"], version)
        deployment = self.deployments[deployment_id]
        for key in deployment.running:
            self.runs[key].discard(deployment_id)
        for key in running:
            self.runs.setdefault(key, set()).add(deployment_id)
        deployment.running = running
        deployment.last_scan_day = body["day"]
        holding = set()
        for key, (_, version) in running.items():
            holding.update(self.packages[key].holding(version))
        for advisory_id in [a for a in deployment.exposures if a not in holding]:
            deployment.close(advisory_id)
        for advisory_id in sorted(holding):
            if advisory_id not in deployment.exposures:
                deployment.open(advisory_id, body["day"])
        return {"deployment": deployment.record()}

    def change(self, deployment_id: str, body: dict) -> dict:
        """`POST /deployments/{id}/changes`."""
        deployment = self.deployments[deployment_id]
        if "criticality" in body:
            deployment.criticality = body["criticality"]
        if "windows" in body:
            deployment.windows = list(body["windows"])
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

    # ---- reads (spec §9, §11) ------------------------------------------------------------

    def exposure(self, deployment: Deployment, advisory_id: str) -> dict:
        """One exposure record (spec §9)."""
        advisory = self.advisories[advisory_id]
        opened = deployment.exposures[advisory_id]
        due = opened + advisory.days
        return {"deployment_id": deployment.deployment_id, "advisory_id": advisory_id,
                "ecosystem": advisory.ecosystem, "package": advisory.package,
                "version": deployment.running[advisory.key][0],
                "opened_day": opened, "fix_by": due,
                "exploited": advisory.exploited_day is not None, "overdue": self.day > due}

    def list_exposures(self, deployment_ids: list[str], limit: int,
                       after: tuple[str, str] | None, kind: str | None = None) -> dict:
        """A page of open exposures of `deployment_ids` (sorted), in order (spec §9); only
        those of ecosystem `kind` when it is given (stage 2)."""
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

    def weight(self, deployment: Deployment, advisory_id: str, day: int) -> int:
        """An open exposure's weight on `day` (spec §11), with the current criticality."""
        advisory = self.advisories[advisory_id]
        exploited = advisory.exploited_day is not None and advisory.exploited_day <= day
        late = day > deployment.exposures[advisory_id] + advisory.days
        return (deployment.criticality * advisory.severity * (EXPLOITED if exploited else 1)
                * (OVERDUE if late else 1))

    def summary(self) -> dict:
        """`GET /summary` (spec §11), as of the highest accepted day."""
        day, count, overdue, exploited, risk = self.day, 0, 0, 0, 0
        advisories = self.advisories
        for deployment in self.deployments.values():
            weight = 0
            for advisory_id, opened in deployment.exposures.items():
                advisory = advisories[advisory_id]
                late = day > opened + advisory.days
                flagged = advisory.exploited_day is not None
                overdue += late
                exploited += flagged
                weight += (advisory.severity
                           * (EXPLOITED if flagged and advisory.exploited_day <= day else 1)
                           * (OVERDUE if late else 1))
            count += len(deployment.exposures)
            risk += deployment.criticality * weight
        return {"day": day, "open_exposures": count, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

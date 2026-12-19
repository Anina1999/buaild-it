"""A slow reference for stage 4's reads, written from the spec's sentences and the world's
account (`world_4.World.moment`, `rebuild`, `rows_at`), sharing no code with `app/state.py`.

It keeps the accepted requests in the order the service accepted them and works every read
out from scratch: what the service knew at the end of day K is the requests accepted before
the first accepted request with a day above K; requests count by moment, (day, acceptance
order); a deployment runs, at a moment, what its last scan up to it reported; an advisory
covers, at a moment, its last ranges up to it, nothing before its publication or from its
withdrawal on; an exposure runs from the moment rule 2 starts to hold until it stops.
"""
from __future__ import annotations

from app import versions

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


def days_to_fix(severity: int) -> int:
    return next(days for floor, days in BANDS if severity >= floor)


def key(kind: str, text):
    return None if text is None else versions.key(kind, text)


class Reference:  # pylint: disable=too-many-instance-attributes
    """The accepted requests of one service, and its reads worked out from them."""

    def __init__(self, reset: dict):
        self.rows = {r["deployment_id"]: r for r in reset["deployments"]}
        self.accepted: list[tuple[str, list, dict]] = []      # (name, ids, body), in order
        self.requires: dict[tuple, dict] = {}                  # package -> version key -> needs

    def add(self, name: str, ids: list, body: dict) -> None:
        """An accepted request (status below 300)."""
        self.accepted.append((name, ids, body))
        if name == "release":
            kind = body.get("ecosystem", "plain")
            self.requires.setdefault((kind, body["package"]), {})[key(kind, body["version"])] = [
                ((kind, r["package"]), key(kind, r["range"]["introduced"]),
                 key(kind, r["range"]["fixed"])) for r in body.get("requires", ())]

    # ---- what was known -------------------------------------------------------------------

    def highest(self) -> int:
        return max((b["day"] for _, _, b in self.accepted), default=0)

    def known(self, known: int | None) -> list[tuple[int, str, list, dict]]:
        """(acceptance number, name, ids, body) of the requests accepted before the first
        one with a day above `known` (all of them when `known` is None)."""
        seen = []
        top = 0
        for number, (name, ids, body) in enumerate(self.accepted):
            if known is not None and body["day"] > known and body["day"] > top:
                break
            top = max(top, body["day"])
            seen.append((number, name, ids, body))
        return seen

    # ---- the account ----------------------------------------------------------------------

    def account(self, seen):
        """`worked_out(seen)`, kept for the requests seen (a prefix of the accepted ones)."""
        memo = self.__dict__.setdefault("_accounts", {})
        if (len(self.accepted), len(seen)) not in memo:
            memo[len(self.accepted), len(seen)] = self.worked_out(seen)
        return memo[len(self.accepted), len(seen)]

    def worked_out(self, seen):  # pylint: disable=too-many-locals,too-many-branches
        """For each deployment: its scans by moment, and its exposures as spans
        (advisory, opened, closed or None); the advisories as told."""
        advisories: dict[str, dict] = {}
        scans: dict[str, list] = {}
        for number, name, ids, body in seen:
            moment = (body["day"], number)
            if name == "advise":
                kind = body.get("ecosystem", "plain")
                advisories[body["advisory_id"]] = {
                    "key": (kind, body["package"]), "published": body["day"],
                    "revisions": [(moment, [(key(kind, r["introduced"]), key(kind, r["fixed"]))
                                            for r in body["ranges"]], body["severity"])],
                    "gone": None, "exploited": None}
            elif name == "amend":
                advisory = advisories[ids[0]]
                kind, (ranges, severity) = advisory["key"][0], advisory["revisions"][-1][1:]
                if "ranges" in body:
                    ranges = [(key(kind, r["introduced"]), key(kind, r["fixed"])) for r in body["ranges"]]
                advisory["revisions"].append((moment, ranges, body.get("severity", severity)))
            elif name == "withdraw":
                advisories[ids[0]]["gone"] = moment
            elif name == "exploit":
                advisories[ids[0]]["exploited"] = body.get("since", body["day"])
            elif name == "scan":
                running = {}
                for entry in body["packages"]:
                    kind = entry.get("ecosystem", "plain")
                    running[(kind, entry["package"])] = (entry["version"], key(kind, entry["version"]))
                scans.setdefault(ids[0], []).append((moment, running))
        spans = {}
        for deployment_id, told in scans.items():
            told.sort(key=lambda s: s[0])
            ran = {k for _, running in told for k in running}
            moments = [(m, running, None) for m, running in told]
            for advisory_id, advisory in advisories.items():
                if advisory["key"] in ran:
                    moments += [(m, None, advisory_id) for m, *_ in advisory["revisions"]]
                    if advisory["gone"] is not None:
                        moments.append((advisory["gone"], None, advisory_id))
            moments.sort(key=lambda m: m[0])
            running, held, made, started = {}, {}, [], False
            for moment, scanned, changed in moments:
                if scanned is not None:
                    started, running = True, scanned
                    check = {a for a, adv in advisories.items() if adv["key"] in running} | set(held)
                elif not started:
                    continue
                else:
                    check = {changed}
                for advisory_id in sorted(check):
                    advisory = advisories[advisory_id]
                    version = running.get(advisory["key"])
                    ranges = covering(advisory, moment)
                    covers = version is not None and ranges is not None and any(
                        (low is None or version[1] >= low) and (high is None or version[1] < high)
                        for low, high in ranges)
                    if covers and advisory_id not in held:
                        held[advisory_id] = [advisory_id, moment[0], None]
                        made.append(held[advisory_id])
                    elif not covers and advisory_id in held:
                        held.pop(advisory_id)[2] = moment[0]
            spans[deployment_id] = made
        return advisories, scans, spans

    # ---- reads -----------------------------------------------------------------------------

    def exposures(self, day: int, known: int | None = None) -> list[dict]:
        """Every exposure open at the end of `day`, as known at the end of `known`."""
        seen = self.known(known)
        advisories, scans, spans = self.account(seen)
        rows = []
        for deployment_id in sorted(spans):
            snapshot = [running for moment, running in scans[deployment_id] if moment[0] <= day]
            for advisory_id, opened, closed in spans[deployment_id]:
                if not (opened <= day and (closed is None or closed > day)):
                    continue
                advisory = advisories[advisory_id]
                running = snapshot[-1]
                severity = [s for m, _, s in advisory["revisions"] if m[0] <= day][-1]
                due = opened + days_to_fix(severity)
                until = self.until(seen, deployment_id, advisory_id, day)
                rows.append({
                    "deployment_id": deployment_id, "advisory_id": advisory_id,
                    "ecosystem": advisory["key"][0], "package": advisory["key"][1],
                    "version": running[advisory["key"]][0], "via": self.via(running)[advisory["key"]],
                    "opened_day": opened, "fix_by": due,
                    "exploited": advisory["exploited"] is not None and advisory["exploited"] <= day,
                    "overdue": day > due and until is None, "accepted_until": until})
        return sorted(rows, key=lambda r: (r["deployment_id"], r["advisory_id"]))

    def summary(self, day: int, known: int | None = None) -> dict:
        """`GET /summary` of `day` as known at the end of `known`."""
        rows = self.exposures(day, known)
        seen = self.known(known)
        advisories = self.account(seen)[0]
        risk = 0
        for row in rows:
            if row["accepted_until"] is not None:
                continue
            severity = [s for m, _, s in advisories[row["advisory_id"]]["revisions"] if m[0] <= day][-1]
            risk += (self.criticality(seen, row["deployment_id"], day) * severity
                     * (10 if row["exploited"] else 1) * (5 if row["overdue"] else 1))
        return {"day": day, "open_exposures": len(rows), "overdue": sum(r["overdue"] for r in rows),
                "exploited_open": sum(r["exploited"] for r in rows), "risk": risk}

    def deployment(self, deployment_id: str, day: int) -> dict:
        """`GET /deployments/{id}?as_of=day`'s record."""
        seen = self.known(None)
        row = self.rows[deployment_id]
        criticality, windows = row["criticality"], row["windows"]
        for _, name, ids, body in seen:
            if name == "change" and ids[0] == deployment_id and body["day"] <= day:
                criticality = body.get("criticality", criticality)
                windows = body.get("windows", windows)
        _, scans, _ = self.account(seen)
        told = [(m, running) for m, running in scans.get(deployment_id, []) if m[0] <= day]
        running = told[-1][1] if told else {}
        return {"deployment_id": deployment_id, "team_id": row["team_id"],
                "criticality": criticality, "windows": list(windows),
                "packages": [{"ecosystem": e, "package": p, "version": running[e, p][0]}
                             for e, p in sorted(running)],
                "last_scan_day": max((m[0] for m, _ in told), default=None)}

    # ---- parts -----------------------------------------------------------------------------

    def criticality(self, seen, deployment_id: str, day: int) -> int:
        found = self.rows[deployment_id]["criticality"]
        for _, name, ids, body in seen:
            if name == "change" and ids[0] == deployment_id and body["day"] <= day:
                found = body.get("criticality", found)
        return found

    @staticmethod
    def until(seen, deployment_id: str, advisory_id: str, day: int) -> int | None:
        return max((b["until"] for _, name, _, b in seen if name == "accept"
                    and b["deployment_id"] == deployment_id and b["advisory_id"] == advisory_id
                    and b["day"] <= day <= b["until"]), default=None)

    def via(self, running: dict) -> dict:
        """Stage 3 "Top-level packages": for each package run, the names of the packages
        run that nothing run requires and that reach it by requirements."""
        edges = {k: [dep for dep, _, _ in self.requires.get(k, {}).get(v[1], []) if dep in running]
                 for k, v in running.items()}
        required = {dep for deps in edges.values() for dep in deps}
        found = {}
        for k in running:
            found[k] = sorted(top[1] for top in running if top not in required
                              and reaches(edges, top, k))
        return found


def reaches(edges: dict, start, goal) -> bool:
    stack, seen = [start], set()
    while stack:
        here = stack.pop()
        if here == goal:
            return True
        if here not in seen:
            seen.add(here)
            stack.extend(edges.get(here, ()))
    return False


def covering(advisory: dict, moment: tuple):
    """An advisory's ranges at `moment`, or None."""
    if advisory["gone"] is not None and advisory["gone"] <= moment:
        return None
    found = [ranges for m, ranges, _ in advisory["revisions"] if m <= moment]
    return found[-1] if found else None

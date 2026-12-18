"""Which upgrades go on a day's plan (spec §1 rules 3 and 4, §10, §14).

Both policies work on groups: a deployment windowed on the plan's day and a package it runs
on which it has an open exposure that some released newer version would close. Rule 3
allows one upgrade per group; rule 4 asks that an under-full plan leaves no group out.
So a plan takes `min(slots, groups)` groups, and a policy only decides which ones and to
which version.

`baseline` is spec §14's starting policy, read literally; it is the measuring stick of the
lab. `Regret` ranks each group by what leaving it until its next window would cost.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .catalog import Package
from .state import EXPLOITED, OVERDUE, Deployment, State, fix_by


@dataclass
class Group:
    """A deployment and a package it could be upgraded on today."""
    deployment: Deployment
    package: Package
    start: int        # index in package.order of the oldest release newer than the running one
    held: int         # bitmask of the advisories it is exposed to on this package


def groups(state: State, day: int) -> list[Group]:
    """Every group that has a closing upgrade on `day`, in (deployment, package) order."""
    found = []
    for deployment_id in state.order:
        deployment = state.deployments[deployment_id]
        if not deployment.exposures or not deployment.windowed(day):
            continue
        held: dict[str, int] = {}
        for advisory_id in deployment.exposures:
            advisory = state.advisories[advisory_id]
            held[advisory.package] = held.get(advisory.package, 0) | advisory.bit
        for name in sorted(held):
            package = state.packages[name]
            start = package.newer_index(package.released[deployment.running[name]])
            if held[name] & ~package.suffix_and(start):
                found.append(Group(deployment, package, start, held[name]))
    return found


def upgrade(group: Group, text: str) -> dict:
    """A plan's upgrade (spec §10)."""
    return {"deployment_id": group.deployment.deployment_id, "package": group.package.name,
            "version": text}


def ordered(upgrades: list[dict]) -> list[dict]:
    """A plan's upgrades in (deployment, package) order."""
    return sorted(upgrades, key=lambda u: (u["deployment_id"], u["package"]))


def baseline(state: State, day: int, slots: int) -> list[dict]:
    """Spec §14: open exposures a newer release would close, heaviest first on `day`; each
    adds an upgrade of its deployment and package, unless there is one, to the oldest newer
    release outside every range of that advisory."""
    listed = []
    for group in groups(state, day):
        closable = group.held & ~group.package.suffix_and(group.start)
        for advisory_id in group.package.ids(closable):
            weight = state.weight(group.deployment, advisory_id, day)
            listed.append((-weight, group.deployment.deployment_id, advisory_id, group))
    listed.sort(key=lambda row: row[:3])
    chosen: dict[tuple, dict] = {}
    for _, deployment_id, advisory_id, group in listed:
        if len(chosen) >= slots:
            break
        pair = (deployment_id, group.package.name)
        if pair in chosen:
            continue
        bit = state.advisories[advisory_id].bit
        for numbers, text in group.package.order[group.start:]:
            if not group.package.mask(numbers) & bit:
                chosen[pair] = upgrade(group, text)
                break
    return ordered(list(chosen.values()))


@dataclass
class Regret:  # pylint: disable=too-many-instance-attributes
    """Rank each group by the loss its best upgrade saves before the deployment's next
    window (plus `slack` days), net of the loss of exposures that upgrade would open.

    An unflagged advisory counts as `1 + 9 * min(1, lam * likelihood / 1000)` times its
    base weight. Each group tries the newest `cells` distinct closing versions; once
    `budget` seconds are spent the remaining groups try only the newest one. The defaults
    are the lab's choice (lab/RESULTS.md)."""
    slack: int = 6
    lam: float = 0.0
    cells: int = 32
    budget: float = 0.05

    def __call__(self, state: State, day: int, slots: int) -> list[dict]:
        started = time.monotonic()
        tables: dict = {}
        scored = []
        for group in groups(state, day):
            tries = self.cells if time.monotonic() - started < self.budget else 1
            value, text = self.best(state, group, day, tries, tables)
            scored.append((-value, group.deployment.deployment_id, group.package.name,
                           upgrade(group, text)))
        scored.sort(key=lambda row: row[:3])
        return ordered([row[3] for row in scored[:slots]])

    def best(self, state: State, group: Group, day: int, tries: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments
             tables: dict) -> tuple[float, str]:
        """The best closing upgrade of `group` and what it is worth. `tables` caches, for
        one plan, each package's per-advisory factors and new-exposure costs."""
        deployment, package = group.deployment, group.package
        horizon = gap(deployment.windows, day) + self.slack
        factor, band = self.factors(state, package, day, tables)
        fresh = tables.get((package.name, horizon))
        if fresh is None:      # an exposure the upgrade would open today, per unit of criticality
            fresh = tables[package.name, horizon] = [
                f * days(horizon, b) for f, b in zip(factor, band)]
        criticality = deployment.criticality
        held = [0.0] * len(factor)        # what each exposure held now costs if left open
        for index in bits(group.held):
            opened = deployment.exposures[package.advisories[index]]
            held[index] = criticality * factor[index] * days(horizon, opened + band[index] - day)
        held_cost, fresh_cost = held.__getitem__, fresh.__getitem__
        best, chosen, tried = None, None, 0
        for index, mask, text in package.distinct():
            if index < group.start:
                break
            closes = group.held & ~mask
            if not closes:
                continue
            tried += 1
            value = sum(map(held_cost, bits(closes)))                 - criticality * sum(map(fresh_cost, bits(mask & ~group.held)))
            if best is None or value > best:
                best, chosen = value, text
            if tried >= tries:
                break
        return best, chosen

    def factors(self, state: State, package: Package, day: int,
                tables: dict) -> tuple[list[float], list[int]]:
        """Per advisory of `package` (by bit): severity times the exploit factor, and the
        days from opening to the fix-by day."""
        found = tables.get(package.name)
        if found is None:
            advisories = [state.advisories[a] for a in package.advisories]
            found = tables[package.name] = (
                [a.severity * self.exploit(a, day) for a in advisories],
                [fix_by(0, a.severity) for a in advisories])
        return found

    def exploit(self, advisory, day: int) -> float:
        """The factor an advisory's exploitation is expected to put on its weight."""
        if advisory.exploited_day is not None and advisory.exploited_day <= day:
            return EXPLOITED
        return 1 + (EXPLOITED - 1) * min(1.0, self.lam * advisory.likelihood / 1000)


def gap(windows: list[int], day: int) -> int:
    """Days from `day` to the deployment's next window after it (1 to 7)."""
    return min((w - day - 1) % 7 + 1 for w in windows)


def days(horizon: int, until_due: int) -> int:
    """Weighted days of an exposure over `horizon` days from today, due `until_due` days
    from today: each day after the due day counts `OVERDUE` times."""
    late = max(0, min(horizon, horizon - 1 - until_due))
    return horizon + (OVERDUE - 1) * late


BYTE_BITS = [tuple(i for i in range(8) if value >> i & 1) for value in range(256)]


def bits(mask: int) -> list[int]:
    """The indices of the set bits of `mask` (a non-negative int)."""
    data = mask.to_bytes((mask.bit_length() + 7) // 8, "little")
    return [8 * k + i for k, value in enumerate(data) if value for i in BYTE_BITS[value]]


POLICY = Regret()

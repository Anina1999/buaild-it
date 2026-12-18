"""Which upgrades go on a day's plan (spec §1 rules 3 and 4, §10, §14; stage 2 "Plans").

A group is a deployment windowed and not frozen on the plan's day, and a package it runs on
which it has an open exposure that some live (not yanked) newer release would close. Rule 3
allows one upgrade per group. Slots are counted as stage 2 says: a `plain` upgrade takes a
slot of its own; the upgrades of one other package to one version share a slot. Rule 4 asks
that a plan using fewer than `slots` slots leaves no group out.

`baseline` is stage 2's starting policy, read literally; it is the lab's measuring stick.
`Regret` values each group's closing versions by what leaving it until its next window would
cost, and fills slots with the most valuable: a plain group, or one package's version with
every deployment it helps.
"""
from __future__ import annotations

import heapq
import time
from dataclasses import dataclass

from .catalog import Package
from .state import EXPLOITED, OVERDUE, Deployment, State

HORIZON = 28            # days the next unfrozen window is looked for


@dataclass
class Group:
    """A deployment and a package it could be upgraded on today."""
    deployment: Deployment
    package: Package
    start: int        # index in package.live() of the oldest live release newer than the running one
    held: int         # bitmask of the advisories it is exposed to on this package

    @property
    def shared(self) -> bool:
        """Whether its upgrades share a slot with other deployments' to the same version."""
        return self.package.ecosystem != "plain"


def groups(state: State, day: int) -> list[Group]:
    """Every group that has a closing upgrade on `day`, in (deployment, package) order."""
    found = []
    for deployment_id in state.order:
        deployment = state.deployments[deployment_id]
        if not deployment.exposures or not deployment.windowed(day) or deployment.frozen(day):
            continue
        held: dict[tuple, int] = {}
        for advisory_id in deployment.exposures:
            advisory = state.advisories[advisory_id]
            held[advisory.key] = held.get(advisory.key, 0) | advisory.bit
        for key in sorted(held):
            package = state.packages[key]
            start = package.newer_index(deployment.running[key][1])
            if held[key] & ~package.suffix_and(start):
                found.append(Group(deployment, package, start, held[key]))
    return found


def upgrade(group: Group, text: str) -> dict:
    """A plan's upgrade (stage 2): the release named as it was released."""
    return {"deployment_id": group.deployment.deployment_id,
            "ecosystem": group.package.ecosystem, "package": group.package.name,
            "version": text}


def ordered(upgrades: list[dict]) -> list[dict]:
    """A plan's upgrades in (deployment, ecosystem, package) order."""
    return sorted(upgrades, key=lambda u: (u["deployment_id"], u["ecosystem"], u["package"]))


def baseline(state: State, day: int, slots: int) -> list[dict]:
    """Stage 2's starting policy: open exposures a live newer release would close, heaviest
    first on `day`, the whole list walked; each adds an upgrade of its deployment and
    package, unless there is one, to the oldest live newer release outside every range of
    that advisory that keeps the plan within `slots` slots, or is passed over."""
    listed = []
    for group in groups(state, day):
        closable = group.held & ~group.package.suffix_and(group.start)
        for advisory_id in group.package.ids(closable):
            weight = state.weight(group.deployment, advisory_id, day)
            listed.append((-weight, group.deployment.deployment_id, advisory_id, group))
    listed.sort(key=lambda row: row[:3])
    chosen: dict[tuple, dict] = {}
    shared: set[tuple] = set()          # (ecosystem, package, version key) already in the plan
    used = 0
    for _, deployment_id, advisory_id, group in listed:
        pair = (deployment_id, group.package.ecosystem, group.package.name)
        if pair in chosen:
            continue
        bit = state.advisories[advisory_id].bit
        for key, text in group.package.live()[group.start:]:
            if group.package.mask(key) & bit:
                continue
            slot = (group.package.ecosystem, group.package.name, key)
            cost = 0 if group.shared and slot in shared else 1
            if used + cost <= slots:
                chosen[pair] = upgrade(group, text)
                used += cost
                if group.shared:
                    shared.add(slot)
                break
    return ordered(list(chosen.values()))


@dataclass
class Regret:  # pylint: disable=too-many-instance-attributes
    """Value each group's closing versions by the loss the upgrade saves before the
    deployment's next unfrozen window (plus `slack` days), net of the loss of exposures the
    version would open. Then take slots best first: a plain group is worth its best
    version; a version of a shared package is worth the sum of what it saves on every
    uncovered deployment it helps, and takes all of them in one slot.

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
        found = groups(state, day)
        options = []
        for group in found:
            tries = self.cells if time.monotonic() - started < self.budget else 1
            options.append(self.options(state, group, day, tries, tables))
        return ordered(select(found, options, slots))

    def options(self, state: State, group: Group, day: int, tries: int,  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
                tables: dict) -> list[tuple]:
        """(value, version key, version text) of the newest `tries` distinct closing live
        versions of `group`. `tables` caches, for one plan, each package's per-advisory
        factors and new-exposure costs."""
        deployment, package = group.deployment, group.package
        horizon = gap(deployment, day) + self.slack
        factor, band = self.factors(state, package, day, tables)
        fresh = tables.get((package.ecosystem, package.name, horizon))
        if fresh is None:      # an exposure the upgrade would open today, per unit of criticality
            fresh = tables[package.ecosystem, package.name, horizon] = [
                f * days(horizon, b) for f, b in zip(factor, band)]
        criticality = deployment.criticality
        held = [0.0] * len(factor)        # what each exposure held now costs if left open
        for index in bits(group.held):
            opened = deployment.exposures[package.advisories[index]]
            held[index] = criticality * factor[index] * days(horizon, opened + band[index] - day)
        held_cost, fresh_cost = held.__getitem__, fresh.__getitem__
        found = []
        for index, mask, key, text in package.distinct():
            if index < group.start:
                break
            closes = group.held & ~mask
            if not closes:
                continue
            value = sum(map(held_cost, bits(closes))) \
                - criticality * sum(map(fresh_cost, bits(mask & ~group.held)))
            found.append((value, key, text))
            if len(found) >= tries:
                break
        return found

    def factors(self, state: State, package: Package, day: int,
                tables: dict) -> tuple[list[float], list[int]]:
        """Per advisory of `package` (by bit): severity times the exploit factor, and the
        days from opening to the fix-by day."""
        found = tables.get((package.ecosystem, package.name))
        if found is None:
            advisories = [state.advisories[a] for a in package.advisories]
            found = tables[package.ecosystem, package.name] = (
                [a.severity * self.exploit(a, day) for a in advisories],
                [a.days for a in advisories])
        return found

    def exploit(self, advisory, day: int) -> float:
        """The factor an advisory's exploitation is expected to put on its weight."""
        if advisory.exploited_day is not None and advisory.exploited_day <= day:
            return EXPLOITED
        return 1 + (EXPLOITED - 1) * min(1.0, self.lam * advisory.likelihood / 1000)


def select(found: list[Group], options: list[list[tuple]], slots: int) -> list[dict]:  # pylint: disable=too-many-locals
    """Fill up to `slots` slots, best value first, until every group is upgraded (rule 4).

    An option is a plain group with its best version, or a shared package's version: worth
    the sum of the positive values of its uncovered groups and covering them all, or, when
    none is positive, worth the best single value and covering that group. Once a shared
    version is in the plan, more groups join it for no slot."""
    uncovered = set(range(len(found)))
    members: dict[tuple, list] = {}          # (ecosystem, package, key) -> [(value, group)]
    texts: dict[tuple, str] = {}
    heap: list = []
    for index, (group, choices) in enumerate(zip(found, options)):
        if group.shared:
            for value, key, text in choices:
                slot = (group.package.ecosystem, group.package.name, key)
                members.setdefault(slot, []).append((value, index))
                texts[slot] = text
        else:
            value, _, text = max(choices, key=lambda c: c[0])
            heapq.heappush(heap, (-value, group.package.ecosystem, group.package.name, text,
                                  group.deployment.deployment_id, 0, index))
    stamps: dict[tuple, int] = {}
    taken: set[tuple] = set()

    def worth(slot: tuple):
        """(value, the groups it covers) of a shared version now, or None."""
        waiting = [(v, i) for v, i in members[slot] if i in uncovered]
        if not waiting:
            return None
        helped = [i for v, i in waiting if v > 0]
        if helped and slot not in taken:
            return sum(v for v, _ in waiting if v > 0), helped
        best = max(waiting, key=lambda m: (m[0], -m[1]))
        return best[0], [best[1]]

    def push(slot: tuple) -> None:
        stamps[slot] = stamps.get(slot, 0) + 1
        now = worth(slot)
        if now is not None:
            heapq.heappush(heap, (-now[0], slot[0], slot[1], texts[slot], "", stamps[slot],
                                  slot))

    for slot in members:
        push(slot)
    upgrades, used = [], 0
    while heap and uncovered:
        _, _, _, text, _, stamp, item = heapq.heappop(heap)
        if isinstance(item, int):                       # a plain group
            if used < slots:
                used += 1
                uncovered.discard(item)
                upgrades.append(upgrade(found[item], text))
            continue
        cost = 0 if item in taken else 1
        now = worth(item) if stamp == stamps[item] else None
        if now is None or used + cost > slots:
            continue
        used += cost
        taken.add(item)
        touched = {item}
        for index in now[1]:
            uncovered.discard(index)
            upgrades.append(upgrade(found[index], text))
            touched.update((item[0], item[1], key) for _, key, _ in options[index])
        for slot in touched:
            push(slot)
    return upgrades


def gap(deployment: Deployment, day: int) -> int:
    """Days from `day` to the deployment's next window after it on which it is not frozen
    (at most `HORIZON`)."""
    for ahead in range(1, HORIZON + 1):
        if deployment.windowed(day + ahead) and not deployment.frozen(day + ahead):
            return ahead
    return HORIZON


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

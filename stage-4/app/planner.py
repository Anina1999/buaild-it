"""Which upgrades go on a day's plan (spec §1 rules 3 and 4, §10, §14; stage 2 "Plans";
stage 3 "Plans").

A group is a deployment windowed and not frozen on the plan's day, and a package it runs on
which it has an open exposure that some live (not yanked) newer release would close. Rule 3
allows one upgrade per deployment and package, and (stage 3) a deployment's upgrades must
leave every requirement on or of a moved package holding (`bundles`). Slots are counted as
stage 2 says: a `plain` upgrade takes a slot of its own; the upgrades of one other package
to one version share a slot. Rule 4: a plan using fewer than `slots` slots leaves no group
that a set of its deployment's upgrades, allowed together, would close.

`baseline` is stage 3's starting policy, read literally; it is the lab's measuring stick.
`Regret` values each group's sets by what leaving it until its next window would cost, and
takes the most valuable per slot first.
"""
from __future__ import annotations

import bisect
import heapq
import time
from dataclasses import dataclass, field

from .bundles import GaveUp, Moves, broken, broken_by, complete, fewest, newer
from .catalog import Package
from .state import EXPLOITED, OVERDUE, Deployment, State, inside

HORIZON = 28            # days the next unfrozen window is looked for


@dataclass
class Group:
    """A deployment and a package it could be upgraded on today."""
    deployment: Deployment
    package: Package
    start: int        # index in package.live() of the oldest live release newer than the running one
    held: int         # bitmask of the advisories it is exposed to on this package
    key: tuple[str, str] = field(init=False)      # the package's (ecosystem, name)

    def __post_init__(self):
        self.key = (self.package.ecosystem, self.package.name)


def groups(state: State, day: int, masks: dict | None = None) -> list[Group]:
    """Every group that has a closing upgrade on `day` for an exposure not accepted on
    `day` (stage 4), in (deployment, package) order; each deployment's `held_masks` that
    were read go into `masks`."""
    found = []
    for deployment_id in state.order:
        deployment = state.deployments[deployment_id]
        if not deployment.exposures or not deployment.windowed(day) or deployment.frozen(day):
            continue
        held_now = held_masks(state, deployment, day)
        if masks is not None:
            masks[deployment_id] = held_now
        for key, held in sorted(held_now.items()):
            package = state.packages[key]
            start = package.newer_index(deployment.running[key][1])
            if held & ~package.suffix_and(start):
                found.append(Group(deployment, package, start, held))
    return found


def held_masks(state: State, deployment: Deployment, day: int | None = None) -> dict[tuple, int]:
    """(ecosystem, package) -> bitmask of the advisories the deployment is exposed to; with
    `day`, only the exposures not accepted on `day` (stage 4: no plan owes them)."""
    held: dict[tuple, int] = {}
    accepted = day is not None and deployment.deployment_id in state.accepting
    for advisory_id in deployment.exposures:
        if accepted and state.accepted_until(deployment.deployment_id, advisory_id, day) is not None:
            continue
        advisory = state.advisories[advisory_id]
        held[advisory.key] = held.get(advisory.key, 0) | advisory.bit
    return held


class Plan:
    """The upgrades chosen so far and the slots they take."""

    def __init__(self, slots: int):
        self.slots, self.used = slots, 0
        self.moves: dict[str, Moves] = {}        # deployment -> its moves
        self.shared: set[tuple] = set()          # (ecosystem, package, version key) in the plan

    def fixed(self, deployment: Deployment) -> Moves:
        """The deployment's moves in the plan."""
        return self.moves.get(deployment.deployment_id, {})

    def cost(self, extra: Moves) -> int:
        """The slots `extra` would add (stage 2 "Plans")."""
        added, new = 0, set()
        for key, (version, _) in extra.items():
            if key[0] == "plain":
                added += 1
            elif (*key, version) not in self.shared and (*key, version) not in new:
                new.add((*key, version))
                added += 1
        return added

    def fits(self, extra: Moves) -> bool:
        """Whether `extra` keeps the plan within its slots."""
        return self.used + self.cost(extra) <= self.slots

    def add(self, deployment: Deployment, extra: Moves) -> set[tuple]:
        """Add `extra` to the deployment's moves; the shared slots it opened."""
        self.used += self.cost(extra)
        opened = {(*key, version) for key, (version, _) in extra.items()
                  if key[0] != "plain"} - self.shared
        self.shared |= opened
        self.moves.setdefault(deployment.deployment_id, {}).update(extra)
        return opened

    def upgrades(self) -> list[dict]:
        """The plan's upgrades, named as released, in (deployment, ecosystem, package) order."""
        return [{"deployment_id": deployment_id, "ecosystem": key[0], "package": key[1],
                 "version": text}
                for deployment_id in sorted(self.moves)
                for key, (_, text) in sorted(self.moves[deployment_id].items())]


def closers(group: Group, bit: int) -> list[tuple]:
    """(version key, text) of the live releases newer than the running one outside the
    advisory of `bit`, oldest first."""
    return [(version, text) for version, text in group.package.live()[group.start:]
            if not group.package.mask(version) & bit]


def baseline(state: State, day: int, slots: int) -> list[dict]:  # pylint: disable=too-many-locals
    """Stage 3's starting policy. Open exposures a live newer release would close, heaviest
    first on `day`. A walk adds, for the first exposure whose package the plan does not move
    yet, an upgrade to the oldest closing release that rule 3 allows to join the plan, and
    starts again. When a whole walk adds nothing, the first exposure that a set of its
    deployment's upgrades would close, allowed together, gets such a set with the fewest
    upgrades, and the walk starts again. It stops when neither adds."""
    listed = []
    for group in groups(state, day):
        closable = group.held & ~group.package.suffix_and(group.start)
        for advisory_id in group.package.ids(closable):
            weight = state.weight(group.deployment, advisory_id, day)
            listed.append((-weight, group.deployment.deployment_id, advisory_id, group))
    listed.sort(key=lambda row: row[:3])
    plan = Plan(slots)
    while True:
        added = False
        for _, _, advisory_id, group in listed:
            fixed = plan.fixed(group.deployment)
            if group.key in fixed:
                continue
            for move in closers(group, state.advisories[advisory_id].bit):
                extra = {group.key: move}
                if plan.fits(extra) and broken(state, group.deployment, {**fixed, **extra}) is None:
                    plan.add(group.deployment, extra)
                    added = True
                    break
            if added:
                break
        if added:
            continue
        for _, _, advisory_id, group in listed:
            fixed = plan.fixed(group.deployment)
            if group.key in fixed:
                continue
            sets = [found for move in closers(group, state.advisories[advisory_id].bit)
                    if (found := fewest(state, group.deployment, fixed, {group.key: move},
                                        plan.fits)) is not None]
            if sets:
                best = min(sets, key=lambda s: (len(s), sorted((k, t) for k, (_, t) in s.items())))
                plan.add(group.deployment, best)
                added = True
                break
        if not added:
            return plan.upgrades()


@dataclass
class Regret:  # pylint: disable=too-many-instance-attributes
    """Value each group's sets by the loss they save before the deployment's next unfrozen
    window (plus `slack` days), net of the loss of exposures the new versions would open,
    summed over the set's moves. Take sets best first: a positive set that costs no slot
    (it joins shared slots already in the plan), then the most valuable per slot, and,
    while slots remain, every other group a set still closes (rule 4).

    An unflagged advisory counts as `1 + 9 * min(1, lam * likelihood / 1000)` times its
    base weight. Each group values sets seeded by its newest `cells` distinct closing
    versions; once `budget` seconds are spent, only the newest; a search for value tries
    at most `nodes` partial sets; groups are estimated (each by its newest `glance`
    closing versions) for `glimpse` seconds and chosen by value until `stop` seconds (a
    group not estimated by then is left to the sweep). Then, while the plan has slots left,
    every uncovered group with a single closing move that is allowed and fits gets one,
    whatever the clock; whether a group has a set of several moves is decided exactly,
    over every closing release, until `limit` seconds, the one case where a plan could
    leave a set out. The defaults are the lab's choice (lab/RESULTS.md)."""
    slack: int = 6
    lam: float = 0.0
    cells: int = 32
    glance: int = 3           # closing versions a group's first estimate looks at
    budget: float = 0.05
    nodes: int = 200          # partial sets a search for value may try
    glimpse: float = 0.2      # seconds after which no more groups are estimated
    stop: float = 0.3         # seconds after which choosing by value ends
    limit: float = 0.8        # seconds after which rule 4 stops searching for sets (the one risk)

    def __call__(self, state: State, day: int, slots: int) -> list[dict]:
        return Selection(self, state, day, slots).run()

    def exploit(self, advisory, day: int) -> float:
        """The factor an advisory's exploitation is expected to put on its weight."""
        if advisory.flagged(day):
            return EXPLOITED
        return 1 + (EXPLOITED - 1) * min(1.0, self.lam * advisory.likelihood / 1000)


class Selection:  # pylint: disable=too-many-instance-attributes
    """One plan of `Regret`: groups, their best sets, a heap of them, and the plan."""

    def __init__(self, policy: Regret, state: State, day: int, slots: int):
        self.policy, self.state, self.day = policy, state, day
        self.plan = Plan(slots)
        self.started = time.monotonic()
        self.held: dict[str, dict] = {}
        self.found = groups(state, day, self.held)
        self.of_deployment: dict[str, list[int]] = {}
        for index, group in enumerate(self.found):
            self.of_deployment.setdefault(group.deployment.deployment_id, []).append(index)
        self.uncovered = set(range(len(self.found)))
        self.stamps = [0] * len(self.found)
        self.heap: list = []
        self.users: dict[tuple, set[int]] = {}      # shared slot -> groups whose best set uses it
        self.waiting: set[int] = set()              # groups with no set that fits now
        self.factors: dict[tuple, tuple] = {}
        self.fresh: dict[tuple, list] = {}
        self.sets: dict[tuple, tuple] = {}          # a seed's set (or None), and the slots used then
        # group -> (value, moves, exact, the deployment's moves then) when last valued
        self.chosen: dict[int, tuple | None] = {}
        self.closers: dict[int, list] = {}          # group -> its closing releases and their slots
        self.moves_of: dict[int, list] = {}         # group -> each closing release as a move
        self.versions: dict[int, list] = {}         # group -> those releases' version keys
        self.no_single: dict[int, int] = {}         # group -> deployment moves it had no single for
        self.no_set: dict[int, tuple] = {}          # group -> (moves, used, shared) it had no set for
        # (group, version) -> (a requirement it breaks, its other package, in the plan then)
        self.problems: dict[tuple, tuple] = {}
        self.gains: dict[tuple, float] = {}         # shared slot -> positive values that use it
        self.horizons: dict[str, int] = {}          # deployment -> days its sets are valued over
        self.wholes: dict[str, dict] = {}           # deployment -> held masks, accepted included

    def run(self) -> list[dict]:
        """Fill the plan: first by value (groups ranked by an estimate, a group's exact set
        searched when it reaches the top of the heap) until the heap is empty or `stop`;
        then, while slots remain, rule 4's sweep adds any set that closes an uncovered
        group: every single move, whatever the clock, and sets until `limit`."""
        for index in range(len(self.found)):
            if time.monotonic() - self.started > self.policy.glimpse:
                self.waiting.update(range(index, len(self.found)))    # left to the sweep
                break
            self.evaluate(index, exact=False)
        self.drain()
        self.sweep()
        return self.plan.upgrades()

    def sweep(self) -> None:
        """Rule 4: while the plan has slots left, close every uncovered group that still
        can be, whatever the value: first every single move that is allowed and fits, to
        the end whatever the clock, then the exact search for sets over every closing
        release, oldest first, until `limit`, going back to single moves after each set it
        adds. A group found to have no single move, or no set, is not searched again while
        its deployment's moves and the plan's slots are as they were."""
        until = self.started + self.policy.limit
        while self.plan.used < self.plan.slots:
            if self.singles():
                continue
            if not self.sets_until(until):
                return

    def singles(self) -> bool:
        """Add a single closing move for each uncovered group that has one allowed and
        fitting; whether any was added."""
        added = False
        for index in sorted(self.uncovered):
            if index not in self.uncovered or self.plan.used >= self.plan.slots:
                continue
            group = self.found[index]
            fixed = self.plan.fixed(group.deployment)
            signature = self.signature(index)
            if self.no_single.get(index) == signature:
                continue
            moves, at, taken = self.closing_moves(index), 0, False
            while at < len(moves):
                release = moves[at][group.key]
                problem = self.problem(index, release, fixed)
                if problem is None:
                    self.take(index, moves[at])
                    added = taken = True
                    break
                holder, dep, low, high = problem
                at += 1
                if dep == group.key and holder != group.key:
                    # A package that keeps its version in this check requires this one inside
                    # [low, high): the moves are oldest first, so none from `high` on is
                    # allowed, and none below `low`.
                    if high is not None and release[0] >= high:
                        break
                    if low is not None and release[0] < low:
                        at = max(at, bisect.bisect_left(self.versions_of(index), low))
            if not taken:
                self.no_single[index] = signature
        return added

    def problem(self, index: int, release: tuple, fixed: Moves) -> tuple | None:
        """A requirement that moving the group's package to `release` beside the plan's
        `fixed` moves for its deployment breaks, or None (`bundles.broken_by`). One found
        before is still broken while the other package it names has not joined the plan
        since: the plan's moves are only ever added, so neither version it reads changed."""
        group = self.found[index]
        known = self.problems.get((index, release[0]))
        if known is not None:
            problem, other, moved = known
            if (other in fixed) == moved:
                return problem
        problem = broken_by(self.state, group.deployment, fixed, group.key, release)
        if problem is not None:
            other = problem[1] if problem[0] == group.key else problem[0]
            self.problems[index, release[0]] = (problem, other, other in fixed)
        return problem

    def mendable(self, index: int, move: Moves, fixed: Moves) -> bool:
        """Whether a requirement the single `move` leaves broken could be mended at all: by a
        newer release of the required package inside its range, or by a newer release of
        the requiring one. When neither exists, no set with this seed does: every set that
        holds the seed must mend that requirement."""
        group = self.found[index]
        problem = self.problem(index, move[group.key], fixed)
        if problem is None:
            return True
        holder, dep, low, high = problem
        if dep not in move and any(inside(version, low, high) for version, _ in
                                   newer(self.state, group.deployment, dep, fixed)):
            return True
        return holder not in move and bool(newer(self.state, group.deployment, holder, fixed))

    def sets_until(self, until: float) -> bool:
        """Add the first set the exact search finds for an uncovered group, unless `until`
        passes first; whether one was added."""
        for index in sorted(self.uncovered):
            group = self.found[index]
            fixed = self.plan.fixed(group.deployment)
            tried = (self.signature(index), self.plan.used, len(self.plan.shared))
            if self.no_set.get(index) == tried:
                continue
            for move in self.closing_moves(index):
                if time.monotonic() > until:
                    return False
                if not self.mendable(index, move, fixed):
                    continue
                try:
                    found = complete(self.state, group.deployment, fixed, move, self.plan.fits,
                                     until=until)
                except GaveUp:
                    return False
                if found is not None:
                    self.take(index, found)
                    return True
            self.no_set[index] = tried
        return False

    def versions_of(self, index: int) -> list[tuple]:
        """The version keys of the group's closing moves, in their order (while slots are
        left)."""
        found = self.versions.get(index)
        if found is None:
            group = self.found[index]
            found = self.versions[index] = [move[group.key][0] for move in self.closing_moves(index)]
        return found

    def closing_moves(self, index: int) -> list[Moves]:
        """The group's single moves that close one of its exposures and fit, oldest first."""
        group = self.found[index]
        found = self.closers.get(index)
        if found is None:
            package = group.package
            found = self.closers[index] = [
                (move, (*group.key, move[0])) for move, mask in
                zip(package.live()[group.start:], package.live_masks()[group.start:])
                if group.held & ~mask]
        if self.plan.used < self.plan.slots:
            every = self.moves_of.get(index)
            if every is None:
                every = self.moves_of[index] = [{group.key: move} for move, _ in found]
            return every
        plain = group.key[0] == "plain"
        return [{group.key: move} for move, slot in found if not plain and slot in self.plan.shared]

    def take(self, index: int, extra: Moves) -> set[tuple]:
        """Add the group's set to the plan; the shared slots it opened."""
        group = self.found[index]
        opened = self.plan.add(group.deployment, extra)
        for other in self.of_deployment[group.deployment.deployment_id]:
            if self.found[other].key in extra:
                self.choose(other, None)
                self.uncovered.discard(other)
        return opened

    # ---- the heap ------------------------------------------------------------------------

    def late(self) -> bool:
        """Whether choosing by value is over (`stop`)."""
        return time.monotonic() - self.started > self.policy.stop

    def signature(self, index: int) -> int:
        """How many moves the plan holds for the group's deployment: moves are only ever
        added, so the count names the moves."""
        return len(self.plan.fixed(self.found[index].deployment))

    def evaluate(self, index: int, exact: bool) -> None:
        """Value the group now (its exact best set, or an estimate) and push it, or mark it
        waiting when nothing fits."""
        self.stamps[index] += 1
        self.waiting.discard(index)
        if index not in self.uncovered:
            return
        found = self.best(index) if exact else self.estimate(index)
        self.choose(index, None if found is None else (*found, exact, self.signature(index)))
        if found is None:
            self.waiting.add(index)
            return
        self.push(index)

    def choose(self, index: int, chosen: tuple | None) -> None:
        """Record the group's chosen set, keeping each shared slot's total of the positive
        values of the uncovered groups whose chosen set uses it."""
        for slot, value in self.slots_of(index):
            self.gains[slot] -= value
        if chosen is None:
            self.chosen.pop(index, None)
        else:
            self.chosen[index] = chosen
        for slot, value in self.slots_of(index):
            self.gains[slot] = self.gains.get(slot, 0.0) + value

    def slots_of(self, index: int) -> list[tuple]:
        """(shared slot, value) for each shared slot the group's chosen set uses, while the
        group is uncovered and its value positive."""
        chosen = self.chosen.get(index)
        if chosen is None or chosen[0] <= 0 or index not in self.uncovered:
            return []
        return [((*key, version), chosen[0]) for key, (version, _) in chosen[1].items()
                if key[0] != "plain"]

    def push(self, index: int) -> None:
        """Push the group's chosen set (or estimate), ranked by value per slot. A set that
        opens a shared slot is also worth what the other uncovered deployments whose best
        set uses that slot would gain by joining it for free."""
        value, extra, exact, _ = self.chosen[index]
        cost = self.plan.cost(extra)
        joining = 0.0
        for key, (version, _) in extra.items():
            if key[0] == "plain":
                continue
            slot = (*key, version)
            self.users.setdefault(slot, set()).add(index)
            if slot not in self.plan.shared:
                joining += self.gains.get(slot, 0.0) - max(value, 0.0)
        if cost == 0 and value > 0:
            rank = (0, -value)
        elif value + joining > 0:
            rank = (1, -(value + joining) / cost)
        else:
            rank = (2, -value / max(cost, 1))
        group = self.found[index]
        heapq.heappush(self.heap, (rank, group.deployment.deployment_id, group.key,
                                   self.stamps[index], index, exact))

    def drain(self) -> None:
        """Take sets from the heap, best first. An estimate, or a set valued before its
        deployment's moves changed, is searched again and pushed back instead."""
        while self.heap:
            if self.late():
                self.heap.clear()                     # leave the rest of the time to rule 4
                return
            _, _, _, stamp, index, _ = heapq.heappop(self.heap)
            if stamp != self.stamps[index] or index not in self.uncovered:
                continue
            _, extra, exact, signature = self.chosen[index]
            if not exact:
                self.evaluate(index, exact=True)
                continue
            if signature != self.signature(index) or not self.plan.fits(extra):
                self.evaluate(index, exact=False)      # estimates offer only what fits
                continue
            opened = self.take(index, extra)
            cheaper = set()
            for slot in opened:
                cheaper |= self.users.get(slot, set())
            for other in sorted(cheaper & self.uncovered):
                if self.chosen.get(other) is not None:
                    self.stamps[other] += 1
                    self.push(other)
            if opened and self.plan.used < self.plan.slots:
                for other in sorted(self.waiting & self.uncovered):
                    if self.late():
                        break
                    self.evaluate(other, exact=True)

    # ---- values --------------------------------------------------------------------------

    def estimate(self, index: int) -> tuple[float, Moves] | None:
        """(value, the single move) of the group's best closing move that fits on its own,
        among the newest `glance` distinct closing versions; None when none fits."""
        group = self.found[index]
        best, tried = None, 0
        for position, mask, version, text in group.package.distinct():
            if position < group.start:
                break
            move = {group.key: (version, text)}
            if not group.held & ~mask or not self.plan.fits(move):
                continue
            tried += 1
            value = self.value(group.deployment, move)
            if best is None or value > best[0]:
                best = (value, move)
            if tried >= self.policy.glance:
                break
        return best

    def best(self, index: int) -> tuple[float, Moves] | None:
        """(value, moves) of the group's best set that fits the plan now, or None."""
        group = self.found[index]
        deployment = group.deployment
        fixed = self.plan.fixed(deployment)
        if group.key in fixed:
            return None
        tries = self.policy.cells if time.monotonic() - self.started < self.policy.budget else 1
        best, tried = None, 0
        for position, mask, version, text in group.package.distinct():
            if position < group.start:
                break
            if not group.held & ~mask or not self.plan.fits({group.key: (version, text)}):
                continue       # a set that holds this seed costs at least the seed
            tried += 1
            found = self.complete(deployment, fixed, group.key, (version, text))
            if found is not None:
                value = self.value(deployment, found)
                if best is None or value > best[0]:
                    best = (value, found)
            if tried >= tries:
                break
        if best is not None or self.plan.used >= self.plan.slots:
            return best                # a full plan owes rule 4 nothing
        for version, text in group.package.live()[group.start:]:     # exactly, oldest first
            if not group.held & ~group.package.mask(version)                     or not self.plan.fits({group.key: (version, text)}):
                continue
            found = self.complete(deployment, fixed, group.key, (version, text))
            if found is not None:
                return self.value(deployment, found), found
        return None

    def complete(self, deployment: Deployment, fixed: Moves, key: tuple, move: tuple) -> Moves | None:
        """`bundles.complete` for one seed within the plan's slots, for choosing by value: a
        search stops at `nodes` partial sets (a seed it gave up on counts as none, the sweep
        decides it exactly), and an earlier answer is reused: a set while it still fits,
        none while the plan has used no fewer slots."""
        if self.late():
            return None                               # the sweep decides it now
        memo = (deployment.deployment_id, key, move[0], frozenset((k, m[0]) for k, m in fixed.items()))
        if memo in self.sets:
            found, used = self.sets[memo]
            if found is not None and self.plan.fits(found):
                return found
            if found is None and used <= self.plan.used:
                return None
        try:
            found = complete(self.state, deployment, fixed, {key: move}, self.plan.fits,
                             nodes=self.policy.nodes, until=self.started + self.policy.stop)
        except GaveUp:
            found = None
        self.sets[memo] = (found, self.plan.used)
        return found

    def value(self, deployment: Deployment, moves: Moves) -> float:
        """What carrying out `moves` saves over the horizon, net of what it opens."""
        horizon = self.horizons.get(deployment.deployment_id)
        if horizon is None:
            horizon = self.horizons[deployment.deployment_id] = gap(deployment, self.day) + self.policy.slack
        held = self.held[deployment.deployment_id]
        whole = self.whole(deployment)
        total = 0.0
        for key, (version, _) in moves.items():
            package = self.state.packages[key]
            factor, band = self.package_factors(package)
            fresh = self.fresh.get((key, horizon))
            if fresh is None:
                fresh = self.fresh[key, horizon] = [f * days(horizon, b) for f, b in zip(factor, band)]
            mask, mine = package.mask(version), held.get(key, 0)
            for bit in bits(mine & ~mask):
                opened = deployment.exposures[package.advisories[bit]]
                total += deployment.criticality * factor[bit] * days(horizon, opened + band[bit] - self.day)
            total -= deployment.criticality * sum(map(fresh.__getitem__,
                                                       bits(mask & ~whole.get(key, 0))))
        return total

    def whole(self, deployment: Deployment) -> dict[tuple, int]:
        """`held_masks` of every exposure of the deployment, accepted ones included: a move
        that keeps an accepted exposure opens nothing new."""
        if deployment.deployment_id not in self.state.accepting:
            return self.held[deployment.deployment_id]
        found = self.wholes.get(deployment.deployment_id)
        if found is None:
            found = self.wholes[deployment.deployment_id] = held_masks(self.state, deployment)
        return found

    def package_factors(self, package: Package) -> tuple[list[float], list[int]]:
        """Per advisory of `package` (by bit): severity times the exploit factor, and the
        days from opening to the fix-by day."""
        key = (package.ecosystem, package.name)
        found = self.factors.get(key)
        if found is None:
            advisories = [self.state.advisories[a] for a in package.advisories]
            found = self.factors[key] = (
                [a.severity * self.policy.exploit(a, self.day) for a in advisories],
                [a.days for a in advisories])
        return found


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

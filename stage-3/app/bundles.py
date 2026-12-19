"""Rules 3 and 4 with requirements (stage 3 "Plans"), on one deployment.

Moves are {(ecosystem, package): (version key, version text as released)}. After a
deployment's moves are carried out together, every requirement of a moved package holds,
and so does every requirement on a moved package (`broken`). A requirement holds when the
deployment runs the required package at a version inside its range; a requirement of an
unmoved package on an unmoved package is not the plan's concern.

`complete` extends a seed to a set the rule allows, exactly: the first requirement left
broken can only be mended by moving the required package to a live newer release inside
its range, or the requiring package to any live newer release; each package moves at most
once, and packages the plan already moves for the deployment stay as they are. Trying both
mends, depth first, reaches every allowed set that contains the seed.
"""
from __future__ import annotations

import time
from typing import Callable

from .state import Deployment, State, inside

Moves = dict  # (ecosystem, package) -> (version key, text)


def broken(state: State, deployment: Deployment, moves: Moves) -> tuple | None:
    """The first requirement on or of a moved package that does not hold once `moves` are
    carried out, as (holder, dependency, low, high), or None."""
    running = deployment.running

    def version(key):
        if key in moves:
            return moves[key][0]
        return running[key][1] if key in running else None

    for key in sorted(moves):                         # what a moved package requires
        for dep, low, high in state.needs(key, moves[key][0]):
            there = version(dep)
            if there is None or not inside(there, low, high):
                return key, dep, low, high
    holders = state.holders(deployment.snapshot)
    for dep in sorted(moves):                         # what requires a moved package
        for holder in holders.get(dep, ()):
            if holder in moves:
                continue
            for wanted, low, high in state.needs(holder, running[holder][1]):
                if wanted == dep and not inside(moves[dep][0], low, high):
                    return holder, dep, low, high
    return None


def broken_by(state: State, deployment: Deployment, fixed: Moves, key: tuple,
              release: tuple) -> tuple | None:
    """`broken(state, deployment, {**fixed, key: release})` for moves `fixed` that break
    nothing and do not move `key`: adding one move can only break a requirement of or on
    `key`, so only those are read. A requirement is reported exactly when `broken` reports
    one, though not always the same one."""
    running = deployment.running
    version = release[0]
    for dep, low, high in state.needs(key, version):        # what the move requires
        there = fixed[dep][0] if dep in fixed else running[dep][1] if dep in running else None
        if there is None or not inside(there, low, high):
            return key, dep, low, high
    for holder in sorted(fixed):                              # what moved packages require of it
        for wanted, low, high in state.needs(holder, fixed[holder][0]):
            if wanted == key and not inside(version, low, high):
                return holder, key, low, high
    for holder in state.holders(deployment.snapshot).get(key, ()):   # what unmoved ones do
        if holder in fixed:
            continue
        for wanted, low, high in state.needs(holder, running[holder][1]):
            if wanted == key and not inside(version, low, high):
                return holder, key, low, high
    return None


def newer(state: State, deployment: Deployment, key: tuple, fixed: Moves) -> list[tuple]:
    """(version key, text) of the live releases of `key` newer than what the deployment runs,
    oldest first; none when it does not run `key` or the plan already moves it."""
    if key not in deployment.running or key in fixed:
        return []
    package = state.packages[key]
    return package.live()[package.newer_index(deployment.running[key][1]):]


class GaveUp(Exception):
    """A search stopped at its node budget before it could say whether a set exists."""


def complete(state: State, deployment: Deployment, fixed: Moves, seed: Moves,  # pylint: disable=too-many-arguments,too-many-positional-arguments
             fits: Callable[[Moves], bool], most: int | None = None,
             nodes: int | None = None, until: float | None = None) -> Moves | None:
    """A set of new moves containing `seed` that the rule allows together with `fixed` (the
    deployment's moves already in the plan) and that `fits`, with at most `most` moves; or
    None when there is none. `GaveUp` after `nodes` partial sets, or past the monotonic
    time `until`."""
    seen: set = set()

    def search(chosen: Moves) -> Moves | None:
        signature = frozenset((key, move[0]) for key, move in chosen.items())
        if signature in seen or (most is not None and len(chosen) > most) or not fits(chosen):
            return None
        seen.add(signature)
        if (nodes is not None and len(seen) > nodes) or (until is not None and time.monotonic() > until):
            raise GaveUp()
        problem = broken(state, deployment, {**fixed, **chosen})
        if problem is None:
            return chosen
        holder, dep, low, high = problem
        options = [(dep, move) for move in newer(state, deployment, dep, fixed)
                   if dep not in chosen and inside(move[0], low, high)]
        options += [(holder, move) for move in newer(state, deployment, holder, fixed)
                    if holder not in chosen]
        for key, move in options:
            found = search({**chosen, key: move})
            if found is not None:
                return found
        return None

    return search(dict(seed))


def fewest(state: State, deployment: Deployment, fixed: Moves, seed: Moves,  # pylint: disable=too-many-arguments,too-many-positional-arguments
           fits: Callable[[Moves], bool]) -> Moves | None:
    """`complete` with the fewest moves."""
    for most in range(len(seed), len(deployment.running) + 1):
        found = complete(state, deployment, fixed, seed, fits, most)
        if found is not None:
            return found
    return None

"""A package's releases and advisories, and which advisories each version is inside.

A package is an ecosystem and a name. A release is identified by its version's key (two
spellings of one version are one release) and keeps the text it was released as and what it
requires (stage 3).

The version line of a package is cut into cells at every `introduced` and `fixed` version
of its advisories' ranges; inside a cell every version is inside the same advisories. A
cell's advisories are a bitmask: bit i is the i-th advisory published for the package.

The planner's views (`newer_index`, `suffix_and`, `distinct`) all index one list: the live
releases, those not yanked, oldest first.
"""
from __future__ import annotations

import bisect

BITS = [tuple(bit for bit in range(8) if byte >> bit & 1) for byte in range(256)]   # a byte's set bits


class Package:  # pylint: disable=too-many-instance-attributes
    """One package: its releases, its yanks and its advisories."""

    def __init__(self, ecosystem: str, name: str):
        self.ecosystem, self.name = ecosystem, name
        self.released: dict[tuple, str] = {}          # version key -> text as released
        self.spellings: dict[str, tuple] = {}         # a text naming a release -> its key
        self.yanked: set[tuple] = set()               # keys of yanked releases
        # version key -> ((dependency (ecosystem, name), low key, high key), ...), stage 3
        self.requires: dict[tuple, tuple] = {}
        self.advisories: list[str] = []               # advisory ids; index = bit
        self.ranges: list[list[tuple]] = []           # (introduced, fixed) keys per advisory
        self._points: list[tuple] | None = None       # cell starts after the first cell
        self._holding: dict[tuple, list[str]] = {}    # version key -> advisory ids it is inside
        self._masks: list[int] = []
        self._live: list[tuple] | None = None         # (key, text) of live releases, oldest first
        self._live_keys: list[tuple] = []
        self._live_masks: list[int] | None = None     # the mask of each live release
        self._suffix: list[int] | None = None         # AND of the masks of live[i:]
        self._distinct: list[tuple] | None = None     # (index, mask, key, text), newest first

    # ---- changes -------------------------------------------------------------------------

    def add_release(self, key: tuple, text: str, needs: tuple = ()) -> None:
        """Record a release and what it requires."""
        self.released[key] = text
        self.requires[key] = needs
        self._live = self._live_masks = self._suffix = self._distinct = None

    def yank(self, key: tuple) -> None:
        """Record a yank: the release stays released, but no plan moves to it."""
        self.yanked.add(key)
        self._live = self._live_masks = self._suffix = self._distinct = None

    def add_advisory(self, advisory_id: str, ranges: list[tuple]) -> int:
        """Record an advisory; returns its bit."""
        self.advisories.append(advisory_id)
        self.ranges.append(ranges)
        bit = 1 << (len(self.advisories) - 1)
        self._paint(bit, ranges)
        return bit

    def change_ranges(self, bit: int, ranges: list[tuple]) -> None:
        """An advisory's ranges from now on (stage 4: an amendment; none, a withdrawal)."""
        self.ranges[bit.bit_length() - 1] = ranges
        if self._points is not None:
            self._masks = [mask & ~bit for mask in self._masks]
        self._paint(bit, ranges)

    def _paint(self, bit: int, ranges: list[tuple]) -> None:
        """Set `bit` in the cells `ranges` cover, cutting cells at their bounds; the cells
        are built whole only when first asked for. What follows from them is dropped."""
        self._live_masks = self._suffix = self._distinct = None
        self._holding = {}
        if self._points is None:
            return
        masks = self._masks
        for low, high in ranges:
            start = 0 if low is None else self._cut(low)          # low first: cutting at
            end = len(masks) if high is None else self._cut(high)  # high moves nothing before it
            for index in range(start, end):
                masks[index] |= bit

    def _cut(self, point: tuple) -> int:
        """The index of the cell that starts at `point`, made by cutting the cell that holds
        it in two (both keep its mask)."""
        index = bisect.bisect_left(self._points, point)
        if index == len(self._points) or self._points[index] != point:
            self._points.insert(index, point)
            self._masks.insert(index + 1, self._masks[index])
        return index + 1

    # ---- cells ---------------------------------------------------------------------------

    def _cells(self) -> None:
        events: dict[tuple, list] = {}
        count = [0] * len(self.advisories)
        mask = 0
        for index, ranges in enumerate(self.ranges):
            for low, high in ranges:
                if low is None:
                    count[index] += 1
                else:
                    events.setdefault(low, []).append((index, 1))
                if high is not None:
                    events.setdefault(high, []).append((index, -1))
        for index, held in enumerate(count):
            if held:
                mask |= 1 << index
        points, masks = sorted(events), [mask]
        for point in points:
            for index, delta in events[point]:
                before = count[index] > 0
                count[index] += delta
                if before != (count[index] > 0):
                    mask ^= 1 << index
            masks.append(mask)
        self._points, self._masks = points, masks

    def mask(self, key: tuple) -> int:
        """The advisories the version `key` is inside, as a bitmask."""
        if self._points is None:
            self._cells()
        return self._masks[bisect.bisect_right(self._points, key)]

    def holding(self, key: tuple) -> list[str]:
        """The ids of the advisories the version `key` is inside."""
        found = self._holding.get(key)
        if found is None:
            found = self._holding[key] = self.ids(self.mask(key))
        return found

    def ids(self, mask: int) -> list[str]:
        """The advisory ids of the bits of `mask`, lowest bit first, a byte at a time."""
        found = []
        advisories = self.advisories
        for offset, byte in enumerate(mask.to_bytes((mask.bit_length() + 7) // 8, "little")):
            if byte:
                base = offset * 8
                found.extend(advisories[base + bit] for bit in BITS[byte])
        return found

    # ---- live releases newer than a version ----------------------------------------------

    def live(self) -> list[tuple]:
        """(key, text as released) of every release not yanked, oldest first."""
        if self._live is None:
            self._live = sorted((k, t) for k, t in self.released.items() if k not in self.yanked)
            self._live_keys = [k for k, _ in self._live]
        return self._live

    def live_masks(self) -> list[int]:
        """The mask of each release of `live()`, in its order."""
        if self._live_masks is None:
            self._live_masks = [self.mask(key) for key, _ in self.live()]
        return self._live_masks

    def newer_index(self, key: tuple) -> int:
        """The index in `live()` of the oldest live release newer than `key`."""
        self.live()
        return bisect.bisect_right(self._live_keys, key)

    def suffix_and(self, index: int) -> int:
        """The AND of the masks of every live release from `live()[index]` on; all bits set
        when there is none."""
        if self._suffix is None:
            live = self.live()
            suffix, running = [0] * (len(live) + 1), -1
            suffix[-1] = -1
            for i in range(len(live) - 1, -1, -1):
                running &= self.mask(live[i][0])
                suffix[i] = running
            self._suffix = suffix
        return self._suffix[index]

    def distinct(self) -> list[tuple]:
        """(index in `live()`, mask, key, version text) of the newest live release of each
        distinct mask, newest first. The masks of the live releases from `live()[i]` on are
        exactly those whose entry has an index of at least i."""
        if self._distinct is None:
            live, seen, found = self.live(), set(), []
            for index in range(len(live) - 1, -1, -1):
                mask = self.mask(live[index][0])
                if mask not in seen:
                    seen.add(mask)
                    found.append((index, mask, *live[index]))
            self._distinct = found
        return self._distinct

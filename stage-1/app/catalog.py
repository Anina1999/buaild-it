"""A package's releases and advisories, and which advisories each version is inside.

The version line of a package is cut into cells at every `introduced` and `fixed` version
of its advisories' ranges; inside a cell every version is inside the same advisories. A
cell's advisories are a bitmask: bit i is the i-th advisory published for the package.
"""
from __future__ import annotations

import bisect


class Package:
    """One package: its releases (sorted, oldest first) and its advisories."""

    def __init__(self, name: str):
        self.name = name
        self.released: dict[str, tuple] = {}          # version text -> numbers
        self.order: list[tuple] = []                  # (numbers, text), oldest first
        self.advisories: list[str] = []               # advisory ids; index = bit
        self.ranges: list[list[tuple]] = []           # parsed ranges per advisory
        self._points: list[tuple] | None = None       # cell starts after the first cell
        self._masks: list[int] = []
        self._suffix: list[int] | None = None         # AND of the masks of order[i:]
        self._distinct: list[tuple] | None = None     # (index, mask, text), newest first

    # ---- changes -------------------------------------------------------------------------

    def add_release(self, text: str, numbers: tuple) -> None:
        """Record a release."""
        self.released[text] = numbers
        bisect.insort(self.order, (numbers, text))
        self._suffix = self._distinct = None

    def add_advisory(self, advisory_id: str, ranges: list[tuple]) -> int:
        """Record an advisory; returns its bit."""
        self.advisories.append(advisory_id)
        self.ranges.append(ranges)
        self._points = None
        self._suffix = self._distinct = None
        return 1 << (len(self.advisories) - 1)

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

    def mask(self, numbers: tuple) -> int:
        """The advisories version `numbers` is inside, as a bitmask."""
        if self._points is None:
            self._cells()
        return self._masks[bisect.bisect_right(self._points, numbers)]

    def holding(self, numbers: tuple) -> list[str]:
        """The ids of the advisories version `numbers` is inside."""
        return self.ids(self.mask(numbers))

    def ids(self, mask: int) -> list[str]:
        """The advisory ids of the bits of `mask`."""
        found = []
        while mask:
            low = mask & -mask
            found.append(self.advisories[low.bit_length() - 1])
            mask ^= low
        return found

    # ---- releases newer than a version ---------------------------------------------------

    def newer_index(self, numbers: tuple) -> int:
        """The index in `order` of the oldest release newer than `numbers`."""
        return bisect.bisect_right(self.order, (numbers, "\U0010ffff"))

    def suffix_and(self, index: int) -> int:
        """The AND of the masks of every release from `order[index]` on; all bits set when
        there is none."""
        if self._suffix is None:
            suffix, running = [0] * (len(self.order) + 1), -1
            suffix[-1] = -1
            for i in range(len(self.order) - 1, -1, -1):
                running &= self.mask(self.order[i][0])
                suffix[i] = running
            self._suffix = suffix
        return self._suffix[index]

    def distinct(self) -> list[tuple]:
        """(index in `order`, mask, version text) of the newest release of each distinct
        mask, newest first. The masks of the releases from `order[i]` on are exactly those
        whose entry has an index of at least i."""
        if self._distinct is None:
            seen, found = set(), []
            for index in range(len(self.order) - 1, -1, -1):
                numbers, text = self.order[index]
                mask = self.mask(numbers)
                if mask not in seen:
                    seen.add(mask)
                    found.append((index, mask, text))
            self._distinct = found
        return self._distinct

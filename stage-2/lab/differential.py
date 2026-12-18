"""The four version orders (app/versions.py) against the kickoff simulator's (plan U2b):
generated and mutated spellings per ecosystem; the accepted sets and the comparison of
random pairs must agree. The spec's text decides where they differ; the spec-derived cases
are in tests/test_validate.py.

    python lab/differential.py --test-dir <kickoff>/challenges/exposure/test

Exits 1 on any difference.
"""
from __future__ import annotations

import argparse
import pathlib
import random
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app import versions  # noqa: E402  pylint: disable=wrong-import-position

ALPHABET = {"plain": "0123456789.", "wren": "0123456789.-+abAZr",
            "heron": "0123456789.!abrcpostdev", "crane": "0123456789.+~:-abz"}
SEEDS = {"plain": ["1.2.3", "0.0.0", "1.10.0", "01.2.3"],
         "wren": ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta.11",
                  "1.0.0-rc.1", "1.0.0", "1.0.0+b1", "1.0.0-01", "1.0.0-1"],
         "heron": ["1.0.dev0", "1.0a1", "1.0b1", "1.0rc1", "1.0", "1.0.post1", "1.0.1", "0!1.0",
                   "1!0.3", "1.0.0.0.0", "1.0.0.0.0.0"],
         "crane": ["1.0~rc1-1", "1.0-1", "0:1.0-1", "1.0+dfsg.1-1", "1.0", "1.0-0", "01.0", "1.0a",
                   "1.0.", "1:0", "1.0~", "1234567890"]}


def spellings(ecosystem: str, rng: random.Random, count: int) -> set[str]:
    """Seeds, their mutations, and random strings of the ecosystem's alphabet."""
    pool = list(SEEDS[ecosystem])
    for _ in range(count):
        if rng.random() < 0.5:
            text = list(rng.choice(pool))
            for _ in range(rng.randint(1, 2)):
                at = rng.randrange(len(text) + 1)
                if rng.random() < 0.5:
                    text.insert(at, rng.choice(ALPHABET[ecosystem]))
                elif at < len(text):
                    text.pop(at)
            pool.append("".join(text))
        else:
            pool.append("".join(rng.choice(ALPHABET[ecosystem]) for _ in range(rng.randint(1, 10))))
    return set(pool)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--test-dir", required=True)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    sys.path.insert(0, args.test_dir)
    import world_2  # pylint: disable=import-outside-toplevel
    rng, differences = random.Random(args.seed), 0
    for ecosystem in versions.ECOSYSTEMS:
        valid = {}
        for text in spellings(ecosystem, rng, 20000):
            try:
                theirs = world_2.order(ecosystem, text)
            except ValueError:
                theirs = None
            mine = versions.key(ecosystem, text)
            if (theirs is None) != (mine is None):
                differences += 1
                print(f"accepted differently: {ecosystem} {text!r}")
            elif mine is not None:
                valid[text] = (theirs, mine)
        items, ordered = list(valid.items()), 0
        for _ in range(200000):
            (a, (ta, ma)), (b, (tb, mb)) = rng.choice(items), rng.choice(items)
            if (ta < tb, ta == tb) != (ma < mb, ma == mb):
                differences += 1
                print(f"ordered differently: {ecosystem} {a!r} {b!r}")
            ordered += 1
        print(f"{ecosystem}: {len(valid)} valid spellings, {ordered} pairs compared")
    print(f"{differences} differences")
    sys.exit(1 if differences else 0)


if __name__ == "__main__":
    main()

"""A state written out as JSON and read back without replaying its requests (plan D11(e)).

A document of this service's own format carries, beside its records, the state they made
(`dump`); an import restores it (`restore`) instead of replaying every record. The records
stay the source of truth: they are digest-checked with the state, written to the log, and
a restart replays the log. The idempotency keys are restored in the order of the records
that made them, each answered from its record when it is repeated; what can be worked out
from the rest (callers, who runs what, open exposures, the advisories' events by package)
is worked out.

Version keys are written as JSON lists and read back as the tuples they were; what a
deployment runs is written as the text the scan used, and its key worked out again.
"""
from __future__ import annotations

from . import versions
from .catalog import Package
from .state import BEFORE, LATER, Advisory, Deployment, Snapshot, State, bound


def keyed(value):
    """A version key written as JSON lists, as the tuple it was."""
    return tuple(keyed(v) for v in value) if isinstance(value, list) else value


def finite(value):
    """LATER written as null."""
    return None if value == LATER else value


def dump(state: State) -> dict:
    """The state as JSON values (its keys table aside)."""
    return {
        "day": state.day, "floor": state.floor, "n": state.n,
        "marks": [state.marks_days, state.marks_n],
        "tokens": state.tokens, "held": sorted(state.held),
        "packages": [[p.ecosystem, p.name,
                      [[text, [[list(dep), low, high] for dep, low, high in p.requires[key]]]
                       for key, text in p.released.items()],
                      [p.released[key] for key in sorted(p.yanked)], p.advisories]
                     for p in state.packages.values()],
        "advisories": [[a.advisory_id, a.ecosystem, a.package, a.likelihood, a.published_day,
                        a.exploited_day, a.flag_n, a.amended_day,
                        None if a.withdrawn is None else list(a.withdrawn), a.bit.bit_length() - 1,
                        [[day, n, texts, severity] for day, n, _, severity, texts in a.revisions]]
                       for a in state.advisories.values()],
        "deployments": [[d.deployment_id, d.criticality, d.windows, d.freezes, d.setting_days,
                         d.settings, changes(d)]
                        for d in state.deployments.values()],
        "keys": [list(k) for k in state.keys],
        "spans": [[opened, finite(closed), d, a, born, finite(dead)]
                  for opened, closed, d, a, born, dead in state.spans],
        "plans": sorted(state.plans.items()),
        "acceptances": [[d, a, found] for (d, a), found in state.acceptances.items()],
    }


def changes(deployment: Deployment) -> list:
    """The deployment's scans in moment order, each as what changed from the one before:
    (day, n, [ecosystem, package, text] of what it runs anew, [ecosystem, package] of what
    it no longer runs), each sorted."""
    found, before = [], {}
    for day, n, snapshot in deployment.scans:
        running = snapshot.running
        found.append([day, n, sorted([e, p, text] for (e, p), (text, _) in running.items()
                                     if before.get((e, p), (None,))[0] != text),
                      sorted([e, p] for e, p in before if (e, p) not in running)])
        before = running
    return found


def restore(base: dict | None, data: dict, texts: list[str]) -> State:  # pylint: disable=too-many-locals
    """The state `dump` wrote, over the reset body `base`; its keys point at the records
    `texts` they were made by, read when a key is repeated."""
    state = State(base)
    memo: dict[tuple, tuple] = {}             # (ecosystem, text) -> (text, version key)

    def run(ecosystem: str, text: str) -> tuple:
        found = memo.get((ecosystem, text))
        if found is None:
            found = memo[ecosystem, text] = (text, versions.key(ecosystem, text))
        return found

    state.day, state.floor, state.n = data["day"], data["floor"], data["n"]
    state.marks_days, state.marks_n = data["marks"]
    state.tokens = dict(data["tokens"])
    state.callers = {token: caller for caller, token in state.tokens.items()}
    state.held = set(data["held"])
    for ecosystem, name, released, yanked, advisories in data["packages"]:
        package = state.packages[ecosystem, name] = Package(ecosystem, name)
        for text, needs in released:
            package.add_release(versions.key(ecosystem, text), text,
                                tuple((tuple(dep), keyed(low), keyed(high)) for dep, low, high in needs))
        for text in yanked:
            package.yank(versions.key(ecosystem, text))
        package.advisories = list(advisories)
    for (advisory_id, ecosystem, name, likelihood, published, exploited, flag_n, amended,
         withdrawn, bit, revisions) in data["advisories"]:
        advisory = Advisory.__new__(Advisory)
        advisory.advisory_id, advisory.ecosystem, advisory.package = advisory_id, ecosystem, name
        advisory.key = (ecosystem, name)
        advisory.likelihood, advisory.published_day = likelihood, published
        advisory.exploited_day, advisory.flag_n, advisory.amended_day = exploited, flag_n, amended
        advisory.withdrawn = None if withdrawn is None else tuple(withdrawn)
        advisory.bit = 1 << bit
        advisory.revisions = []
        for day, n, written, severity in revisions:
            shown = [{"introduced": r["introduced"], "fixed": r["fixed"]} for r in written]
            advisory.revisions.append((day, n, [(bound(ecosystem, r["introduced"]),
                                                 bound(ecosystem, r["fixed"])) for r in shown],
                                       severity, shown))
        advisory.revision_days = [r[0] for r in advisory.revisions]
        advisory.ranges, advisory.severity = advisory.revisions[-1][4], advisory.revisions[-1][3]
        state.advisories[advisory_id] = advisory
    for package in state.packages.values():
        package.ranges = [[] if state.advisories[a].withdrawn is not None
                          else state.advisories[a].revisions[-1][2] for a in package.advisories]
    for key in sorted({a.key for a in state.advisories.values()}):
        moments = sorted([(day, n, 1, a) for a in state.advisories.values() if a.key == key
                          for day, n, *_ in a.revisions] +
                         [(*a.withdrawn, 1, a) for a in state.advisories.values()
                          if a.key == key and a.withdrawn is not None], key=lambda e: e[:2])
        state.events[key] = ([e[0] for e in moments], moments)
    for (deployment_id, criticality, windows, freezes, setting_days, settings,
         scans) in data["deployments"]:
        deployment: Deployment = state.deployments[deployment_id]
        deployment.criticality, deployment.windows = criticality, list(windows)
        deployment.freezes = [tuple(f) for f in freezes]
        deployment.setting_days = list(setting_days)
        deployment.settings = [(c, list(w)) for c, w in settings]
        deployment.scans, running = [], {}
        for day, n, anew, gone in scans:
            running = dict(running)
            for e, p in gone:
                del running[e, p]
            for e, p, text in anew:
                running[e, p] = run(e, text)
            deployment.scans.append((day, n, Snapshot(running)))
        deployment.snapshot = deployment.scans[-1][2]
        last = deployment.scans[-1][0]
        deployment.last_scan_day = None if last == BEFORE else last
        for key in deployment.running:
            state.runs.setdefault(key, set()).add(deployment_id)
    for opened, closed, deployment_id, advisory_id, born, dead in data["spans"]:
        span = [opened, LATER if closed is None else closed, deployment_id, advisory_id, born,
                LATER if dead is None else dead]
        state.spans.append(span)
        deployment = state.deployments[deployment_id]
        deployment.spans.append(span)
        if span[1] == LATER and span[5] == LATER:
            deployment.exposures[advisory_id] = opened
            state.current[deployment_id, advisory_id] = span
    state.plans = {day: plan for day, plan in data["plans"]}
    state.keys = {(who, key): index for index, (who, key) in enumerate(data["keys"])}
    state.texts = texts
    for deployment_id, advisory_id, found in data["acceptances"]:
        state.acceptances[deployment_id, advisory_id] = [tuple(a) for a in found]
        state.accepting.add(deployment_id)
    return state

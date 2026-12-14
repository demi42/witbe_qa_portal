"""From runs to the numbers on the pages. Every rule is defined once, here.

Batch    a day (06:00 to 06:00), a week, or a run (one cycle). The time axis is
         the only thing that differs between groups. A build view (all runs
         of one build) exists next to it.
Case     script + device model, plus the parameters for watershed.
Result   the latest Passed or Failed run of a case in a batch. Incomplete only
         counts if there is nothing else. Passed and Failed together = flaky.
Rate     passed / (passed + failed + incomplete): an Incomplete test did not
         pass (user, 2026-12-04). Not run counts nowhere.
Health   the average pass rate of the features, so that 270 watershed cases do
         not drown everything else.
Change   only cases with a verdict in both batches are compared.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cached_property

from django.utils import timezone

from reports.models import Group, ScriptLabel
from reports.source import TYPE_ORDER, Data, Run, platform_of, script_info

DAY_STARTS = timedelta(hours=6)
BATCHES = {"day": 7, "week": 5, "run": 7}  # last week, last 5 weeks, last 7 runs
BUILDS_SHOWN = 15
GREEN, AMBER, COMPLETE = 95, 90, 90
UNASSIGNED = "Unassigned"
NOT_FEATURES = {"", "daily"}  # folders that group tests but name no feature (smoke/skygo/daily/)
STATUS_NAMES = {"P": "Passed", "F": "Failed", "I": "Incomplete", "W": "Not run"}


def version_key(build: str):
    """Numbers compare as numbers: 5.10.0 comes after 5.9.0."""
    return ([int(n) for n in re.findall(r"\d+", build)], build)


@dataclass(frozen=True)
class Case:
    script: str
    model: str
    watershed: object
    name: str
    family: str
    type: str
    app: str
    feature: str
    p1: bool


@dataclass
class Outcome:
    case: Case
    status: str = "W"
    run: Run | None = None
    attempts: list[Run] = field(default_factory=list)
    flaky: bool = False
    note: str = ""

    @property
    def status_name(self):
        if self.status == "W" and self.run:
            if self.run.started:
                return "Running"
            if self.run.raw_status == "waiting":
                return "Waiting"
        return STATUS_NAMES[self.status]


@dataclass
class Tally:
    P: int = 0
    F: int = 0
    I: int = 0  # noqa: E741 - the same four letters everywhere
    W: int = 0

    @property
    def total(self):
        return self.P + self.F + self.I + self.W

    @property
    def verdicts(self):
        return self.P + self.F

    @property
    def results(self):
        """Tests that ran to an end: Passed, Failed or Incomplete."""
        return self.P + self.F + self.I

    @property
    def rate(self):
        """None, not zero, when nothing ran to an end."""
        return self.P / self.results * 100 if self.results else None

    @property
    def done(self):
        return self.verdicts / self.total * 100 if self.total else 0

    @property
    def parts(self):
        return [(k, STATUS_NAMES[k], getattr(self, k)) for k in "PFIW" if getattr(self, k)]


def tally(outcomes) -> Tally:
    counts = Counter(o.status for o in outcomes)
    return Tally(counts["P"], counts["F"], counts["I"], counts["W"])


def tone(rate, p1_failed=False) -> str:
    if rate is None:
        return "W"
    if p1_failed or rate < AMBER:
        return "F"
    return "I" if rate < GREEN else "P"


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


@dataclass
class Batch:
    key: str
    label: str
    builds: list[str] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)


@dataclass
class Summary:
    """One number with what it is made of."""

    rate: float | None
    tally: Tally
    p1_failed: list[str]

    @property
    def tone(self):
        return tone(self.rate, self.p1_failed)

    @property
    def verdict(self):
        if self.tone == "P" and self.tally.done < COMPLETE:
            return "Not complete"
        return {"P": "Good", "I": "Watch", "F": "Attention", "W": "No data"}[self.tone]

    @property
    def ring_tone(self):
        """Not complete is never green."""
        return "base" if self.verdict == "Not complete" else self.tone


class Report:
    def __init__(self, data: Data, family="", app="", model=""):
        labels = {s.script: s for s in ScriptLabel.objects.all()}
        self._labels = labels
        self._cases = {}
        hidden = {s for s, label in labels.items() if label.hidden}
        self.all_runs = [r for r in data.runs if r.script not in hidden]
        self.families = sorted({platform_of(script_info(r.script), r.model) for r in self.all_runs}, key=str.casefold)
        self.apps = sorted({script_info(r.script).app for r in self.all_runs} - {""})
        self.models = sorted({r.model for r in self.all_runs} - {""})
        #: every group found, daily and weekly first, "other" never
        found = {r.group for r in self.all_runs} | {g for g, _s, _m in data.planned}
        found.discard(Group.OTHER)
        self.groups = sorted(found, key=lambda g: (g not in (Group.DAILY, Group.WEEKLY), g != Group.DAILY, g))

        def wanted(script, run_model):
            info = script_info(script)
            return (
                (not family or family in (platform_of(info, run_model), info.family))
                and (not app or info.app == app)
                and (not model or run_model == model)
            )

        self.runs = [r for r in self.all_runs if wanted(r.script, r.model)]
        self._planned = [
            (g, s, m) for g, s, m in data.planned if s not in hidden and script_info(s) and wanted(s, m)
        ]
        self._outcomes = {}

    # ------------------------------------------------------------ cases

    def case(self, script, model, watershed=None) -> Case:
        key = (script, model, watershed)
        if key not in self._cases:
            info, label = script_info(script), self._labels.get(script)
            feature = label.feature if label and label.feature else UNASSIGNED
            if feature == UNASSIGNED and info.type == "Watershed":
                short = info.name.removeprefix("watershed_")
                feature = {"vod": "VOD"}.get(short, short.capitalize())
            if feature == UNASSIGNED and info.group not in NOT_FEATURES:
                feature = info.group.capitalize()
            name = f"{info.name}: {watershed.label}" if watershed else info.name
            self._cases[key] = Case(script, model, watershed, name, platform_of(info, model), info.type, info.app,
                                    feature, bool(label and label.is_p1))
        return self._cases[key]

    # ---------------------------------------------------------- batches

    @staticmethod
    def _day(run: Run, week=False) -> date | None:
        # a weekly cycle runs Friday night to Friday: all of it belongs to the week it started in
        when = run.planned_at if week and run.source == "cycle" and run.planned_at else run.started or run.planned_at
        return (timezone.localtime(when) - DAY_STARTS).date() if when else None

    def _key(self, group, run: Run):
        group = Group(group)
        if group.unit == "run" and run.source == "cycle":
            return f"c{run.source_id}"
        day = self._day(run, group.unit == "week")
        if day is None:
            return None
        return "{}-W{:02d}".format(*day.isocalendar()[:2]) if group.unit == "week" else day.isoformat()

    @cached_property
    def _by_group(self) -> dict:
        out = {}
        for group in [*self.groups, Group.OTHER]:
            buckets, waiting = defaultdict(list), []
            for run in self.runs:
                if run.group != group:
                    continue
                key = self._key(group, run)
                (buckets[key] if key else waiting).append(run)
            # Queued rows of a daily or weekly cycle belong where that cycle started.
            first = {}
            for key in sorted(buckets):
                for run in buckets[key]:
                    if run.source == "cycle":
                        first.setdefault(run.source_id, key)
            for run in waiting:
                if run.source == "cycle" and run.source_id in first:
                    buckets[first[run.source_id]].append(run)

            count = BATCHES[group.unit]
            if group.unit == "run":
                # in the order they ran; a cycle that hasn't started sorts by its planned start
                def begins(k, buckets=buckets):
                    times = [r.started or r.planned_at for r in buckets[k] if r.started or r.planned_at]
                    return (min(times) if times else timezone.now(), int(k[1:]) if k.startswith("c") else 0)

                keys = sorted(buckets, key=begins)[-count:]

                def label(k):
                    when = begins(k)[0]
                    return (timezone.localtime(when) - DAY_STARTS).strftime("%d %b")
            elif group.unit == "week":
                today = (timezone.localtime() - DAY_STARTS).date()
                days = [today - timedelta(weeks=n) for n in reversed(range(count))]
                keys = ["{}-W{:02d}".format(*d.isocalendar()[:2]) for d in days]

                def label(k):
                    return "CW" + k[-2:]
            else:
                today = (timezone.localtime() - DAY_STARTS).date()
                keys = [(today - timedelta(days=n)).isoformat() for n in reversed(range(count))]

                def label(k):
                    return date.fromisoformat(k).strftime("%d %b")

            batches = []
            for key in keys:
                runs = buckets.get(key, [])
                timed = sorted((r for r in runs if r.started and r.build), key=lambda r: r.started)
                builds = list(dict.fromkeys(r.build for r in timed)) or sorted({r.build for r in runs if r.build})
                batches.append(Batch(key, label(key), builds, runs))
            # a cycle runs on one model: name it once the group has run on several (Android and iOS)
            models = [sorted({r.model for r in b.runs} - {""}, key=str.casefold) for b in batches]
            if group.unit == "run" and len({m for names in models for m in names}) > 1:
                for b, names in zip(batches, models, strict=True):
                    b.label = " · ".join([b.label, *names])
            # two runs on one day (one cycle per version): the build tells them apart
            seen = Counter(b.label for b in batches)
            for b in batches:
                if seen[b.label] > 1 and b.builds:
                    b.label += " · " + " / ".join(b.builds)
            out[group] = batches
        return out

    def batches(self, group) -> list[Batch]:
        group = Group(group)
        return self._by_group.get(group, [])

    def batch(self, group, key) -> Batch | None:
        if key and key.startswith("build:"):
            return self.build_batch(group, key[6:])
        if key and key.startswith("day:"):
            return self.day_batch(group, key[4:])
        return next((b for b in self.batches(group) if b.key == key), None)

    # ------------------------------------------------------------ builds

    @cached_property
    def builds(self) -> list[str]:
        """Every build a grouped run carries, newest last."""
        found = {r.build for r in self.runs if r.build and r.group != Group.OTHER}
        return sorted(found, key=version_key)[-BUILDS_SHOWN:]

    def build_batch(self, group, build) -> Batch | None:
        """All runs of a group on one build, whatever day they ran: the Build view."""
        if build not in self.builds:
            return None
        runs = [r for r in self.runs if r.group == group and r.build == build]
        return Batch(f"build:{build}", build, [build], runs)

    def day_batch(self, group, spec: str) -> Batch | None:
        """Runs of a group that started on one day ("2026-12-04"), or on one day and build ("2026-12-04@26.3.1"):
        the points of the home page's day trend."""
        day, _, build = spec.partition("@")
        runs = [r for r in self.runs if r.group == group and r.started and str(self._day(r)) == day
                and (not build or r.build == build)]
        if not runs:
            return None
        builds = list(dict.fromkeys(r.build for r in sorted(runs, key=lambda r: r.started) if r.build))
        return Batch(f"day:{spec}", date.fromisoformat(day).strftime("%d %b"), builds, runs)

    def build_groups(self, build) -> list:
        return [g for g in self.groups if any(r.group == g and r.build == build for r in self.runs)]

    def latest(self, group) -> Batch | None:
        batches = self.batches(group)
        return next((b for b in reversed(batches) if any(r.started for r in b.runs)), batches[-1] if batches else None)

    @cached_property
    def production(self) -> str:
        """The build the daily runs use: what a release is compared with."""
        latest = self.latest(Group.DAILY)
        builds = Counter(r.build for r in latest.runs if r.build) if latest else Counter()
        return builds.most_common(1)[0][0] if builds else ""

    def compare_with(self, group, batch: Batch) -> Batch | None:
        group = Group(group)
        batches = self.batches(group)
        if batch.key.startswith("build:"):
            other = self.production if batch.label != self.production else self._previous(batch.label)
            return self.build_batch(group, other) if other else None
        if batch not in batches:
            return None
        # the one before it on the same model: an iOS cycle says nothing about the Android one before it
        models = {r.model for r in batch.runs}
        earlier = [b for b in batches[:batches.index(batch)] if b.runs]
        return next((b for b in reversed(earlier) if not models or models & {r.model for r in b.runs}), None)

    def _previous(self, build):
        index = self.builds.index(build) if build in self.builds else 0
        return self.builds[index - 1] if index > 0 else None

    # --------------------------------------------------------- outcomes

    def outcomes(self, group, batch: Batch) -> dict[Case, Outcome]:
        group = Group(group)
        memo = (group, batch.key)
        if memo in self._outcomes:
            return self._outcomes[memo]
        attempts = defaultdict(list)
        for run in batch.runs:
            attempts[self.case(*run.key)].append(run)
        if group.unit in ("day", "week") and group != Group.OTHER and not batch.key.startswith(("build:", "day:")) \
                and any(r.started for r in batch.runs):
            for g, script, model in self._planned:
                if g == group:
                    attempts.setdefault(self.case(script, model), [])
        out = {}
        for case, runs in attempts.items():
            runs.sort(key=lambda r: (r.started is not None, r.started or timezone.now(), r.result_id or 0))
            verdicts = [r for r in runs if r.status in "PF"]
            incomplete = [r for r in runs if r.status == "I"]
            counted = (verdicts or incomplete or runs or [None])[-1]
            out[case] = Outcome(
                case,
                counted.status if counted else "W",
                counted,
                [r for r in runs if r.started],
                len({r.status for r in verdicts}) == 2,
            )
        self._outcomes[memo] = out
        return out

    def select(self, group, batch, type_="", feature="") -> list[Outcome]:
        return [
            o
            for c, o in self.outcomes(group, batch).items()
            if (not type_ or c.type == type_) and (not feature or c.feature == feature)
        ]

    def summary(self, group, batch, type_="", feature="") -> Summary:
        chosen = self.select(group, batch, type_, feature)
        features = defaultdict(list)
        for o in chosen:
            features[(o.case.type, o.case.feature)].append(o)
        rate = mean(tally(os).rate for os in features.values())
        p1 = sorted({f for (_t, f), os in features.items() if any(o.case.p1 and o.status == "F" for o in os)})
        return Summary(rate, tally(chosen), p1)

    def compare(self, group, batch, other, type_="", feature="") -> dict:
        out = {"broken": [], "fixed": [], "still": [], "passing": [], "unknown": [], "delta": None}
        if other is None:
            return out
        before = self.outcomes(group, other)
        for o in self.select(group, batch, type_, feature):
            old = before.get(o.case)
            if o.status not in "PF" or old is None or old.status not in "PF":
                out["unknown"].append(o)
            else:
                name = {"PP": "passing", "PF": "broken", "FP": "fixed", "FF": "still"}[old.status + o.status]
                out[name].append(o)
        compared = sum(len(out[k]) for k in ("broken", "fixed", "still", "passing"))
        if compared:
            out["delta"] = (len(out["fixed"]) - len(out["broken"])) / compared * 100
        return out

    def health_change(self, group, batch, other):
        """Like health: averaged over features, but only over comparable cases."""
        pairs = {(o.case.type, o.case.feature) for o in self.select(group, batch)}
        return mean(self.compare(group, batch, other, t, f)["delta"] for t, f in pairs)

    # ------------------------------------------------------------ names

    def types(self, groups=None) -> list[str]:
        found = {script_info(r.script).type for r in self.runs if groups is None or r.group in groups}
        found |= {script_info(s).type for g, s, _m in self._planned if groups is None or g in groups}
        return sorted(found, key=lambda t: (TYPE_ORDER.index(t) if t in TYPE_ORDER else 99, t))

    def features(self, type_, groups=None) -> list[str]:
        found = {c.feature for c in (self.case(*r.key) for r in self.runs if groups is None or r.group in groups)
                 if c.type == type_}
        return sorted(found, key=lambda f: (f == UNASSIGNED, f))

    def has(self, group, type_, feature="") -> bool:
        return any(self.select(group, b, type_, feature) for b in self.batches(group))

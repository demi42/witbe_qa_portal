"""Numbers for the home page tabs.

Tabs, in a fixed order (user, 2026-12-04), shown even before they have a result:
Daily, Weekly, Release (one build across every group) | Smoke, Watershed,
Stability, Stress, NFR, then any other group or test type. Smoke and NFR are test
types across groups, the rest are groups. Each tab gets the same three charts: the latest result, the change per
feature against the one before (a group's day, week or run; a type's day;
Release's build), and the pass rate of each of the last 10 days, empty where
nothing ran, with the build under each day: builds change rarely. Watershed
shows its PIN matrix there instead (user, 2026-12-07), each cell opening its run.

A day picked on the trend (?d=2026-12-01) shows that day on every tab, against
the day before it with a result.

The pass rate here is passed / (passed + failed + incomplete) over the whole
tab, the number the donut shows. The group pages keep the per-feature health.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from reports import charts
from reports.models import Group
from reports.report import DAY_STARTS, Batch, Report, tally, tone

TREND_DAYS = 10
MATRIX = Group("watershed")
FIRST = (Group.DAILY, Group.WEEKLY)  # then Release
#: ("group", value) or ("type", type, tab name); NFR is the Performance type (Scripts/<family>/NFR/)
SECOND = (("type", "Smoke", "Smoke"), ("group", "watershed"), ("group", "stability"), ("group", "stress"),
          ("type", "Performance", "NFR"))


def _link(filters, name, *args, **query):
    kept = {k: v for k, v in filters.items() if v}
    query = kept | {k: v for k, v in query.items() if v not in ("", None)}
    return reverse(f"reports:{name}", args=args) + (f"?{urlencode(query)}" if query else "")


def _rate(outcomes):
    rate = tally(outcomes).rate
    return None if rate is None else round(rate, 1)


def _platforms(outcomes):
    return {o.case.family for o in outcomes}


def _diff(now, before, several_types, url):
    """Pass-rate change in points per feature, where both sides have a verdict, over the platforms both ran on."""

    def by_feature(outcomes):
        out = {}
        for o in outcomes:
            out.setdefault((o.case.type, o.case.feature), []).append(o)
        return out

    old = by_feature(before)
    rows = []
    for (type_, feature), outcomes in by_feature(now).items():
        earlier = old.get((type_, feature), [])
        both = _platforms(outcomes) & _platforms(earlier)
        a, b = (_rate([o for o in os if o.case.family in both]) for os in (outcomes, earlier))
        if a is not None and b is not None:
            name = f"{type_} · {feature}" if several_types else feature
            rows.append({"name": name, "value": round(a - b, 1), "url": url(type_, feature)})
    return sorted(rows, key=lambda r: r["value"])


def default_builds(report: Report, build="", other=""):
    """The build the Release tab shows and the one it is compared with."""
    if build not in report.builds:
        build = next((b for b in reversed(report.builds) if report.build_groups(b)), "")
    if other not in report.builds or other == build:
        production = report.production
        other = production if production in report.builds and production != build else report._previous(build)
    return build, other or ""


class Tabs:
    def __init__(self, report: Report, filters: dict, build: str, other: str, day=None):
        self.r, self.f, self.build, self.other, self.day = report, filters, build, other, day
        self.end = day or (timezone.localtime() - DAY_STARTS).date()

    def _across(self, build):
        """Every group's runs on one build."""
        out = []
        for group in self.r.build_groups(build) if build else []:
            out += self.r.select(group, self.r.build_batch(group, build))
        return out

    def _build_link(self, build, other, type_="", feature="", status=""):
        """One group ran it: its test list. Several: the build page."""
        groups = self.r.build_groups(build)
        if len(groups) == 1:
            return _link(self.f, "tests", groups[0].value, b=f"build:{build}", o=f"build:{other}" if other else "",
                         type=type_, feature=feature, s=status)
        return _link(self.f, "builds", v=build, w=other)

    def _days(self, groups, type_="", build=""):
        """{day: (batch, group with the most tests that day, outcomes)} for every day with a result."""
        r, by_day = self.r, defaultdict(lambda: defaultdict(list))
        for run in r.runs:
            if run.started and run.group in groups and (not build or run.build == build):
                by_day[r._day(run)][run.group].append(run)
        out = {}
        for day, by_group in by_day.items():
            key = f"day:{day}@{build}" if build else f"day:{day}"
            label = day.strftime("%d %b")
            # the same batch as Report.day_batch, so the outcomes are shared and the links match
            outcomes = {g: os for g, runs in by_group.items()
                        if (os := r.select(g, Batch(key, label, [], runs), type_))}
            flat = [o for os in outcomes.values() for o in os]
            if _rate(flat) is None:
                continue
            runs = sorted((x for rs in by_group.values() for x in rs), key=lambda x: x.started)
            builds = list(dict.fromkeys(x.build for x in runs if x.build))
            out[day] = (Batch(key, label, builds, runs), max(outcomes, key=lambda g: len(outcomes[g])), flat)
        return out

    def _trend(self, days, tab_id):
        """The last 10 days up to the picked one; a day with no result is a gap."""
        points = []
        for n in reversed(range(TREND_DAYS)):
            day = self.end - timedelta(days=n)
            batch, _g, os = days.get(day, (None, None, []))
            points.append({"label": day.strftime("%d %b"), "build": " / ".join(batch.builds) if batch else "",
                           "rate": _rate(os), "selected": day == self.day,
                           "url": _link(self.f, "home", d=day.isoformat()) + "#" + tab_id})
        return points

    def _day_tab(self, tab_id, name, kind, days, type_=""):
        """The picked day, or the newest, against the day before it with a result."""
        when = self.day or max(days, default=None)
        batch, main, now = days.get(when, (None, None, []))
        earlier = [d for d, (_b, _g, os) in days.items() if when and d < when and _platforms(os) & _platforms(now)]
        before_batch, _m, before = days[max(earlier)] if earlier else (None, None, [])
        o = before_batch.key if before_batch else ""
        matrix = self._matrix(main, batch, before_batch) if tab_id == MATRIX.value else ""
        main = main.value if main else ""
        b = batch.key if batch else ""

        def go(**query):
            return _link(self.f, "tests", main, b=b, **query) if main else ""

        return self._tab(
            tab_id, name, kind, _when(batch, when), before_batch.label if before_batch else "", now, before,
            self._trend(days, tab_id), lambda s: go(type=type_, s=s), lambda t, f: go(type=t, feature=f, o=o),
            go(type=type_), matrix,
        )

    def _matrix(self, group, batch, other):
        if not batch:
            return ""
        matrices = charts.matrices(self.r, group, batch, other)
        return render_to_string("reports/_matrices.html", {"matrices": matrices, "other": other,
                                                            "filters": self.f}) if matrices else ""

    @staticmethod
    def _tab(tab_id, name, kind, when, vs, now, before, trend, status_url, feature_url, details, matrix=""):
        rate = _rate(now)
        p1 = any(o.case.p1 and o.status == "F" for o in now)
        t = tally(now)
        if not t.total:  # nothing yet: nothing to open
            details, status_url = "", lambda s: ""
        return {
            "id": tab_id, "name": name, "kind": kind, "when": when, "vs": vs,
            "counts": {"P": t.P, "F": t.F, "I": t.I, "W": t.W}, "rate": rate, "tone": tone(rate, p1),
            "flaky": sum(o.flaky for o in now), "p1": p1,
            "diff": _diff(now, before, len({o.case.type for o in now}) > 1, feature_url),
            "trend": trend, "matrix": matrix, "urls": {s: status_url(s) for s in "PFIW"}, "details": details,
        }

    def group_tab(self, group):
        r, days = self.r, self._days([group])
        if self.day:
            return self._day_tab(group.value, group.label, "group", days)
        batch = r.latest(group)
        now = r.select(group, batch) if batch else []
        other = r.compare_with(group, batch) if batch else None
        before = r.select(group, other) if other else []
        b, o = (batch.key if batch else ""), (other.key if other else "")
        return self._tab(
            group.value, group.label, "group", _when(batch), other.label if other else "", now, before,
            self._trend(days, group.value),
            lambda s: _link(self.f, "tests", group.value, b=b, s=s),
            lambda t, f: _link(self.f, "tests", group.value, type=t, feature=f, b=b, o=o),
            _link(self.f, "group", group.value, b=b), self._matrix(group, batch, other) if group == MATRIX else "",
        )

    def release_tab(self):
        build, other = self.build, self.other
        days = self._days(self.r.build_groups(build), build=build)
        if self.day:
            return self._day_tab("release", "Release", "build", days)
        return self._tab(
            "release", "Release", "build", build, other, self._across(build), self._across(other),
            self._trend(days, "release"),
            lambda s: self._build_link(build, other, status=s),
            lambda t, f: self._build_link(build, other, t, f),
            _link(self.f, "builds", v=build, w=other),
        )

    def type_tab(self, type_, name=None):
        return self._day_tab("type-" + type_.lower(), name or type_, "type", self._days(self.r.groups, type_), type_)

    def all(self):
        """Two rows: Daily, Weekly, Release | Smoke, Watershed, Stability, Stress, NFR, then the rest."""
        first = [self.group_tab(g) for g in FIRST]
        if self.build:
            first.append(self.release_tab())
        second = [self.group_tab(Group(t[1])) if t[0] == "group" else self.type_tab(t[1], t[2]) for t in SECOND]
        # anything else that ran: another group, or a type not named like a group
        listed = {*FIRST, *(Group(t[1]) for t in SECOND if t[0] == "group")}
        second += [self.group_tab(g) for g in self.r.groups if g not in listed]
        names = {g.value.lower() for g in self.r.groups} | {"stability", "stress", "watershed"}
        second += [self.type_tab(ty) for ty in self.r.types() if ty.lower() not in names
                   and ty not in {t[1] for t in SECOND if t[0] == "type"} and self._days(self.r.groups, ty)]
        return [first, second]


def _when(batch, day=None):
    if batch is None:
        return day.strftime("%d %b") if day else ""
    return batch.label + (" · " + " / ".join(batch.builds) if batch.builds and batch.builds != [batch.label] else "")

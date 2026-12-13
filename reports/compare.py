"""Two builds, or two days, side by side.

Builds (/builds/?v=A&w=B)
Layout (user, 2026-12-09): each build's result left and right; under them the
pass rate per day between the two builds' dates, with a feature table beside it
(like the group page's Table view); under that every test, by feature, in
sections that open. A test's change reads from B (w) to A (v): B is usually the
older build.

Days (/compare/?d1=&d2=, user 2026-12-09): opened from the Compare menu at the
right of the home tabs. Each day's result table (per feature, like the group
page's Table view) left and right, the older day left, rows lined up; the
right one says the change. Under them the same test list as for builds. A day
is every group that ran that day (06:00 to 06:00), or one group (g=).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

from reports import source
from reports.report import DAY_STARTS, Batch, Report, tally, tone

HISTORY_DAYS = 45  # at most this many days back from the newer build's last run
CHANGES = {"PF": "broken", "FP": "fixed", "FF": "still", "PP": "passing"}


def _rate(outcomes):
    rate = tally(outcomes).rate
    return None if rate is None else round(rate, 1)


def _across(report: Report, build: str) -> dict:
    """{(group, case): outcome} of every group that ran the build."""
    out = {}
    for group in report.build_groups(build) if build else []:
        for o in report.select(group, report.build_batch(group, build)):
            out[(group, o.case)] = o
    return out


def _side(report, build, rows):
    outcomes = list(rows.values())
    t = tally(outcomes)
    p1 = any(o.case.p1 and o.status == "F" for o in outcomes)
    started = [r.started for o in outcomes for r in o.attempts if r.started]
    groups = []
    for group in report.build_groups(build) if build else []:
        os = [o for (g, _c), o in rows.items() if g == group]
        groups.append({"group": group, "rate": _rate(os), "tally": tally(os)})
    return {
        "build": build, "counts": {"P": t.P, "F": t.F, "I": t.I, "W": t.W}, "rate": _rate(outcomes),
        "tone": tone(_rate(outcomes), p1), "p1": p1, "groups": groups,
        "first": min(started) if started else None, "last": max(started) if started else None,
    }


def _change(new, old):
    """From the compared-with build (old) to the build (new)."""
    if new is None:
        return "gone"
    if old is None:
        return "new"
    return CHANGES.get(old.status + new.status, "")


def _history(report, a, b, sides):
    """Pass rate per day between the builds' dates: one line per build, the rest in grey."""
    ends = [s[k] for s in sides for k in ("first", "last") if s[k]]
    if not ends:
        return []
    end, start = _day(max(ends)), _day(min(ends))
    start = max(start, end - timedelta(days=HISTORY_DAYS - 1))
    groups = {*report.build_groups(a), *(report.build_groups(b) if b else [])}
    by_day = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))  # day -> series -> group -> runs
    for run in report.runs:
        day = report._day(run) if run.started else None
        if day and start <= day <= end and run.group in groups:
            series = "a" if run.build == a else "b" if b and run.build == b else "rest"
            by_day[day][series][run.group].append(run)
    points = []
    for n in range((end - start).days + 1):
        day = start + timedelta(days=n)
        point = {"label": day.strftime("%d %b"), "day": day.isoformat()}
        for series, build in (("a", a), ("b", b), ("rest", "~rest")):
            outcomes = []
            for group, runs in by_day[day][series].items():
                key = f"day:{day}@{build}" if series != "rest" else f"cmp:{day}@{a}@{b}"
                outcomes += report.select(group, Batch(key, day.strftime("%d %b"), [], runs))
            point[series] = _rate(outcomes)
            if series == "rest":
                point["rest_builds"] = sorted({r.build or "no build" for rs in by_day[day][series].values()
                                               for r in rs})
        points.append(point)
    return points


def _day(when):
    return (timezone.localtime(when) - DAY_STARTS).date()


def _tests(report, rows_a, rows_b, compared):
    """Every test by feature, from rows_b (older) to rows_a, and the feature totals."""
    bad = {o.run.result_id for o in [*rows_a.values(), *rows_b.values()] if o.status in "FI" and o.run}
    why = source.last_failed_step(bad)

    features = defaultdict(list)
    for key in rows_a.keys() | rows_b.keys():
        group, case = key
        new, old = rows_a.get(key), rows_b.get(key)
        features[(case.type, case.feature)].append({
            "case": case, "group": group, "a": new, "b": old,
            "change": _change(new, old) if compared else "",
            "why": (why.get(new.run.result_id, "") if new and new.run and new.status in "FI" else ""),
        })

    order = report.types()
    out, total_a, total_b = [], [], []
    for (type_, feature), tests in sorted(features.items(), key=lambda kv: (
            order.index(kv[0][0]) if kv[0][0] in order else 99, kv[0][1])):
        tests.sort(key=lambda t: (t["change"] not in ("broken",), (t["a"] or t["b"]).status != "F",
                                  t["case"].name, t["case"].model, t["group"].value))
        new = [t["a"] for t in tests if t["a"]]
        old = [t["b"] for t in tests if t["b"]]
        total_a += new
        total_b += old
        ra, rb = _rate(new), _rate(old)
        count = defaultdict(int)
        for t in tests:
            count[t["change"]] += 1
        out.append({
            "id": f"f-{len(out)}", "type": type_, "feature": feature, "tests": tests,
            "a": tally(new), "b": tally(old), "rate_a": ra, "rate_b": rb,
            "delta": round(ra - rb, 1) if ra is not None and rb is not None else None,
            "broken": count["broken"], "fixed": count["fixed"],
            "open": bool(count["broken"]) or any(t["a"] and t["a"].status in "FI" for t in tests),
        })
    ra, rb = _rate(total_a), _rate(total_b)
    total = {"a": tally(total_a), "b": tally(total_b), "rate_a": ra, "rate_b": rb,
             "delta": round(ra - rb, 1) if ra is not None and rb is not None else None,
             "broken": sum(f["broken"] for f in out), "fixed": sum(f["fixed"] for f in out)}
    return out, total


def build(report: Report, a: str, b: str) -> dict:
    rows_a, rows_b = _across(report, a), _across(report, b)
    sides = [_side(report, a, rows_a), _side(report, b, rows_b)] if b else [_side(report, a, rows_a)]
    features, total = _tests(report, rows_a, rows_b, bool(b))
    return {"sides": sides, "history": _history(report, a, b, sides), "features": features, "total": total}


# ------------------------------------------------------------ days


def result_days(report: Report) -> list:
    """Every day a grouped run started, newest first."""
    return sorted({report._day(r) for r in report.runs if r.started and r.group in report.groups}, reverse=True)


def _on_day(report, day, group=None) -> dict:
    """{(group, case): outcome} of every group (or one) that ran on the day."""
    out = {}
    for g in [group] if group else report.groups:
        batch = report.day_batch(g, day.isoformat()) if day else None
        for o in report.select(g, batch) if batch else []:
            out[(g, o.case)] = o
    return out


def _day_side(day, rows, features, key):
    """One day's header and its result table, a row per feature of either day so both tables line up."""
    outcomes = list(rows.values())
    t = tally(outcomes)
    runs = sorted((r for o in outcomes for r in o.attempts if r.started), key=lambda r: r.started)
    return {
        "day": day, "counts": {"P": t.P, "F": t.F, "I": t.I, "W": t.W}, "rate": _rate(outcomes),
        "p1": any(o.case.p1 and o.status == "F" for o in outcomes),
        "builds": list(dict.fromkeys(r.build for r in runs if r.build)),
        "groups": sorted({g.label for g, _c in rows}),
        "rows": [{"id": f["id"], "name": f"{f['type']} / {f['feature']}", "tally": f[key], "rate": f["rate_" + key],
                  "delta": f["delta"] if key == "a" else None} for f in features],
        "total": {"tally": t, "rate": _rate(outcomes)},
    }


def days(report: Report, left, right, group=None) -> dict:
    """The left (older) day and the right one; the change reads from left to right."""
    rows_l, rows_r = _on_day(report, left, group), _on_day(report, right, group)
    features, total = _tests(report, rows_r, rows_l, left is not None)
    sides = [_day_side(right, rows_r, features, "a")]
    if left is not None:
        sides.insert(0, _day_side(left, rows_l, features, "b"))
    return {"sides": sides, "features": features, "total": total}

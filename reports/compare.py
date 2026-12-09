"""Two builds side by side: the Compare page (/builds/?v=A&w=B).

Layout (user, 2026-12-09): each build's result left and right; under them the
pass rate per day between the two builds' dates, with a feature table beside it
(like the group page's Table view); under that every test, by feature, in
sections that open. A test's change reads from B (w) to A (v): B is usually the
older build.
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


def build(report: Report, a: str, b: str) -> dict:
    rows_a, rows_b = _across(report, a), _across(report, b)
    sides = [_side(report, a, rows_a), _side(report, b, rows_b)] if b else [_side(report, a, rows_a)]
    bad = {o.run.result_id for o in [*rows_a.values(), *rows_b.values()] if o.status in "FI" and o.run}
    why = source.last_failed_step(bad)

    features = defaultdict(list)
    for key in rows_a.keys() | rows_b.keys():
        group, case = key
        new, old = rows_a.get(key), rows_b.get(key)
        features[(case.type, case.feature)].append({
            "case": case, "group": group, "a": new, "b": old,
            "change": _change(new, old) if b else "",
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
    return {"sides": sides, "history": _history(report, a, b, sides), "features": out, "total": total}

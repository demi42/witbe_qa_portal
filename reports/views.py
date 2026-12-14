"""Pages. All filter state is in the query string, so every view is a link."""

import csv
import io
from collections import Counter
from datetime import date
from functools import wraps

from django.contrib import messages
from django.db import DatabaseError, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.http import require_POST

from planner import store
from portal import exports, mail
from portal.roles import admin_required
from reports import charts, compare, results, source, triage
from reports import home as home_tabs
from reports.models import Group, ScheduleLabel, ScriptLabel
from reports.report import Report, tally
from witbesource import models as src

FILTERS = ("family", "app", "model")
ORDER = "FIWP"


def page(view):
    """Load the report once per request, or show the setup page."""

    @wraps(view)
    def inner(request, *args, **kwargs):
        ok, error = source.available()
        try:
            data = source.load() if ok else None
        except DatabaseError as exc:
            ok, error = False, str(exc)
        if not ok:
            return render(request, "reports/setup.html", {"error": error}, status=503)
        filters = {name: request.GET.get(name) or request.POST.get(name) or "" for name in FILTERS}
        request.report = Report(data, **filters)
        request.base = {
            "filters": filters,
            "report": request.report,
            "groups": request.report.groups,
            "truncated": data.truncated,
            "loaded_at": data.loaded_at,
            "opened": [t for t in request.GET.get("x", "").split(",") if t],
            "unlabelled": not any(r.group != Group.OTHER for r in request.report.all_runs),
        }
        return view(request, *args, **kwargs)

    return inner


def _group(request, name):
    if name not in request.report.groups:
        raise Http404("Unknown run group")
    return Group(name)


def _batches(request, group):
    """The selected batch and the one it is compared with."""
    report, params = request.report, request.POST if request.method == "POST" else request.GET
    if params.get("b") and not report.batch(group, params["b"]):
        raise Http404("Unknown day, week or build")
    batch = report.batch(group, params.get("b")) or report.latest(group)
    if batch is None:
        return None, None
    other = report.batch(group, params.get("o"))
    if other is None or other.key == batch.key:
        other = report.compare_with(group, batch)
    return batch, other


def _cell(report, group, type_, feature=""):
    batch = report.latest(group)
    if batch is None or not report.has(group, type_, feature):
        return None
    return {
        "group": group,
        "type": type_,
        "feature": feature,
        "batch": batch,
        "summary": report.summary(group, batch, type_, feature),
        "mini": charts.mini(report, group, type_, feature),
    }


def _type_rows(report, groups, opened):
    rows = []
    for type_ in report.types(groups):
        row = {"type": type_, "open": type_ in opened, "cells": [_cell(report, g, type_) for g in groups]}
        if row["open"]:
            row["features"] = [
                {"name": f, "cells": [_cell(report, g, type_, f) for g in groups]}
                for f in report.features(type_, groups)
            ]
        rows.append(row)
    return rows


def _link(filters, name, *args, **query):
    kept = {k: v for k, v in filters.items() if v}
    query = kept | {k: v for k, v in query.items() if v not in ("", None)}
    return reverse(f"reports:{name}", args=args) + (f"?{urlencode(query)}" if query else "")


def _scope(report, filters, keep):
    """The App and Platform choices at the top of the home page: links, as every filter."""

    def options(name, values):
        current = filters[name]
        return [{"label": label, "on": value == current,
                 "url": _link({**filters, name: value}, "home", **keep)} for value, label in
                [("", "All")] + [(v, v) for v in values]]

    return [("App", options("app", report.apps)), ("Platform", options("family", report.families))]


@page
def home(request):
    """Tabs: each group's latest batch, a release build, each test type; or one day picked on the trend (?d=)."""
    report, filters = request.report, request.base["filters"]
    try:
        day = date.fromisoformat(request.GET.get("d", ""))
    except ValueError:
        day = None
    build, other = home_tabs.default_builds(report, request.GET.get("v", ""), request.GET.get("w", ""))
    rows = home_tabs.Tabs(report, filters, build, other, day).all()
    scope = _scope(report, filters, {k: request.GET.get(k, "") for k in "vwd"})
    days = compare.result_days(report)
    right = day if day in days else (days[0] if days else None)
    return render(request, "reports/home.html", request.base | {
        "days": days, "cmp_right": right, "cmp_left": next((d for d in days if right and d < right), None),
        "rows": rows, "build": build, "other": other, "day": day,
        "latest": _link(filters, "home", v=request.GET.get("v", ""), w=request.GET.get("w", "")),
        "choices": list(reversed(report.builds)), "scope": scope})


@page
def group(request, name):
    group, report = _group(request, name), request.report
    batch, other = _batches(request, group)
    context = request.base | {"group": group, "unit": group.unit, "batch": batch, "other": other,
                              "picker": list(reversed(report.batches(group))), "formats": exports.EXPORT_MENU}
    if batch is None or not report.select(group, batch):
        return render(request, "reports/group.html", context | {"empty": True})
    outcomes = report.select(group, batch)
    bad = [o for o in outcomes if o.status in "FI" and o.run]
    stopped = source.last_failed_step({o.run.result_id for o in bad})
    reasons = Counter(stopped.get(o.run.result_id) or o.run.raw_status for o in bad).most_common(6)

    def tile(type_, feature=""):
        return {
            "type": type_,
            "feature": feature,
            "summary": report.summary(group, batch, type_, feature),
            "delta": report.compare(group, batch, other, type_, feature)["delta"],
            "mini": charts.mini(report, group, type_, feature),
            "flaky": sum(o.flaky for o in report.select(group, batch, type_, feature)),
        }

    types = sorted({o.case.type for o in outcomes}, key=report.types().index)
    tiles = []
    for type_ in types:
        item = tile(type_) | {"open": type_ in request.base["opened"] or request.GET.get("view") == "table"}
        if item["open"]:
            names = {o.case.feature for o in outcomes if o.case.type == type_}
            item["features"] = [tile(type_, f) for f in report.features(type_) if f in names]
        tiles.append(item)
    families = sorted({o.case.family for o in outcomes}, key=str.casefold)
    return render(request, "reports/group.html", context | {
        "summary": report.summary(group, batch),
        "trend": charts.trend(report, group, selected=batch.key),
        "compare": report.compare(group, batch, other),
        "families": [(f, tally(o for o in outcomes if o.case.family == f)) for f in families],
        "reasons": reasons,
        "reasons_max": max((n for _r, n in reasons), default=1),
        "flaky": sum(o.flaky for o in outcomes),
        "tiles": tiles,
        "view": request.GET.get("view", ""),
    })


@page
def tests(request, name):
    """What a percentage is made of: the list of tests behind it."""
    group, report = _group(request, name), request.report
    type_, feature = request.GET.get("type", ""), request.GET.get("feature", "")
    batch, other = _batches(request, group)
    outcomes = report.select(group, batch, type_, feature) if batch else []
    counts = tally(outcomes)
    status = request.GET.get("s", "")
    listed = sorted((o for o in outcomes if not status or o.status == status),
                    key=lambda o: (ORDER.index(o.status), o.case.name, o.case.model))
    notes = source.last_failed_step({o.run.result_id for o in listed if o.status in "FI" and o.run})
    rows = results.by_id([o.run.result_id for o in listed if o.run and o.run.result_id])
    for o in listed:
        o.note = notes.get(o.run.result_id) or "" if o.status in "FI" and o.run else ""
        o.row = rows.get(o.run.result_id) if o.run else None
    context = request.base | {
        "group": group, "batch": batch,
        "unit": "build" if batch and batch.key.startswith("build:") else group.unit,
        "other": other, "type": type_, "feature": feature,
        "picker": list(reversed(report.batches(group))),
        "counts": [(k, label, getattr(counts, k)) for k, label in (("P", "Passed"), ("F", "Failed"),
                   ("I", "Incomplete"), ("W", "Not run"))],
        "total": counts.total, "status": status, "outcomes": listed,
    }
    if outcomes:
        context["trend"] = charts.trend(report, group, type_, feature, selected=batch.key)
        if type_ == "Watershed":
            context["matrices"] = charts.matrices(report, group, batch, other, feature)
        elif type_ in ("Performance", "Stress"):
            context["series"] = charts.series(report, group, type_, feature)
        elif type_ and feature:
            context["grid"] = charts.grid(report, group, type_, feature)
    return render(request, "reports/tests.html", context)


def _day_param(request, name):
    try:
        return date.fromisoformat(request.GET.get(name, ""))
    except ValueError:
        return None


@page
def compare_days(request):
    """Two days side by side, each day's result table left and right: Compare › Days on the home page."""
    report = request.report
    available = compare.result_days(report)
    if not available:
        return render(request, "reports/days.html", request.base | {"empty": True})
    group = request.GET.get("g", "")
    if group and group not in report.groups:
        raise Http404("Unknown run group")
    right = _day_param(request, "d2") or available[0]
    left = _day_param(request, "d1") or next((d for d in available if d < right), None)
    data = compare.days(report, left, right, Group(group) if group else None)
    return render(request, "reports/days.html", request.base | data | {
        "left": left, "right": right, "group": group, "available": available,
        "chart": {"sides": [{k: s[k] for k in ("counts", "rate", "p1")} for s in data["sides"]], "history": []}})


@page
def features(request):
    rows = _type_rows(request.report, request.report.groups, request.base["opened"])
    return render(request, "reports/features.html", request.base | {"rows": rows})


@page
def feature(request):
    report = request.report
    type_, name = request.GET.get("type", ""), request.GET.get("feature", "")
    chosen = request.GET.get("group", "")
    lanes = []
    for g in [*report.groups, Group.OTHER]:
        if report.has(g, type_, name):
            lane = {"group": g}
            if not chosen or chosen == g:
                lane["trend"] = charts.trend(report, g, type_, name)
                if type_ != "Watershed":
                    lane["grid"] = charts.grid(report, g, type_, name)
            lanes.append(lane)
    return render(request, "reports/feature.html", request.base | {
        "type": type_, "feature": name, "lanes": lanes, "chosen": chosen})


@page
def run(request, result_id):
    report = request.report
    found = next((r for r in report.all_runs if r.result_id == result_id), None)
    if found is None:
        raise Http404("Unknown or hidden run")
    case = report.case(*found.key)
    history = []
    for g in [*report.groups, Group.OTHER]:
        cells = [(b, report.outcomes(g, b).get(case)) for b in report.batches(g)]
        if any(o for _b, o in cells):
            history.append((g, cells))
    return render(request, "reports/run.html", request.base | {
        "run": found, "case": case, "steps": source.steps(result_id), "history": history,
        "note": source.last_failed_step({result_id}).get(result_id, "") if found.status in "FI" else "",
        "attempts": sorted((r for r in report.all_runs if r.key == found.key and r.group == found.group
                            and r.started and report._key(r.group, r) == report._key(found.group, found)),
                           key=lambda r: r.started),
    })


# ------------------------------------------------------------ builds


@page
def builds(request):
    """Two builds side by side across every group that ran them: the Compare page."""
    report = request.report
    if not report.builds:
        return render(request, "reports/builds.html", request.base | {"empty": True})
    if request.GET.get("v") and request.GET["v"] not in report.builds:
        raise Http404("Unknown build")
    build, other = home_tabs.default_builds(report, request.GET.get("v", ""), request.GET.get("w", ""))
    data = compare.build(report, build, other)
    chart = {"sides": [{k: s[k] for k in ("build", "counts", "rate", "p1")} for s in data["sides"]],
             "history": data["history"], "a": build, "b": other}
    return render(request, "reports/builds.html", request.base | data | {
        "build": build, "other": other, "chart": chart, "choices": list(reversed(report.builds))})


# ------------------------------------------------------------ labels


def _group_choices(report):
    """Groups an old cron schedule can be put in: the ones found, plus daily and weekly."""
    return list(dict.fromkeys([Group.DAILY, Group.WEEKLY, *report.groups]))



def _all_scripts(report):
    known = {r.script for r in report.all_runs} | set(ScriptLabel.objects.values_list("script", flat=True))
    known |= {source.clean_script(s) for s in src.Schedule.objects.values_list("script", flat=True)}
    known |= {source.clean_script(s) for s in src.SuiteDetail.objects.values_list("script_name", flat=True)}
    return sorted(s for s in known if source.script_info(s))


@admin_required
@page
def labels(request):
    # Not end_time: it can be 0000-00-00, which cannot be read as a date.
    fields = ("id", "script", "devices", "cron", "active")
    schedules = list(src.Schedule.objects.only(*fields).order_by("-active", "script"))
    scripts = _all_scripts(request.report)
    choices = _group_choices(request.report)
    if request.method == "POST":
        with transaction.atomic():
            for s in schedules:
                value = request.POST.get(f"schedule_id:{s.id}")
                if value in choices:
                    ScheduleLabel.objects.update_or_create(schedule_id=s.id, defaults={"group": value})
                elif value == "":
                    ScheduleLabel.objects.filter(schedule_id=s.id).delete()
            for script in scripts:
                if f"feature:{script}" in request.POST:
                    ScriptLabel.objects.update_or_create(script=script, defaults={
                        "feature": request.POST[f"feature:{script}"].strip()[:60],
                        "is_p1": f"p1:{script}" in request.POST,
                        "hidden": f"hidden:{script}" in request.POST,
                    })
        source.forget()
        messages.success(request, "Saved.")
        return redirect("reports:labels")
    by_schedule = dict(ScheduleLabel.objects.values_list("schedule_id", "group"))
    by_script = {s.script: s for s in ScriptLabel.objects.all()}
    return render(request, "reports/labels.html", request.base | {
        "tab": "labels",
        "choices": [(g, Group(g).label) for g in choices],
        "schedules": [(s, by_schedule.get(s.id, "")) for s in schedules],
        "scripts": [(s, source.script_info(s), by_script.get(s)) for s in scripts],
        "known_features": sorted({s.feature for s in by_script.values() if s.feature}),
    })


# -------------------------------------------------- downloads and email


def _export_data(request, name):
    group = _group(request, name)
    batch, other = _batches(request, group)
    if batch is None:
        raise Http404("No data")
    return exports.build(request.report, group, batch, other)


@page
def export(request, name, fmt):
    if fmt not in exports.FORMATS:
        raise Http404("Unknown format")
    content_type, extension, renderer = exports.FORMATS[fmt]
    data = _export_data(request, name)
    response = HttpResponse(renderer(data), content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{exports.filename(data, extension)}"'
    return response


@require_POST
@admin_required
@page
def email(request, name):
    """Only to the signed-in person. Other recipients are subscriptions."""
    if not request.user.email:
        messages.error(request, "Your account has no email address. An admin can add one.")
    else:
        data = _export_data(request, name)
        message = mail.compose(data, request.user.email)
        mail.attach(message, data, pdf=True)
        message.send(fail_silently=False)
        messages.success(request, f"Sent to {request.user.email}.")
    query = {k: request.POST[k] for k in ("b", "o", *FILTERS) if request.POST.get(k)}
    return redirect(reverse("reports:group", args=[name]) + (f"?{urlencode(query)}" if query else ""))


# ------------------------------------------------------------ results (RTLweb witbeResults / witbeSteps)

DAYS = (1, 2, 3, 7, 14, 30)


def _db(request):
    ok, error = source.available()
    return None if ok else render(request, "reports/setup.html", {"error": error}, status=503)


def results_list(request):
    if (down := _db(request)) is not None:
        return down
    try:
        days = max(1, min(int(request.GET.get("days", 1)), 90))
    except ValueError:
        days = 1
    picked = {name: request.GET.get(name, "") for name, _label in results.FILTERS}
    sort = request.GET.get("sort", "")
    rows, options = results.choose(results.rows(days, fresh=bool(request.GET.get("refresh"))), picked, sort)
    if request.GET.get("format") == "csv":
        return _results_csv(rows)
    counts = Counter(r.mark for r in rows)
    return render(request, "reports/results.html", {
        "rows": rows, "days": days, "day_choices": sorted({*DAYS, days}), "sort": sort, "sorts": results.SORTS,
        "filters_": [(name, label, options[name], picked[name]) for name, label in results.FILTERS],
        "counts": [(k, label, counts[k]) for k, label in (("P", "Passed"), ("F", "Failed"), ("I", "Incomplete"),
                                                          ("W", "Running"))],
    })


def _results_csv(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["result_id", "device", "model", "provider", "version", "start", "end", "seconds", "status",
                     "verification", "reason", "script", "jenkins"])
    for r in rows:
        writer.writerow([exports._safe(v) for v in (
            r.id, r.device, r.model, r.provider, r.version, r.started, r.ended or "",
            int(r.seconds) if r.seconds is not None else "", r.status, r.triage.get("group", ""),
            r.triage.get("reason", ""), r.script, r.jenkins)])
    response = HttpResponse(buffer.getvalue().encode("utf-8-sig"), content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="witbe-results.csv"'
    return response


@admin_required
def triage_details(request):
    """Everything witbe_triage says about the failed runs. Admins only, linked from Results and nowhere else."""
    if (down := _db(request)) is not None:
        return down
    try:
        days = max(1, min(int(request.GET.get("days", 14)), 90))
    except ValueError:
        days = 14
    one = request.GET.get("result", "")
    found = triage.runs(days, int(one) if one.isdecimal() else None)
    counts, group = Counter(r["group"] for r in found), request.GET.get("group", "")
    return render(request, "reports/triage.html", {
        "runs": [r for r in found if not group or r["group"] == group], "total": len(found), "one": one,
        "days": days, "day_choices": sorted({*DAYS, days}), "group": group, "checked": sum(r["checked"] for r in found),
        "groups": [(g, counts[g]) for g in (*triage.GROUPS.values(), triage.UNCLEAR) if counts[g]],
    })


@require_POST
@admin_required
def triage_check(request):
    """Save a person's check of a triage answer, then back to the page it came from."""
    p = request.POST
    try:
        group = p.get("group", "")
        store.check_triage(request.user.get_username(), int(p.get("id") or 0), p.get("seen", ""), group,
                           p.get(f"cause_{group}", ""), p.get("comment"))
        messages.success(request, "Saved. Triage uses this check within about 5 minutes.")
    except store.Refused as exc:
        messages.error(request, f"Not saved. {exc}")
    except ValueError:
        messages.error(request, "Not saved. Unknown triage answer.")
    except DatabaseError as exc:
        messages.error(request, f"Not saved. The database refused the change: {exc}")
    results.forget()
    back = p.get("next", "")
    return redirect(back if url_has_allowed_host_and_scheme(back, None) else reverse("reports:triage"))


def _check(request, row):
    """The check form on a run's page: for admins, when triage has looked at the run."""
    if not request.user.is_superuser or not row.triage:
        return None
    try:
        return next(iter(triage.runs(0, row.id)), None)
    except DatabaseError:
        return None


def result_logs(request, result_id):
    if (down := _db(request)) is not None:
        return down
    row = results.one(result_id)
    if row is None:
        raise Http404("Unknown result")
    return render(request, "reports/logs.html", {
        "row": row, "phases": results.phases(row), "check": _check(request, row),
        # the report's page for it (history, attempts), when the report has it
        "in_report": any(r.result_id == result_id for r in source.load().runs),
    })

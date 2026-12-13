"""Planner: suites, cycles, daily/weekly plans and datasets.

Reads through the read-only models; every write goes through planner.store.
"""

from collections import Counter
from datetime import date, datetime
from functools import wraps
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from planner import store
from planner.models import Change
from portal.roles import admin_required
from reports import source
from reports.report import Report
from witbesource import models as src

KNOWN_GROUPS = ["daily", "weekly", "watershed", "nfr", "stress", "stability"]
PIN_SETTINGS = ["Never", "Standard", "Individual"]


def planner_page(view):
    @wraps(view)
    @admin_required
    def inner(request, *args, **kwargs):
        ok, error = source.available()
        if not ok:
            return render(request, "reports/setup.html", {"error": error}, status=503)
        request.groups = Report(source.load()).groups  # for the menu
        if request.method == "POST":
            try:
                result = view(request, *args, **kwargs)
            except store.Refused as exc:
                messages.error(request, str(exc))
                return redirect(request.get_full_path())
            except (ValueError, TypeError):
                messages.error(request, "A value is not valid. Numbers and dates must be complete.")
                return redirect(request.get_full_path())
            except DatabaseError as exc:
                messages.error(request, f"The database refused the change: {exc}")
                return redirect(request.get_full_path())
            source.forget()  # the reports read the new state at once
            return result
        return view(request, *args, **kwargs)

    return inner


def _back(request, **query):
    url = reverse(request.resolver_match.view_name)
    query = {k: v for k, v in query.items() if v not in (None, "")}
    return redirect(url + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else ""))


def _int(value):
    return int(value) if str(value or "").strip() else None


def _ids(values):
    return {int(v) for v in values}


def _when(value):
    """From <input type=datetime-local>: local time, as the Witbe database keeps it."""
    return datetime.fromisoformat(value) if value else None


def _day(value):
    return date.fromisoformat(value) if value else None


def _base(request, tab, **context):
    return {"tab": tab, "groups": request.groups} | context


RECENT = 3


def _find(request, tab, one, items, chosen_id=None, filters=()):
    """The search box on top of each tab: what it searches, the last few opened, optional status chips.

    items: (id, name, detail, status) tuples. Opened items are remembered in the session, per tab.
    """
    key = f"planner_recent_{tab}"
    recent = [i for i in request.session.get(key, []) if i != chosen_id]
    if chosen_id is not None:
        recent = [chosen_id] + recent
        request.session[key] = recent[:RECENT * 2]
    names = {i: name for i, name, _d, _s in items}
    chips = []
    for label, statuses, tone in filters:
        chips.append({"label": label, "statuses": statuses, "tone": tone,
                      "count": sum(1 for _i, _n, _d, st in items if st in statuses.split())})
    return {
        "one": one,
        "items": [{"id": i, "name": n, "detail": d, "status": st} for i, n, d, st in items],
        "recent": [(i, names[i]) for i in recent if i in names and i != chosen_id][:RECENT],
        "filters": chips,
    }


# -------------------------------------------------------------- lookups


def _models():
    found = {m for m in src.Device.objects.exclude(device_type="Robot").values_list("witbe_model", flat=True) if m}
    found |= {m for m in src.SuiteInfo.objects.values_list("witbe_model", flat=True) if m}
    return sorted(found)


def _providers():
    found = {p for p in src.Device.objects.exclude(device_type="Robot").values_list("provider", flat=True) if p}
    found |= {a for a in src.App.objects.filter(enabled=1).values_list("app_name", flat=True) if a}
    return sorted(found)


def _versions(model, provider):
    """Versions of the devices a cycle of this suite can run on (execution's V2 match)."""
    devices = src.Device.objects.filter(witbe_model=model)
    if provider:
        with_app = set(src.App.objects.filter(enabled=1, app_name=provider).values_list("witbe_name", flat=True))
        devices = [d for d in devices if d.provider == provider or d.witbe_name in with_app]
    return Counter((d.software_version or "").strip() for d in devices if (d.software_version or "").strip())


def _repo_scripts():
    root = getattr(settings, "PYTHON_SCRIPTS_DIR", "")
    if not root or not (Path(root) / "Scripts").is_dir():
        return None
    return sorted(str(p.relative_to(root)).replace("\\", "/") for p in (Path(root) / "Scripts").rglob("*.py")
                  if p.name != "__init__.py" and "__pycache__" not in p.parts)


def _scripts():
    repo = _repo_scripts()
    if repo is not None:
        return repo, set(repo)
    known = {source.clean_script(s) for s in src.SuiteDetail.objects.values_list("script_name", flat=True)}
    known |= {source.clean_script(s) for s in src.Result.objects.values_list("script", flat=True).distinct()}
    return sorted(s for s in known if s.startswith("Scripts/")), None


def _datasets():
    return list(src.DatasetInfo.objects.order_by("dataset_name").values_list("dataset_name", flat=True))


# --------------------------------------------------------------- suites


@planner_page
def suites(request):
    user = request.user.get_username()
    if request.method == "POST":
        do, pk = request.POST.get("do"), _int(request.POST.get("id"))
        p = request.POST
        if do == "create":
            pk = store.create_suite(user, p["name"], p["model"], p.get("provider"), p.get("group"), p.get("priority"))
            messages.success(request, "Suite created.")
        elif do == "update":
            store.update_suite(user, pk, p["name"], p["model"], p.get("provider"), p.get("group"), p.get("priority"))
            messages.success(request, "Saved.")
        elif do == "delete":
            store.delete_suite(user, pk)
            messages.success(request, "Suite deleted.")
            return _back(request)
        elif do == "add":
            store.add_suite_script(user, pk, p["script"], p.get("dataset"))
        elif do == "remove":
            store.remove_suite_script(user, _int(p["row"]))
        elif do == "replace":
            store.replace_suite_script(user, _int(p["row"]), p["script"])
            messages.success(request, "Script path changed. Cycles made from now on use it.")
        else:
            raise Http404("Unknown action")
        return _back(request, id=pk)

    suites_ = list(src.SuiteInfo.objects.order_by("suite_name", "witbe_model"))
    chosen = next((s for s in suites_ if str(s.id) == request.GET.get("id")), None)
    scripts, in_repo = _scripts()
    find = _find(request, "suites", "suite", [
        (s.id, s.suite_name, " · ".join(x for x in (s.test_group or "no group", s.witbe_model, s.provider) if x), "")
        for s in suites_], chosen.id if chosen else None)
    context = _base(request, "suites", find=find, chosen=chosen, models=_models(), providers=_providers(),
                    scripts=scripts, datasets=_datasets(), repo=in_repo is not None,
                    new=request.GET.get("new") == "1", edit=request.GET.get("edit") == "1",
                    group_names=sorted({s.test_group for s in suites_ if s.test_group} | set(KNOWN_GROUPS)))
    if chosen:
        rows = list(src.SuiteDetail.objects.filter(witbe_suites_info_id=chosen.id).order_by("id"))
        context["rows"] = [(r, in_repo is not None and source.clean_script(r.script_name) not in in_repo)
                           for r in rows]
        context["cycles"] = src.CycleInfo.objects.filter(suite_info_id=chosen.id).count()
    return render(request, "planner/suites.html", context)


# --------------------------------------------------------------- cycles

CYCLES_SEARCHED = 500
CYCLE_FILTERS = [("Running", "Running", "P"), ("Waiting", "New Paused", "I"), ("Done", "Completed Closed", "W")]
ROW_STATES = [("P", "passed"), ("F", "failed"), ("I", "incomplete"), ("R", "running"), ("W", "waiting")]


def _row_state(row, finished):
    """Passed, failed, incomplete, running or waiting. Jenkins done without a result is incomplete."""
    if not row.jenkins_url:
        return "W"
    if not row.result_status:
        still = not finished and (row.jenkins_status or "").strip().upper() in ("", "RUNNING", "QUEUED", "IN_PROGRESS")
        return "R" if still else "I"
    return {"passed": "P", "failed": "F"}.get(row.result_status.strip().lower(), "I")


def _not_passed(cycle, rows):
    """(row, state) of each test to run again: failed, incomplete, or never run in a cycle that is over.

    A test that already got a newer copy counts once. Copies of a dataset row are attempts of one test, and the
    last Passed or Failed one counts. Other scripts can be in a cycle several times on purpose, so there only a
    row that was run again from here (the change log knows) is left out.
    """
    finished = cycle.cycle_status in ("Completed", "Closed")
    over = finished or bool(cycle.deadline and cycle.deadline <= timezone.now())
    again = {d.rsplit(" ", 1)[-1] for d in Change.objects.filter(
        table="witbe_cycles_details", action="create", row_id__in=[r.id for r in rows],
        details__startswith="rerun of row ").values_list("details", flat=True)}
    found, cases = [], {}
    for row in rows:
        state = _row_state(row, finished)
        if row.test_time_window:
            cases.setdefault((row.script_name, row.pin_state, row.pin_age, row.pin_viewing_window_always,
                              row.test_content_age, row.test_time_window), []).append((row, state))
        elif (state in "FI" or state == "W" and over) and str(row.id) not in again:
            found.append((row, state))
    for attempts in cases.values():
        if any(state == "R" or state == "W" and not over for _r, state in attempts):
            continue  # it still gets its turn in this cycle
        verdicts = [a for a in attempts if a[1] in "PF"]
        last = (verdicts or [a for a in attempts if a[1] == "I"] or attempts)[-1]
        if last[1] != "P":
            found.append(last)
    return sorted(found, key=lambda a: a[0].id)


def _plan_window(cycle):
    """The window of the plan that made the cycle: the queue starts its rows only inside it."""
    plan = src.CyclePlan.objects.filter(id=cycle.plan_id).first() if cycle and cycle.plan_id else None
    return plan.test_window if plan else ""


@planner_page
def cycles(request):
    user = request.user.get_username()
    if request.method == "POST":
        p, do = request.POST, request.POST.get("do")
        pk = _int(p.get("id"))
        if do == "create":
            start = None if p.get("when") == "now" else _when(p.get("start"))
            pk, count = store.create_cycle(user, _int(p["suite"]), p["name"], p["version"], start,
                                           _when(p.get("deadline")), p.get("priority"),
                                           _ids(p.getlist("script")), _int(p.get("runs")) or 1)
            messages.success(request, f"Cycle created with {count} rows.")
        elif do == "again":
            start = None if p.get("when") == "now" else _when(p.get("start"))
            pk, count = store.rerun_cycle(user, pk, _ids(p.getlist("row")), p["name"], p["version"], start,
                                          _when(p.get("deadline")), p.get("priority"))
            messages.success(request, f"Cycle created with {count} test{'' if count == 1 else 's'} to run again.")
        elif do == "update":
            store.set_cycle(user, pk, _when(p.get("deadline")), p.get("priority"),
                            {"pause": True, "resume": False}.get(p.get("state")))
            messages.success(request, "Saved.")
        elif do == "rerun":
            store.rerun_row(user, _int(p["row"]))
            window = _plan_window(src.CycleInfo.objects.filter(id=pk).first())
            messages.success(request, "Queued again as a new row." + (
                f" It starts only inside the plan's window, {window}." if window else ""))
        elif do == "delete":
            store.delete_cycle(user, pk)
            messages.success(request, "Cycle deleted.")
            return _back(request)
        else:
            raise Http404("Unknown action")
        return _back(request, id=pk)

    cycles_ = list(src.CycleInfo.objects.order_by("-id")[:CYCLES_SEARCHED])
    suites_ = {s.id: s for s in src.SuiteInfo.objects.all()}
    chosen = next((c for c in cycles_ if str(c.id) == request.GET.get("id")), None)
    if chosen is None and request.GET.get("id"):
        chosen = src.CycleInfo.objects.filter(id=_int(request.GET["id"])).first()
    new = request.GET.get("new") == "1" or bool(request.GET.get("suite"))
    again = src.CycleInfo.objects.filter(id=_int(request.GET.get("again"))).first()
    suite_id = _int(request.GET.get("suite")) or (next(iter(suites_)) if suites_ else None)
    if again:
        new, chosen, suite_id = True, None, again.suite_info_id
    suite = suites_.get(suite_id) if new else None
    find = _find(request, "cycles", "cycle", [
        (c.id, c.cycle_name, f"{c.id} · {c.software_version} · {c.cycle_status}", c.cycle_status) for c in cycles_],
        chosen.id if chosen else None, CYCLE_FILTERS)
    context = _base(request, "cycles", find=find, chosen=chosen, new=new, edit=request.GET.get("edit") == "1",
                    suites=sorted(suites_.values(), key=lambda s: (s.suite_name or "", s.witbe_model or "")),
                    suite=suite, now=datetime.now().strftime("%Y-%m-%dT%H:%M"))
    if suite:
        context["versions"] = _versions(suite.witbe_model, suite.provider).most_common()
        context["version"] = next(iter(v for v, _n in context["versions"]), "")
        if again:
            tests = _not_passed(again, list(src.CycleDetail.objects.filter(cycle_info_id=again.id).order_by("id")))
            states = {"F": "failed", "I": "incomplete", "W": "never ran"}
            context |= {"again": again, "tests": [(row, state, states[state]) for row, state in tests],
                        "has_dataset": any(row.test_time_window for row, _s in tests),
                        "rerun_name": f"{again.cycle_name or 'Cycle'} rerun"[:128]}
            if again.software_version in dict(context["versions"]):
                context["version"] = again.software_version
        else:
            context["scripts"] = list(src.SuiteDetail.objects.filter(witbe_suites_info_id=suite.id).order_by("id"))
            context["has_dataset"] = any(d.dataset_name for d in context["scripts"])
    if chosen:
        rows = list(src.CycleDetail.objects.filter(cycle_info_id=chosen.id).order_by("id"))
        finished = chosen.cycle_status in ("Completed", "Closed")
        counts = Counter(_row_state(r, finished) for r in rows)
        context |= {"rows": rows, "suite_of": suites_.get(chosen.suite_info_id),
                    "progress": [(k, label, counts[k], counts[k] / len(rows) * 100 if rows else 0)
                                 for k, label in ROW_STATES if counts[k]],
                    "done": counts["P"] + counts["F"] + counts["I"], "ran": any(r.jenkins_url for r in rows),
                    "not_passed": len(_not_passed(chosen, rows)), "plan_window": _plan_window(chosen),
                    "sleeping": counts["W"] if chosen.cycle_status == "Closed" else 0}
    return render(request, "planner/cycles.html", context)


# ---------------------------------------------------------------- plans


@planner_page
def plans(request):
    user = request.user.get_username()
    if request.method == "POST":
        p, do = request.POST, request.POST.get("do")
        pk = _int(p.get("id"))
        if do == "save":
            pk = store.save_plan(user, pk, p["name"], _int(p["suite"]), p["window"], _day(p["valid_from"]),
                                 _day(p.get("valid_until")), p.get("priority"), p.get("active") == "on",
                                 _int(p.get("repeat_days")) or 1)
            messages.success(request, "Saved.")
        elif do == "delete":
            store.delete_plan(user, pk)
            messages.success(request, "Plan deleted.")
            return _back(request)
        else:
            raise Http404("Unknown action")
        return _back(request, id=pk)

    plans_ = list(src.CyclePlan.objects.order_by("-active", "plan_name"))
    suites_ = {s.id: s for s in src.SuiteInfo.objects.all()}
    chosen = next((x for x in plans_ if str(x.id) == request.GET.get("id")), None)
    with_dataset = set(src.SuiteDetail.objects.exclude(dataset_name__isnull=True).exclude(dataset_name="")
                       .values_list("witbe_suites_info_id", flat=True))
    plannable = sorted((s for s in suites_.values() if s.id not in with_dataset),
                       key=lambda s: (s.suite_name or "", s.witbe_model or ""))
    find = _find(request, "plans", "plan", [
        (x.id, x.plan_name, " · ".join(v for v in ((suites_[x.suite_info_id].test_group or "")
                                                   if x.suite_info_id in suites_ else "", _every(x), x.test_window,
                                                   "" if x.active else "off") if v), "")
        for x in plans_], chosen.id if chosen else None)
    return render(request, "planner/plans.html", _base(
        request, "plans", find=find, chosen=chosen, suite_of=suites_.get(chosen.suite_info_id) if chosen else None,
        every=_every(chosen) if chosen else "",
        suites=plannable, new=request.GET.get("new") == "1", edit=request.GET.get("edit") == "1",
        today=date.today().isoformat(), made=src.CycleInfo.objects.filter(plan_id=chosen.id).count() if chosen else 0))


def _every(plan):
    days = plan.repeat_days or 1
    return {1: "every day", 7: f"every {plan.valid_from:%A}"}.get(days, f"every {days} days")


# ------------------------------------------------------------- datasets


@planner_page
def datasets(request):
    user = request.user.get_username()
    if request.method == "POST":
        p, do = request.POST, request.POST.get("do")
        pk = _int(p.get("id"))
        if do == "create":
            pk = store.create_dataset(user, p["name"], _int(p.get("copy_from")))
            messages.success(request, "Dataset created.")
        elif do == "add":
            store.add_dataset_row(user, pk, p["pin_state"], _int(p.get("pin_age")), _int(p.get("always")),
                                  p["window"], _int(p["content_age"]), p.get("pin_expected") == "1",
                                  p.get("priority"))
        elif do == "remove":
            store.delete_dataset_row(user, _int(p["row"]))
        elif do == "delete":
            store.delete_dataset(user, pk)
            messages.success(request, "Dataset deleted.")
            return _back(request)
        else:
            raise Http404("Unknown action")
        return _back(request, id=pk)

    sets = list(src.DatasetInfo.objects.order_by("dataset_name"))
    chosen = next((d for d in sets if str(d.id) == request.GET.get("id")), None)
    sizes = Counter(src.DatasetDetail.objects.values_list("dataset_info_id", flat=True))
    find = _find(request, "datasets", "dataset", [(d.id, d.dataset_name, f"{sizes[d.id]} rows", "") for d in sets],
                 chosen.id if chosen else None)
    context = _base(request, "datasets", find=find, sets=sets, chosen=chosen, pin_settings=PIN_SETTINGS,
                    new=request.GET.get("new") == "1", copy=_int(request.GET.get("copy")))
    if chosen:
        rows = list(src.DatasetDetail.objects.filter(dataset_info_id=chosen.id).order_by("pin_state", "id"))
        context |= {"rows": rows, "windows": sorted({r.test_time_window for r in rows}),
                    "used_by": sorted(set(src.SuiteInfo.objects.filter(id__in=src.SuiteDetail.objects.filter(
                        dataset_name=chosen.dataset_name).values("witbe_suites_info_id")).values_list(
                        "suite_name", flat=True)))}
    return render(request, "planner/datasets.html", context)


@planner_page
def log(request):
    return render(request, "planner/log.html", _base(request, "log", changes=Change.objects.all()[:300]))

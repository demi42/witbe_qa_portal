"""Read the Witbe database and turn it into a flat list of runs.

Only this file queries the Witbe tables for the pages. The result is cached for
a minute, so several people browsing cost one read of the live database.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.core.cache import cache
from django.db import connections
from django.utils import timezone

from reports.models import Group, ScheduleLabel, ScriptMove
from witbesource import models as src

WINDOW_DAYS = 70
CACHE_SECONDS = 60
CACHE_KEY = "reports-data"
#: Never cut silently: reaching this sets `truncated`, and every page says so.
MAX_RESULTS = 50_000
CHUNK = 1000

#: Anything that is not a verdict from the test itself is Incomplete. That
#: includes the Jenkins build statuses that execution writes into
#: witbe_results.status for hung runs: a SUCCESS there is not a test pass.
VERDICTS = {"passed": "P", "failed": "F", "running": "W"}

FAMILIES = {"mobile": "Mobile", "stb": "STB", "smarttv": "Smart TV"}
TYPES = {"smoke": "Smoke", "watershed": "Watershed", "nfr": "Performance", "stress": "Stress",
         "stability": "Stability", "vqa": "VQA"}
TYPE_ORDER = list(TYPES.values())
NOT_TESTS = {"utilities"}


def status_of(raw: str | None) -> str:
    return VERDICTS.get((raw or "").strip().casefold(), "I")


def devices_of(raw: str | None) -> list[str]:
    """witbe_schedule.devices is a JSON list, e.g. ["Mobile-x101-1"]."""
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        value = re.split(r"[,;\s]+", raw or "")
    if isinstance(value, str):
        value = [value]
    return [str(d).strip() for d in value if str(d).strip()] if isinstance(value, list) else []


def clean_script(raw: str | None) -> str:
    path = re.sub(r"/+", "/", (raw or "").strip().replace("\\", "/"))
    return path[2:] if path.startswith("./") else path


#: renamed device models: old name -> new name, so a test keeps one identity across the rename
#: (witbe_results.model_name comes from the Witbe box and may keep the old name)
MODEL_ALIASES = {"Android Phone": "Android"}
PHONES = {"Android", "iOS"}  # models that split the Mobile platform: both phones run the same scripts


def script_moves() -> dict[str, str]:
    """Old path to current path, following a script that moved more than once."""
    moves = {clean_script(o): clean_script(n) for o, n in ScriptMove.objects.values_list("old", "new")}
    out = {}
    for old in moves:
        new, seen = moves[old], {old}
        while new in moves and new not in seen:
            seen.add(new)
            new = moves[new]
        out[old] = new
    return out


@dataclass(frozen=True)
class ScriptInfo:
    family: str
    type: str
    app: str
    name: str
    group: str = ""


def script_info(script: str) -> ScriptInfo | None:
    """Scripts/<family>/<type>/[<app>/][<group>/]<name>.py, or None if it is not a test."""
    parts = script.split("/")
    if len(parts) < 4 or parts[0] != "Scripts" or parts[2].casefold() in NOT_TESTS:
        return None
    raw = parts[2]
    return ScriptInfo(
        family=FAMILIES.get(parts[1].casefold(), parts[1]),
        type=TYPES.get(raw.casefold(), raw.capitalize()),
        app=parts[3] if len(parts) > 4 else "",
        name=re.sub(r"\.py$", "", parts[-1]),
        group=parts[4].casefold() if len(parts) > 5 else "",
    )


def platform_of(info: ScriptInfo, model: str) -> str:
    """The script's family, except that Mobile is Android or iOS when the model says so."""
    return model if info.family == "Mobile" and model in PHONES else info.family


@dataclass(frozen=True)
class Watershed:
    setting: str
    pin_age: int | None
    always: int | None
    content_age: int | None
    window: str

    @property
    def block(self) -> str:
        if self.setting.casefold() != "individual":
            return self.setting
        return f"{self.setting}, " + ("around the clock" if self.always else "06-20")

    @property
    def label(self) -> str:
        pin = f", PIN from {self.pin_age}" if self.pin_age is not None else ""
        return f"{self.block}{pin}, content {self.content_age}+, {self.window}"


@dataclass
class Run:
    script: str
    model: str
    status: str  # P, F, I, or W (waiting or still running)
    group: str = Group.OTHER
    source: str = "direct"
    source_id: int | None = None
    result_id: int | None = None
    started: datetime | None = None
    ended: datetime | None = None
    build: str = ""
    device: str = ""
    jenkins_url: str = ""
    raw_status: str = ""
    watershed: Watershed | None = None
    pin_expected: bool | None = None
    #: when a queued row was meant to run: puts it in its day before it starts
    planned_at: datetime | None = None

    @property
    def key(self):
        return (self.script, self.model, self.watershed)

    @property
    def seconds(self):
        return (self.ended - self.started).total_seconds() if self.started and self.ended else None

    @property
    def link(self):
        return self.jenkins_url if self.jenkins_url.startswith(("http://", "https://")) else ""


@dataclass
class Data:
    runs: list[Run] = field(default_factory=list)
    #: (group, script, model) of active labelled schedules: what a day or week should contain
    planned: set = field(default_factory=set)
    truncated: bool = False
    loaded_at: datetime | None = None


def available() -> tuple[bool, str]:
    try:
        with connections["witbe"].cursor() as cursor:
            cursor.execute("SELECT 1")
        return True, ""
    except Exception as exc:  # shown on the setup page
        return False, str(exc)


def load(fresh: bool = False) -> Data:
    data = None if fresh else cache.get(CACHE_KEY)
    if data is None:
        data = _read()
        cache.set(CACHE_KEY, data, CACHE_SECONDS)
    return data


def forget():
    cache.delete(CACHE_KEY)


def _chunks(values):
    values = sorted(values)
    for start in range(0, len(values), CHUNK):
        yield values[start : start + CHUNK]


def _url(raw: str | None) -> str:
    return (raw or "").strip().rstrip("/")


RESULT_FIELDS = ("id", "device_name", "model_name", "script", "start_time", "end_time", "status", "jenkins_url")


def _read() -> Data:
    since = timezone.now() - timedelta(days=WINDOW_DAYS)
    data = Data(loaded_at=timezone.now())
    schedule_group = {k: Group(v) for k, v in ScheduleLabel.objects.values_list("schedule_id", "group")}

    recent = src.Result.objects.filter(start_time__gte=since).order_by("-id").values(*RESULT_FIELDS)
    rows = list(recent[: MAX_RESULTS + 1])
    data.truncated = len(rows) > MAX_RESULTS
    results = {r["id"]: r for r in rows[:MAX_RESULTS]}

    logs = list(
        src.ScheduleLog.objects.filter(run_time__gte=since).values(
            "schedule_id", "device", "run_time", "jenkins_url", "test_id"
        )
    )
    suites = {s["id"]: s for s in src.SuiteInfo.objects.values("id", "witbe_model", "test_group")}
    cycles = {c.id: c for c in src.CycleInfo.objects.only(
        "id", "suite_info_id", "software_version", "cycle_status", "scheduled_start")}
    cycle_group = {i: Group((suites.get(c.suite_info_id) or {}).get("test_group")) for i, c in cycles.items()}
    # Read whole, with their queued rows (the expected set): cycles of a run group whatever their age, and
    # recent daily and weekly cycles. Other cycles only for rows that ran.
    whole = {i for i, c in cycles.items() if cycle_group[i].unit == "run" and cycle_group[i] != Group.OTHER
             or cycle_group[i] != Group.OTHER and c.scheduled_start and c.scheduled_start >= since}
    details = list(src.CycleDetail.objects.filter(cycle_info_id__in=whole))
    details += src.CycleDetail.objects.filter(start_time__gte=since, jenkins_url__isnull=False).exclude(
        cycle_info_id__in=whole
    )

    linked = {d.result_id for d in details} | {row["test_id"] for row in logs}
    missing = {i for i in linked if i and i > 0} - results.keys()
    for ids in _chunks(missing):
        for r in src.Result.objects.filter(id__in=ids).values(*RESULT_FIELDS):
            results[r["id"]] = r

    snapshots = {}
    for ids in _chunks(results):
        for row in src.DeviceResult.objects.filter(result_id__in=ids).values(
            "result_id", "witbe_model", "software_version"
        ):
            snapshots[row["result_id"]] = row

    device_model = dict(src.Device.objects.values_list("witbe_name", "witbe_model"))
    scripts = dict(src.Schedule.objects.values_list("id", "script"))
    by_url = {}
    for r in results.values():
        url = _url(r["jenkins_url"])
        if url and url != "undef":
            by_url.setdefault(url, r["id"])  # newest first, so the last run of a build wins
    used = set()

    def run_for(result_id, **kw) -> Run:
        r = results.get(result_id)
        snap = snapshots.get(result_id) or {}
        if r:
            used.add(result_id)
            kw.setdefault("model", snap.get("witbe_model") or r["model_name"])
            kw.setdefault("script", clean_script(r["script"]))
            kw = {"started": r["start_time"], "status": status_of(r["status"]), "raw_status": r["status"]} | kw
            kw |= {"ended": r["end_time"], "device": r["device_name"], "result_id": result_id}
            kw.setdefault("jenkins_url", r["jenkins_url"] or "")
            kw["build"] = kw.get("build") or (snap.get("software_version") or "").strip()
        return Run(**kw)

    for d in details:
        cycle = cycles.get(d.cycle_info_id)
        if cycle is None:
            continue
        shed = None
        if d.test_time_window:
            shed = Watershed(d.pin_state or "", d.pin_age, d.pin_viewing_window_always, d.test_content_age,
                             d.test_time_window)
        kw = {
            "script": clean_script(d.script_name),
            "model": (suites.get(cycle.suite_info_id) or {}).get("witbe_model") or "",
            "group": cycle_group[d.cycle_info_id],
            "planned_at": cycle.scheduled_start,
            "source": "cycle",
            "source_id": d.cycle_info_id,
            "build": (cycle.software_version or "").strip(),
            "watershed": shed,
            "pin_expected": None if d.test_pin_expected is None else bool(d.test_pin_expected),
        }
        if not d.jenkins_url:  # queued; start_time here can mean "not before"
            closed = (cycle.cycle_status or "").casefold() == "closed"
            data.runs.append(Run(status="W", raw_status="not run" if closed else "waiting", **kw))
            continue
        kw["jenkins_url"] = d.jenkins_url
        result_id = d.result_id if d.result_id and d.result_id > 0 else by_url.get(_url(d.jenkins_url))
        if result_id in results:
            data.runs.append(run_for(result_id, **kw))
        else:
            # -1 or a finished build without a result row: it ran but left no verdict.
            done = d.result_id is not None or d.jenkins_status
            data.runs.append(Run(status="I" if done else "W", started=d.start_time,
                                 raw_status="no result" if done else "running", **kw))

    for row in logs:
        result_id = row["test_id"] if row["test_id"] and row["test_id"] > 0 else by_url.get(_url(row["jenkins_url"]))
        kw = {"group": schedule_group.get(row["schedule_id"], Group.OTHER), "source": "schedule",
              "source_id": row["schedule_id"], "jenkins_url": row["jenkins_url"] or ""}
        if result_id in results:
            data.runs.append(run_for(result_id, **kw))
        else:
            done = row["test_id"] is not None
            data.runs.append(Run(
                script=clean_script(scripts.get(row["schedule_id"])), model=device_model.get(row["device"]) or "",
                status="I" if done else "W", started=row["run_time"], device=row["device"],
                raw_status="no result" if done else "running", **kw))

    for result_id, r in results.items():
        # jenkins_url "undef" means a developer's local run.
        if result_id not in used and _url(r["jenkins_url"]) not in ("", "undef"):
            data.runs.append(run_for(result_id))

    # end_time is not read: it can be 0000-00-00 (no end), which the driver
    # returns as text, and execution ignores it for cron rows anyway.
    planned = src.Schedule.objects.filter(active=1, start_time__lte=timezone.now()).only("id", "script", "devices")
    for s in planned:
        group = schedule_group.get(s.id)
        if group in (Group.DAILY, Group.WEEKLY):
            for device in devices_of(s.devices):
                data.planned.add((group, clean_script(s.script), device_model.get(device) or ""))

    # a moved script keeps its history: runs under an old path count as the current one
    moves = script_moves()
    for r in data.runs:
        r.script = moves.get(r.script, r.script)
        r.model = MODEL_ALIASES.get(r.model, r.model)
    data.planned = {(g, moves.get(sc, sc), MODEL_ALIASES.get(m, m)) for g, sc, m in data.planned}
    data.runs = [r for r in data.runs if script_info(r.script)]
    return data


# ------------------------------------------------------------------ steps

PIN_STEP = "PIN and A/V check"
NOT_THE_PLACE = {"Result", "Exception", "Failure screenshot"}


def last_failed_step(result_ids) -> dict[int, str]:
    """Where a run went wrong. For watershed the step text says what was wrong.

    A failed step is not always the cause: tests can pass with a failed step.
    """
    out = {}
    for ids in _chunks({i for i in result_ids if i}):
        rows = src.Step.objects.filter(result_id__in=ids, step_status="Failed").order_by("result_id", "step_idx")
        for row in rows.values("result_id", "step_name", "step_comment"):
            if row["step_name"] == PIN_STEP:
                out[row["result_id"]] = (row["step_comment"] or PIN_STEP)[:80]
            elif row["step_name"] not in NOT_THE_PLACE:
                out[row["result_id"]] = row["step_name"]
    return out


def steps(result_id: int):
    return list(src.Step.objects.filter(result_id=result_id).order_by("step_idx"))


TIMES = {"App launch time": ("avg", "min", "max"), "VOD start time": ("avg_s", "min_s", "max_s")}
#: newer tests write the times as text: "avg=1.2s min=0.9s max=1.6s (valid 5/5)"
SUMMARIES = {"VOD start time summary", "Live start time summary"}
LOOPS = {"Stress loop finished", "Menu navigation stress", "Success rate"}


def measurements(result_ids) -> dict[int, dict]:
    """Seconds and loop counts, read from step text because no column holds them."""
    out = {}
    for ids in _chunks({i for i in result_ids if i}):
        rows = src.Step.objects.filter(result_id__in=ids, step_name__in=[*TIMES, *SUMMARIES, *LOOPS])
        for row in rows.values("result_id", "step_name", "step_comment"):
            text = row["step_comment"] or ""
            try:
                body = json.loads(text)
            except ValueError:
                body = {}
            body = body if isinstance(body, dict) else {}
            if row["step_name"] in SUMMARIES:
                found = dict(re.findall(r"(avg|min|max)=([\d.]+)s", text))
                if "avg" in found:
                    avg = float(found["avg"])
                    out[row["result_id"]] = {"avg": avg, "min": float(found.get("min", avg)),
                                             "max": float(found.get("max", avg)), "limit": None}
            elif row["step_name"] in TIMES:
                avg, low, high = (body.get(k) for k in TIMES[row["step_name"]])
                if isinstance(avg, int | float):
                    out[row["result_id"]] = {"avg": avg, "min": low or avg, "max": high or avg,
                                             "limit": body.get("max_sec")}
            elif isinstance(body.get("loops"), int) and isinstance(body.get("done"), int):
                out[row["result_id"]] = {"done": body["done"], "target": body["loops"]}
            elif match := re.match(r"(\d+)/(\d+)", text):
                out[row["result_id"]] = {"done": int(match[1]), "target": int(match[2])}
    return out

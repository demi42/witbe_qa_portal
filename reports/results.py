"""Every test result as the Witbe DB has it, and one result's steps: the RTLweb
witbeResults and witbeSteps pages (user, 2026-12-07). Raw rows, not the report's
grouping: sandbox scripts and odd statuses show too.

Not RTLweb's device tools (Asda, SysInfo, Poke): they need the device IP, which
the read-only grant leaves out, and Rerun and Flash are actions, not results.

Cached: the list for a minute per number of days (Refresh skips it); a finished
result's steps for a day, a running one's for half a minute.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from reports.source import status_of
from witbesource import models as src

LIST_SECONDS = 60
STEPS_SECONDS = {True: 24 * 3600, False: 30}  # finished or not
#: shown under the step they lead to, behind a "+": the screenshots and debug lines
DETAIL_TYPES = {"screenshot"}
DETAIL_LEVELS = {"DEBUG"}
#: RTLweb starts a step's clip this many seconds before the step
LEAD = 20
FILTERS = (("device", "Device"), ("model", "Model"), ("provider", "Provider"), ("version", "Version"),
           ("script", "Script"), ("status", "Status"))
SORTS = {"start": "Start", "end": "End", "id": "Result", "device": "Device", "script": "Script"}


@dataclass
class Row:
    id: int
    device: str
    model: str
    script: str
    status: str  # as the DB has it
    started: datetime
    ended: datetime | None
    jenkins: str = ""
    log_path: str = ""
    run_uuid: str = ""
    provider: str = ""
    version: str = ""
    environment: dict = field(default_factory=dict)

    @property
    def mark(self):
        return status_of(self.status) if self.ended else "W"

    @property
    def seconds(self):
        return (self.ended - self.started).total_seconds() if self.ended else None

    @property
    def name(self):
        return self.script.rsplit("/", 1)[-1]

    @property
    def log_dir(self):
        return self.environment.get("WITBE_LOG_DIR") or self.log_path.rsplit("/", 1)[0]

    @property
    def video(self):
        return files_url(f"{self.log_dir}/{self.run_uuid}.mp4") if self.run_uuid and self.log_dir else ""

    @property
    def video_start(self):
        raw = self.environment.get("video_starttime")
        try:
            return datetime.fromisoformat(raw) if raw else None
        except ValueError:
            return None

    @property
    def links(self):
        """(label, url) for every place this result left something."""
        out = []
        if self.jenkins.startswith(("http://", "https://")):
            out.append(("Jenkins", self.jenkins))
        if self.log_dir:
            out.append(("Folder", files_url(self.log_dir, folder=True)))
        if self.log_path:
            out.append(("Log", files_url(self.log_path)))
        build = re.search(r"/(\d+)/?$", self.jenkins)
        if build and settings.WITBE_FILES_URL:
            job = self.jenkins.rstrip("/").rsplit("/", 2)[-2]
            out.append(("Console", files_url(f"{settings.WITBE_FILES_MOUNT}/mycloud/root/witbe_automation/console_logs/"
                                             f"{self.started:%Y%m%d}/{job}/console_log_{build[1]}.html")))
        if self.run_uuid and settings.WITBE_ANALYTICS_URL:
            out.append(("Witbe", settings.WITBE_ANALYTICS_URL + self.run_uuid))
        if self.video:
            out.append(("Video", self.video))
        return [(label, url) for label, url in out if url]


def files_url(path: str, folder=False) -> str:
    """A /mnt/... path on the file server, as a link."""
    base, mount = settings.WITBE_FILES_URL, settings.WITBE_FILES_MOUNT
    if not base or not path or not path.startswith(mount + "/"):
        return ""
    rest = path[len(mount):]
    return f"{base}/.index.php?sort_by=mod&sort_as=desc&dir={rest.lstrip('/')}" if folder else base + rest


def _row(r, device) -> Row:
    try:
        env = json.loads(r["environment"] or "{}")
    except ValueError:
        env = {}
    return Row(
        id=r["id"], device=r["device_name"], model=r["model_name"], script=r["script"] or "",
        status=r["status"] or "", started=r["start_time"], ended=r["end_time"],
        jenkins=(r["jenkins_url"] or "").strip(), log_path=r["log_path"] or "", run_uuid=r["run_uuid"] or "",
        provider=(device or {}).get("provider") or env.get("PROVIDER") or "",
        version=((device or {}).get("software_version") or env.get("SOFWARE_VERSION") or "").strip(),
        environment=env if isinstance(env, dict) else {},
    )


FIELDS = ("id", "device_name", "model_name", "script", "start_time", "end_time", "status", "jenkins_url", "log_path",
          "run_uuid", "environment")


def rows(days: int, fresh=False) -> list[Row]:
    """The results that started in the last `days` days, newest first."""
    key = f"results:{days}"
    found = None if fresh else cache.get(key)
    if found is None:
        since = timezone.now() - timedelta(days=days)
        results = list(src.Result.objects.filter(start_time__gte=since).order_by("-id").values(*FIELDS))
        devices = {d["result_id"]: d for d in src.DeviceResult.objects.filter(
            result_id__in=[r["id"] for r in results]).values("result_id", "provider", "software_version")}
        found = [_row(r, devices.get(r["id"])) for r in results]
        cache.set(key, found, LIST_SECONDS)
    return found


def one(result_id: int) -> Row | None:
    r = src.Result.objects.filter(id=result_id).values(*FIELDS).first()
    if r is None:
        return None
    device = src.DeviceResult.objects.filter(result_id=result_id).values(
        "result_id", "provider", "software_version").first()
    return _row(r, device)


def choose(found: list[Row], picked: dict, sort: str) -> tuple[list[Row], dict]:
    """The rows that match every filter, and per filter the values left by the others."""

    def value(row, name):
        return {"device": row.device, "model": row.model, "provider": row.provider, "version": row.version,
                "script": row.script, "status": row.status}[name]

    def matches(row, skip=None):
        return all(value(row, n) == v for n, v in picked.items() if v and n != skip)

    options = {name: sorted({value(r, name) for r in found if matches(r, name)}, key=str.casefold)
               for name, _label in FILTERS}
    kept = [r for r in found if matches(r)]
    order = {"start": lambda r: r.started, "end": lambda r: r.ended or r.started, "id": lambda r: r.id,
             "device": lambda r: r.device, "script": lambda r: r.script}
    if sort in ("device", "script"):
        kept.sort(key=order[sort])
    elif sort in order:
        kept.sort(key=order[sort], reverse=True)
    return kept, options


@dataclass
class Step:
    idx: int
    time: datetime
    level: str
    type: str
    name: str
    status: str
    comment: str
    image: str
    thumb: str
    detail: bool
    offset: int | None = None  # seconds into the video
    details: list = field(default_factory=list)

    @property
    def pretty(self):
        """JSON comments indented, other text as it is."""
        text = (self.comment or "").strip()
        if text.startswith(("{", "[")):
            try:
                return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
            except ValueError:
                pass
        return text

    @property
    def long(self):
        return len(self.comment or "") > 160


def steps(row: Row) -> list[Step]:
    """Main steps, each holding the screenshot and debug lines that led to it."""
    finished = row.ended is not None
    key = f"steps:{row.id}:{finished}"
    found = cache.get(key)
    if found is None:
        found = list(src.Step.objects.filter(result_id=row.id).order_by("step_idx").values(
            "step_idx", "step_time", "step_level", "step_type", "step_name", "step_status", "step_comment",
            "image_path", "thumb_path"))
        cache.set(key, found, STEPS_SECONDS[finished])
    start = row.video_start
    out, waiting = [], []
    for s in found:
        step = Step(
            idx=s["step_idx"], time=s["step_time"], level=s["step_level"] or "", type=s["step_type"] or "",
            name=s["step_name"] or "", status=s["step_status"] or "", comment=s["step_comment"] or "",
            image=files_url(s["image_path"] or ""), thumb=files_url(s["thumb_path"] or ""),
            detail=(s["step_level"] in DETAIL_LEVELS or (s["step_type"] in DETAIL_TYPES and s["step_level"] == "INFO")),
        )
        if start and row.video and step.time:
            step.offset = max(0, int((timezone.make_naive(step.time) if timezone.is_aware(step.time) else step.time)
                                     .timestamp() - start.timestamp()) - LEAD)
        if step.detail:
            waiting.append(step)
        else:
            step.details, waiting = waiting, []
            out.append(step)
    if waiting:  # lines after the last main step
        out.append(Step(idx=waiting[-1].idx, time=waiting[-1].time, level="", type="", name="After the last step",
                        status="", comment="", image="", thumb="", detail=False, details=waiting))
    return out

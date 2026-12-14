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
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from reports import triage
from reports.source import status_of
from witbesource import models as src

LIST_SECONDS = 60
STEPS_SECONDS = {True: 24 * 3600, False: 30}  # finished or not
#: lines shown as pictures rather than steps
DETAIL_TYPES = {"screenshot", "image"}
#: lines counted on a step instead of named
COUNTED = {"screenshot", "image", "keypress", "ocr", "as_api"}
#: RTLweb starts a step's clip this many seconds before the step
LEAD = 20
FILTERS = (("device", "Device"), ("model", "Model"), ("provider", "Provider"), ("version", "Version"),
           ("script", "Script"), ("status", "Status"))
#: what a comment says about itself, not about the test
BOOKKEEPING = {"platform_variant", "success", "steps", "block", "rows", "duration_s", "ts", "code_from"}
#: "audio=True video=False" in a plain comment
FLAG = re.compile(r"\b(\w+)=(True|False)\b")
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
    triage: dict = field(default_factory=dict)  # why it failed (triage.answer); empty when nobody looked yet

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
    def folder(self):
        return self.script.removeprefix("Scripts/").rpartition("/")[0]

    @property
    def kind(self):
        """The icon of the device: phone, stb or tv."""
        name = self.device.lower()
        return "phone" if name.startswith("mobile") else "stb" if name.startswith("stb") else "tv"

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
        found = _read(src.Result.objects.filter(start_time__gte=since).order_by("-id"))
        cache.set(key, found, LIST_SECONDS)
    return found


def _read(wanted) -> list[Row]:
    results = list(wanted.values(*FIELDS))
    devices = {d["result_id"]: d for d in src.DeviceResult.objects.filter(
        result_id__in=[r["id"] for r in results]).values("result_id", "provider", "software_version")}
    found = [_row(r, devices.get(r["id"])) for r in results]
    why = triage.answers([r.id for r in found if r.mark in "FI"])
    for r in found:
        r.triage = why.get(r.id, {})
    return found


def by_id(result_ids) -> dict[int, Row]:
    """{result id: row}: a group's list of tests shows them as Results does (user, 2026-12-14)."""
    return {r.id: r for r in _read(src.Result.objects.filter(id__in=result_ids))}


def forget():
    """Read the lists again, after a person checked why a run failed."""
    cache.delete_many([f"results:{days}" for days in range(1, 91)])


def one(result_id: int) -> Row | None:
    r = src.Result.objects.filter(id=result_id).values(*FIELDS).first()
    if r is None:
        return None
    device = src.DeviceResult.objects.filter(result_id=result_id).values(
        "result_id", "provider", "software_version").first()
    row = _row(r, device)
    if row.mark in "FI":
        row.triage = triage.answers([row.id]).get(row.id, {})
    return row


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
    offset: int | None = None  # seconds into the video
    variant: str = ""  # set on the row run_step writes when a framework step ends
    inner: tuple = ()  # the steps a step ran itself, by class name ("steps" in its comment)
    data: dict = field(default_factory=dict)  # the comment, when it is a JSON object

    @property
    def failed(self):
        return self.status == "Failed"

    @property
    def debug(self):
        return self.level == "DEBUG"

    @property
    def shot(self):
        """A screenshot line: shown as a picture, not as a step."""
        return self.shot_type and not self.failed

    @property
    def shot_type(self):
        return self.type in DETAIL_TYPES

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
    def summary(self):
        """The comment in one line: the reason, else what was false, else the plain values."""
        if not self.data:
            return (self.comment or "").strip().splitlines()[0][:160] if (self.comment or "").strip() else ""
        for key in ("reason", "problem", "error", "why", "message", "value"):
            if self.data.get(key):
                return str(self.data[key])[:160]
        simple = {k: v for k, v in self.data.items()
                  if k not in BOOKKEEPING and not isinstance(v, (dict, list))}
        false = [k for k, v in simple.items() if v is False]
        if self.failed and false:
            return ", ".join(f"{k}: no" for k in false)[:160]
        return ", ".join(f"{k}: {v}" for k, v in simple.items())[:160]

    @property
    def said(self):
        """A plain comment without its flags: those are facts. JSON says everything in its facts."""
        if self.data:
            return ""
        text = FLAG.sub("", re.sub(r"\(source: \w+\)\s*$", "", self.comment or ""))
        return " · ".join(part for part in (" ".join(x.split()) for x in text.split(" | ")) if part)

    @property
    def facts(self):
        """(label, value) to show as small tags; True and False become a yes or no mark."""
        pairs = self.data.items() if self.data else [(k, v == "True") for k, v in FLAG.findall(self.comment or "")]
        out = []
        for key, value in pairs:
            if isinstance(value, list) and all(not isinstance(v, (dict, list)) for v in value):
                value = ", ".join(str(v) for v in value)
            if key in BOOKKEEPING or value is None or value == "" or isinstance(value, (dict, list)):
                continue
            out.append((key.replace("_", " "), value if isinstance(value, bool) else str(value)[:120]))
        return out

    @property
    def long(self):
        return len(self.comment or "") > 140 or "\n" in (self.comment or "")


def _kinds(rows):
    """[(type, how many)] of the lines that are not steps: screenshots, key presses, text checks."""
    return list(Counter(r.type for r in rows if r.type in COUNTED).items())


@dataclass
class Piece:
    """A line the test logged by name ("Channel 103"), and what led to it: pictures, keys, retries."""

    head: Step | None  # None: only debug lines, nothing named them
    lines: list = field(default_factory=list)

    @property
    def rows(self):
        return [*self.lines, *([self.head] if self.head else [])]

    @property
    def failed(self):
        return bool(self.head and self.head.failed)

    @property
    def warn(self):
        return not self.failed and any(r.failed and not r.debug for r in self.lines)

    @property
    def opens(self):
        return bool(self.lines or self.head.data or self.head.long)

    @property
    def picture(self):
        return next((r for r in reversed(self.rows) if r.thumb), None)

    @property
    def kinds(self):
        return _kinds(self.lines)


@dataclass
class Block:
    """One framework step and the lines it logged while it ran.

    run_step writes a step's row when the step ends, so its lines (taps, screenshots,
    debug, sub-steps) are the rows right before it. Lines the test itself logged
    between two steps land in the next step's block: the rows carry no start time
    that would tell them apart.
    """

    step: Step | None  # None: lines no step closed
    lines: list = field(default_factory=list)
    children: list = field(default_factory=list)  # steps this step ran itself (cleanup, STB setup)
    seconds: float | None = None  # since the step before it ended

    @property
    def title(self):
        return self.step.name if self.step else (self.lines[0].name if self.lines else "")

    @property
    def rows(self):
        return [*self.lines, *([self.step] if self.step else [])]

    @property
    def all_rows(self):
        return [r for c in self.children for r in c.all_rows] + self.rows

    @property
    def pieces(self):
        """Its lines, split at every line with a name of its own."""
        out, waiting = [], []
        for r in self.lines:
            if r.failed and r.shot_type and out and not waiting and r.name == out[-1].head.name:
                out[-1].lines.append(r)  # the picture taken right after a failure
            elif r.debug or r.shot or r.name.startswith("Retry:"):
                waiting.append(r)
            else:
                out.append(Piece(r, waiting))
                waiting = []
        # what no named line followed: pictures and retries stand alone, debug lines stay together
        out += [Piece(r) for r in waiting if not r.debug]
        if debug := [r for r in waiting if r.debug]:
            out.append(Piece(None, debug))
        return out

    @property
    def strip(self):
        """A long list of pieces (a channel sweep) also gets one square per piece."""
        named = [p for p in self.pieces if p.head]
        return named if len(named) >= 12 else []

    @property
    def kinds(self):
        return _kinds(self.all_rows)

    @property
    def failed(self):
        return (self.step.failed if self.step else False) or any(c.failed for c in self.children)

    @property
    def failed_lines(self):
        """Debug lines don't count: a text check that looks again until it finds the text is no failure."""
        return sum(r.failed and not r.debug for r in self.all_rows if r is not self.step)

    @property
    def start(self):
        rows = self.all_rows
        return rows[0].time if rows else None

    @property
    def end(self):
        rows = self.all_rows
        return rows[-1].time if rows else None

    @property
    def picture(self):
        """The screen after the step, else its last screenshot."""
        shots = [r for r in self.all_rows if r.thumb]
        return shots[-1] if shots else None

    @property
    def note(self):
        """One line under the title: why it failed, or what it found."""
        row = next((r for r in self.all_rows if r.failed and r.comment and not r.debug), None) or self.step
        return row.summary if row else ""


@dataclass
class Phase:
    name: str  # Setup, Test, Cleanup, Outcome
    blocks: list

    @property
    def failed(self):
        return any(b.failed or (b.step is None and b.failed_lines) for b in self.blocks)

    @property
    def start(self):
        return next((b.start for b in self.blocks if b.start), None)

    @property
    def end(self):
        return next((b.end for b in reversed(self.blocks) if b.end), None)

    @property
    def seconds(self):
        return (self.end - self.start).total_seconds() if self.start and self.end else None

    @property
    def steps(self):
        return sum(1 for b in self.blocks if b.step)

    @property
    def open(self):
        """Folded when it went well and is not the test itself."""
        return self.failed or self.name in ("Test", "Outcome")


#: the framework's own setup and cleanup steps (Framework/*/base_test.py)
SETUP_STEPS = {"SetupMobileDevice", "SetupSTBForTest", "Wakeup"}
CLEANUP_STEPS = {"DefaultCleanup", "GoHome"}
#: written by BaseTest.__aexit__ after cleanup
OUTCOME = {"Result", "Exception", "Failure screenshot"}
#: the screen when the test broke, written before cleanup starts
BROKE = ("Screen at failure", "Failure screenshot")


def _variant(comment):
    try:
        body = json.loads(comment or "")
    except ValueError:
        return "", (), {}
    if not isinstance(body, dict):
        return "", (), {}
    inner = body.get("steps")
    return str(body.get("platform_variant") or ""), tuple(inner) if isinstance(inner, dict) else (), body


def _ran(parent: Step, child: Step) -> bool:
    """Whether parent ran child: its block id says so ("2.3" ran "2.3.3"). Runs before those ids
    (2026-12-09): the parent names the child, or its result carries child's result."""
    if parent.data.get("block") and child.data.get("block"):
        return str(child.data["block"]).startswith(f"{parent.data['block']}.")
    if child.variant in parent.inner:
        return True
    result = {k: v for k, v in child.data.items() if k != "platform_variant"}
    if len([k for k in result if k != "success"]) < 2:  # too little to tell
        return False

    def nested(value):
        if isinstance(value, dict):
            return value == result or any(nested(v) for v in value.values())
        if isinstance(value, list):
            return any(nested(v) for v in value)
        return False

    top = {k: v for k, v in parent.data.items() if k != "platform_variant"}
    return any(nested(v) for v in top.values()) or all(top.get(k) == v for k, v in result.items())


def _rows(row: Row) -> list[Step]:
    finished = row.ended is not None
    key = f"steps:{row.id}:{finished}"
    found = cache.get(key)
    if found is None:
        found = list(src.Step.objects.filter(result_id=row.id).order_by("step_idx").values(
            "step_idx", "step_time", "step_level", "step_type", "step_name", "step_status", "step_comment",
            "image_path", "thumb_path"))
        cache.set(key, found, STEPS_SECONDS[finished])
    start = row.video_start
    out = []
    for s in found:
        variant, inner, data = _variant(s["step_comment"])
        step = Step(
            idx=s["step_idx"], time=s["step_time"], level=s["step_level"] or "", type=s["step_type"] or "",
            name=s["step_name"] or "", status=s["step_status"] or "", comment=s["step_comment"] or "",
            image=files_url(s["image_path"] or ""), thumb=files_url(s["thumb_path"] or ""),
            variant=variant if s["step_type"] == "step" else "", inner=inner, data=data,
        )
        if start and row.video and step.time:
            when = timezone.make_naive(step.time) if timezone.is_aware(step.time) else step.time
            step.offset = max(0, int(when.timestamp() - start.timestamp()) - LEAD)
        out.append(step)
    return out


def phases(row: Row) -> list[Phase]:
    """Setup, Test, Cleanup and Outcome, each a list of steps with their lines."""
    rows = _rows(row)
    outcome = []
    while rows and rows[-1].name in OUTCOME:
        outcome.insert(0, rows.pop())
    ready = []
    while rows and rows[0].type == "init":
        ready.append(rows.pop(0))

    blocks, lines = [], []
    for r in rows:
        if not r.variant:
            lines.append(r)
            continue
        block = Block(step=r, lines=lines)
        lines = []
        # a step that ran other steps (cleanup, search with its A/V check) takes their blocks inside
        while blocks and blocks[-1].step and _ran(r, blocks[-1].step):
            block.children.insert(0, blocks.pop())
        blocks.append(block)
    if lines:
        blocks.append(Block(step=None, lines=lines))

    setup_end = next((i for i, b in enumerate(blocks) if b.step and b.step.variant in SETUP_STEPS), -1)
    cleanup_at = next((i for i in range(len(blocks) - 1, setup_end, -1)
                       if blocks[i].step and blocks[i].step.variant in CLEANUP_STEPS), len(blocks))
    setup = ([Block(step=None, lines=ready)] if ready else []) + blocks[:setup_end + 1]
    test = blocks[setup_end + 1:cleanup_at]
    if cleanup_at < len(blocks) and test:
        # the test's own checks, written right after its last step, are not cleanup
        first = blocks[cleanup_at]
        while first.children:
            first = first.children[0]
        last = test[-1].end
        moved = []
        while first.lines and not first.lines[0].variant and (
                first.lines[0].time == last or first.lines[0].name.startswith(BROKE)):
            moved.append(first.lines.pop(0))
        if moved:
            test = [*test, Block(step=None, lines=moved)]
    _time(setup + test + blocks[cleanup_at:])
    end = [Block(step=None, lines=outcome)] if outcome else []
    out = [Phase("Setup", setup), Phase("Test", test),
           Phase("Cleanup", blocks[cleanup_at:]), Phase("Outcome", end)]
    return [p for p in out if p.blocks]


def _time(blocks, previous=None):
    """Each step's time: from the end of the one before it, inner steps included."""
    for b in blocks:
        before = previous
        previous = _time(b.children, previous)
        if b.end:
            b.seconds = (b.end - (before or b.start)).total_seconds()
            previous = b.end
    return previous

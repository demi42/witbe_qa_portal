"""Turning raw source values into reportable dimensions.

Every resolver follows one rule: an unmapped value is never guessed. It
resolves to None / UNKNOWN, is recorded in UnmappedValue, and is excluded from
KPIs rather than silently folded into them.

Resolvers cache their mapping tables, so build one `Resolvers()` per request
and pass it down rather than calling the classes repeatedly.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from django.db.models import F

from catalog.models import (
    DeviceTypeMapping,
    MarketMapping,
    ScriptMapping,
    Status,
    StatusMapping,
    UnmappedValue,
    normalise_script_path,
)

# ---------------------------------------------------------------- unmapped


def record_unmapped(kind: str, raw_value, context: str = "", count: int = 1) -> None:
    """Count an unmapped value. Never raises -- recording a problem must not
    create a second one."""
    if raw_value is None or raw_value == "":
        return
    raw = str(raw_value)[:512]
    try:
        rows = UnmappedValue.objects.filter(kind=kind, context=context, raw_value=raw)
        if rows.update(occurrences=F("occurrences") + count) == 0:
            UnmappedValue.objects.create(
                kind=kind, context=context, raw_value=raw, occurrences=count
            )
    except Exception:  # pragma: no cover - diagnostics must not break a page
        pass


# ------------------------------------------------------------------ status


class StatusResolver:
    def __init__(self):
        self._map = {
            (m.source_table, m.source_column, m.raw_value.casefold()): m
            for m in StatusMapping.objects.all()
        }

    def resolve(self, table: str, column: str, raw: str | None) -> str:
        if raw is None or raw == "":
            return Status.UNKNOWN
        hit = self._map.get((table, column, str(raw).casefold()))
        if hit:
            return hit.canonical
        record_unmapped(UnmappedValue.Kind.STATUS, raw, context=f"{table}.{column}")
        return Status.UNKNOWN

    def is_terminal(self, table: str, column: str, raw: str | None) -> bool:
        hit = self._map.get((table, column, str(raw or "").casefold()))
        return hit.is_terminal if hit else False


# ------------------------------------------------------------------ market


class MarketResolver:
    def __init__(self):
        self._map = {
            (m.source_column, m.raw_value.casefold()): m.market
            for m in MarketMapping.objects.select_related("market")
        }

    def resolve(self, region_source: str | None, territory: str | None = None):
        """region_source wins; territory is the fallback. Returns (market, conflict)."""
        primary = self._lookup(MarketMapping.Source.REGION_SOURCE, region_source)
        secondary = self._lookup(MarketMapping.Source.TERRITORY, territory)

        conflict = bool(primary and secondary and primary.pk != secondary.pk)
        market = primary or secondary
        if market is None and region_source:
            record_unmapped(
                UnmappedValue.Kind.MARKET, region_source, context="region_source"
            )
        return market, conflict

    def _lookup(self, column, raw):
        if not raw:
            return None
        return self._map.get((column, str(raw).casefold()))


# ------------------------------------------------------------ device class


class DeviceClassResolver:
    def __init__(self):
        self._map = {
            m.raw_value.casefold(): m.device_class
            for m in DeviceTypeMapping.objects.select_related("device_class")
        }

    def resolve(self, device_type: str | None):
        if not device_type:
            return None
        hit = self._map.get(str(device_type).casefold())
        if hit is None:
            record_unmapped(
                UnmappedValue.Kind.DEVICE_TYPE, device_type, context="witbe_devices.device_type"
            )
        return hit


# ------------------------------------------------------------------ script


class ScriptResolver:
    """(script, dataset) -> TestCase.

    Resolution order, explicit so a pattern can never silently capture a script
    someone has deliberately mapped:
      1. exact (path, dataset)
      2. exact (path, any dataset)
      3. pattern rules by ascending priority
      4. unmapped
    """

    def __init__(self):
        rows = list(ScriptMapping.objects.select_related("test_case", "test_case__feature"))
        self._literal = {}
        self._patterns = []
        for row in rows:
            if row.is_pattern:
                try:
                    self._patterns.append((re.compile(row.script_path), row))
                except re.error:
                    continue
            else:
                self._literal[(row.script_path, row.dataset_name or "")] = row
        self._patterns.sort(key=lambda pair: pair[1].priority)

    def resolve(self, script_path: str | None, dataset_name: str | None = None):
        if not script_path:
            return None
        path = normalise_script_path(script_path)
        dataset = (dataset_name or "").strip()

        hit = self._literal.get((path, dataset)) or self._literal.get((path, ""))
        if hit:
            return hit.test_case

        for pattern, row in self._patterns:
            if pattern.search(path) and (not row.dataset_name or row.dataset_name == dataset):
                return row.test_case

        label = f"{path} [{dataset}]" if dataset else path
        record_unmapped(UnmappedValue.Kind.SCRIPT, label, context="script")
        return None


# ----------------------------------------------------------------- dataset


def resolve_dataset_name(cycle_detail, suite_pairs, dataset_params_index) -> str | None:
    """Recover which dataset a cycle row used.

    witbe_cycles_details carries the dataset VALUES but not its name, and the
    suite route is ambiguous whenever one suite runs the same script against
    two datasets -- exactly what the dataset mechanism is for. So:

      1. via the suite, if it yields exactly one candidate
      2. otherwise match the six-field parameter tuple, which was snapshotted
         from the dataset at run time and therefore identifies it exactly
      3. otherwise a stable synthetic name from the tuple, flagged

    `suite_pairs` maps script_name -> {dataset names} for the owning suite.
    `dataset_params_index` maps the params tuple -> dataset name.
    """
    candidates = suite_pairs.get(cycle_detail.script_name) or set()
    if len(candidates) == 1:
        return next(iter(candidates))

    params = cycle_detail.dataset_params
    if any(p is not None for p in params):
        exact = dataset_params_index.get(params)
        if exact:
            return exact
        if candidates:
            return f"~unknown-{abs(hash(params)) % 10_000:04d}"
    return None


# ----------------------------------------------------------------- version

VERSION_KEYS = (
    "app_version",
    "appversion",
    "software_version",
    "build_version",
    "version",
    "build",
)
_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?(?:[.\-+](\w+))?")


def parse_version(raw: str | None):
    """-> (version_string, (major, minor, patch, build)) or (None, None).

    The integer tuple exists because '5.10.0' sorts before '5.9.0' as text,
    which silently breaks "last 10 builds" and "compare to previous version".
    """
    if not raw:
        return None, None
    match = _VERSION_RE.search(str(raw))
    if not match:
        return None, None
    major, minor, patch, build = match.groups()
    build_num = int(build) if build and build.isdigit() else 0
    return match.group(0), (int(major), int(minor), int(patch or 0), build_num)


def _from_blob(blob: str | None):
    """Pull a version out of witbe_results.environment / device_info.

    Both are TEXT, not JSON columns, so the format is unvalidated. Tries JSON
    first, then key=value. SPECULATIVE until `witbe_discover` shows real
    samples -- check its output before trusting this.
    """
    if not blob:
        return None
    text = blob.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            lowered = {str(k).casefold(): v for k, v in data.items()}
            for key in VERSION_KEYS:
                if lowered.get(key):
                    return str(lowered[key])
    for key in VERSION_KEYS:
        match = re.search(rf"{key}\s*[=:]\s*[\"']?([\w.\-+]+)", text, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


@dataclass(frozen=True)
class ResolvedVersion:
    version: str | None
    sort_key: tuple | None
    strategy: str

    @property
    def known(self) -> bool:
        return self.version is not None


def resolve_version(result, cycle_version=None, device_type=None, device_firmware=None):
    """Ordered strategies, first hit wins; the winner is recorded.

    Strategy 4 (device firmware) applies to STB/TV only, where the firmware IS
    the thing under test. It must never apply to mobile -- a phone's OS version
    is not the app build, and conflating them produces confident, wrong
    release reporting.
    """
    for raw, strategy in (
        (cycle_version, "cycle"),
        (_from_blob(result.environment), "environment"),
        (_from_blob(result.device_info), "device_info"),
    ):
        version, key = parse_version(raw)
        if version:
            return ResolvedVersion(version, key, strategy)

    if device_type and str(device_type).casefold() in {"stb", "smarttv", "tv", "settopbox"}:
        version, key = parse_version(device_firmware)
        if version:
            return ResolvedVersion(version, key, "device_firmware")

    return ResolvedVersion(None, None, "unknown")


# ------------------------------------------------------------------ bundle


class Resolvers:
    """One bundle per request. Each resolver caches its mapping table, so
    building this once and passing it down avoids a query per row."""

    def __init__(self):
        self.status = StatusResolver()
        self.market = MarketResolver()
        self.device_class = DeviceClassResolver()
        self.script = ScriptResolver()

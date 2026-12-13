"""Why runs failed: the triage project's table witbe_triage.

Two places show it: the Verification column of Results (the group and the exact
cause), and the admins' page /triage/ with everything a row holds (user,
2026-12-13). One row per failure: a run has one row with an answer, further
failures of the same run are also_failed and have none. A person's check
(user_*) wins over the model's answer. Admins save that check from the run page
or from /triage/ (planner.store.check_triage); triage learns from it.
"""

from __future__ import annotations

import json
from datetime import timedelta

from django.db import DatabaseError
from django.utils import timezone

from reports.source import status_of
from witbesource import models as src

#: category -> the name shown; a Witbe platform problem is a group of its own
GROUPS = {"script": "Script", "app": "App", "witbe": "Witbe", "environment": "Env", "data": "Data"}
UNCLEAR = "To verify"
ALSO = "also_failed"
ACTIONS = {"inform": "Inform", "fix_then_rerun": "Fix, then rerun", "rerun": "Rerun", "verify": "Verify"}
PLATFORM = "witbe_platform"
#: What a person can answer: group -> (its name on the form, the exact causes triage knows). Triage takes a saved
#: check as it is, so nothing outside this list is ever saved. A Witbe problem is stored as environment/witbe_platform.
CHECKS = {
    "script": ("Script error", ("missing_step", "wrong_content", "search_coverage", "locator", "timing",
                                "detection_limit", "code_error")),
    "app": ("App bug", ("crash", "unexpected_screen", "slow")),
    "environment": ("Environment problem", ("device", "capture", "network")),
    "witbe": ("Witbe problem", ()),
    "data": ("Content not available", ("no_event", "download_limit", "no_asset")),
}


def group_key(category, subtype) -> str:
    """The key in CHECKS and GROUPS; empty when there is no answer."""
    return "witbe" if subtype == PLATFORM else category or ""


def seen(t) -> str:
    """The model's answer as the form showed it, so a check can't confirm one that changed meanwhile."""
    return f"{t.category or ''}/{t.subtype or ''}"


def _group(category, subtype):
    category = group_key(category, subtype)
    return GROUPS.get(category, category.title()) if category else UNCLEAR


def _reason(subtype):
    """wrong_content -> Wrong content. Witbe platform says no more than its group."""
    return subtype.replace("_", " ").capitalize() if subtype and subtype != PLATFORM else ""


def answer(t) -> dict:
    """What counts for a row: the person's check, or else the model's answer."""
    checked = bool(t.user_category)
    if checked:
        category, subtype = t.user_category, t.user_subtype
        # the model's text only beside the model's group: a person may have chosen another one
        note = t.user_comment or (t.cause if t.user_category == t.category else "")
    else:
        category, subtype = (None, None) if t.state == "not_proven" else (t.category, t.subtype)
        note = t.cause
    who = "Checked by a person" if checked else "AI answer, not checked"
    return {"group": _group(category, subtype), "reason": _reason(subtype), "checked": checked,
            "note": f"{who}: {note}" if note else who}


def answers(result_ids) -> dict:
    """{result id: answer} for the Results list."""
    try:
        return {t.result_id: answer(t) for t in
                src.Triage.objects.filter(result_id__in=result_ids).exclude(state=ALSO).order_by("id")}
    except DatabaseError:  # another project's table: the list works without it
        return {}


def _json(text, empty):
    try:
        value = json.loads(text or "")
    except ValueError:
        return empty
    return value if isinstance(value, type(empty)) else empty


def _label(text):
    """The model's "script/wrong_content" as Script · Wrong content."""
    category, _, subtype = text.partition("/")
    return " · ".join(x for x in (_group(category, subtype), _reason(subtype)) if x)


def _form(t) -> dict:
    """The check form of a row: the groups with their causes, and what is saved already."""
    group, cause = group_key(t.user_category, t.user_subtype), t.user_subtype or ""
    return {
        "seen": seen(t), "ai_group": "" if t.state == "not_proven" else group_key(t.category, t.subtype),
        "groups": [{"key": key, "name": name, "on": key == group,
                    "causes": [(c, _reason(c), key == group and c == cause) for c in causes],
                    "unknown": key != group or cause not in causes}
                   for key, (name, causes) in CHECKS.items()],
    }


def runs(days: int, result_id: int | None = None) -> list[dict]:
    """The triaged runs of the last days, newest first, or one run; each with all its rows' details."""
    from reports.results import files_url  # results imports this module

    wanted = src.Result.objects.filter(id=result_id) if result_id else src.Result.objects.filter(
        start_time__gte=timezone.now() - timedelta(days=days))
    results = {r["id"]: r for r in wanted.values("id", "script", "device_name", "model_name", "status", "start_time")}
    found = {}
    for t in src.Triage.objects.filter(result_id__in=list(results)).order_by("-result_id", "step_idx"):
        path = t.image_path or ""
        t.image = path if path.startswith(("http://", "https://")) else files_url(path)
        run = found.setdefault(t.result_id, {"main": None, "also": []})
        if t.state == ALSO:
            run["also"].append(t)
        else:
            run["main"] = t
    out = []
    for id_, run in found.items():
        r, t = results[id_], run["main"]
        if t is None:
            continue
        out.append({
            "id": id_, "anchor": str(id_), "name": (r["script"] or "").rsplit("/", 1)[-1], "script": r["script"],
            "status": r["status"], "mark": status_of(r["status"]), "device": r["device_name"], "model": r["model_name"],
            "started": r["start_time"], "t": t, "also": run["also"], **answer(t),
            "ai": "" if t.state == "not_proven" else _label(f"{t.category}/{t.subtype or ''}"),
            "action": ACTIONS.get(t.next_action, t.next_action),
            "votes": [(_label(k), n) for k, n in _json(t.votes, {}).items()],
            "candidates": [{"label": _label(c.get("label", "")), "pro": c.get("for", ""), "con": c.get("against", "")}
                           for c in _json(t.candidates, []) if isinstance(c, dict)],
            "form": _form(t),
            "engine": (t.version or "").rsplit("/", 1)[-1],
        })
    return out

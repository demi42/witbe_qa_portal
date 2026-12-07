"""What the charts draw, as plain data. How they look is in the templates
(_trend, _mini, _matrix, _series, _grid) and style.css, and only there.
"""

from reports import source
from reports.report import tally, tone


def mini(report, group, type_="", feature=""):
    """One bar per batch. Height starts at 50%, so a drop is visible."""
    bars = []
    for batch in report.batches(group):
        rate = report.summary(group, batch, type_, feature).rate
        bars.append({
            "tone": tone(rate),
            "height": 5 if rate is None else max(10, (rate - 50) * 2),
            "title": f"{batch.label}: " + ("no result" if rate is None else f"{rate:.0f}%")
            + (f", build {' and '.join(batch.builds)}" if batch.builds else ""),
        })
    return bars


def trend(report, group, type_="", feature="", selected=""):
    """Stacked bars, and which build each batch ran on."""
    columns, strip = [], []
    batches = report.batches(group)
    tallies = [tally(report.select(group, b, type_, feature)) for b in batches]
    top = max((t.total for t in tallies), default=0) or 1
    for batch, t in zip(batches, tallies, strict=True):
        columns.append({
            "batch": batch, "tally": t, "selected": batch.key == selected,
            "parts": [(k, name, n, n / top * 100) for k, name, n in t.parts],
        })
        for build in batch.builds or [""]:
            weight = 1 / (len(batch.builds) or 1)
            if strip and strip[-1]["build"] == build:
                strip[-1]["weight"] += weight
            else:
                strip.append({"build": build, "weight": weight})
    return {"columns": columns, "strip": strip if any(s["build"] for s in strip) else []}


def grid(report, group, type_, feature):
    """Test by batch."""
    batches = report.batches(group)
    outcomes = {b.key: {o.case: o for o in report.select(group, b, type_, feature)} for b in batches}
    cases = sorted({c for cs in outcomes.values() for c in cs}, key=lambda c: (c.name, c.model))
    return {"batches": batches, "rows": [(c, [outcomes[b.key].get(c) for b in batches]) for c in cases]}


def matrices(report, group, batch, other, feature=""):
    """Watershed: PIN setting x content age x time window, one per script."""
    before = report.outcomes(group, other) if other else {}
    scripts = {}
    for o in report.select(group, batch, "Watershed", feature):
        if o.case.watershed:
            scripts.setdefault((o.case.feature, o.case.model), []).append(o)
    out = []
    for (name, model), outcomes in sorted(scripts.items()):
        blocks = []
        for block in sorted({o.case.watershed.block for o in outcomes}, key=lambda b: (b.startswith("Ind"), b)):
            cells = {}
            for o in outcomes:
                w = o.case.watershed
                if w.block == block:
                    old = before.get(o.case)
                    changed = old is not None and old.status in "PF" and o.status in "PF" and old.status != o.status
                    cells[(w.pin_age, w.window, w.content_age)] = {"o": o, "changed": changed, "old": old,
                                                                  "pin": _pin(o)}
            ages = sorted({k[2] for k in cells}, key=lambda a: -1 if a is None else a)
            windows = sorted({k[1] for k in cells}, key=_window)
            pins = sorted({k[0] for k in cells}, key=lambda a: -1 if a is None else a)
            if len(pins) > 1 or pins[0] is not None:
                head = [(w, ages) for w in windows]
                rows = [(p, [cells.get((p, w, a)) for w in windows for a in ages]) for p in pins]
            else:
                head = [("", ages)]
                rows = [(w, [cells.get((None, w, a)) for a in ages]) for w in windows]
            blocks.append({"name": block, "head": head, "rows": rows, "span": len(ages), "wide": len(head) > 1,
                           "by_pin": pins[0] is not None or len(pins) > 1})
        out.append({"name": name, "model": model, "blocks": blocks})
    return out


def _pin(outcome):
    runs = [outcome.run] if outcome.run else []
    return next((r.pin_expected for r in runs if r.pin_expected is not None), None)


def _window(text):
    """06-20 before 20-22 before 23-06: by the first number."""
    digits = "".join(c if c.isdigit() else " " for c in text).split()
    return (int(digits[0]) if digits else 99, text)


def series(report, group, type_, feature=""):
    """Performance and stress: the measured value per batch, with gaps."""
    batches = report.batches(group)
    rows = {}
    for i, batch in enumerate(batches):
        for o in report.select(group, batch, type_, feature):
            rows.setdefault(o.case, [None] * len(batches))[i] = o
    values = source.measurements({o.run.result_id for r in rows.values() for o in r if o and o.run})
    out = []
    for case, outcomes in sorted(rows.items(), key=lambda kv: (kv[0].name, kv[0].model)):
        points = [values.get(o.run.result_id) if o and o.run else None for o in outcomes]
        item = {"case": case, "points": []}
        times = [p for p in points if p and "avg" in p]
        item["limit"] = next((p["limit"] for p in reversed(times) if p.get("limit")), None)
        top = max([p["max"] for p in times] + [item["limit"] or 0], default=0) * 1.08 or 1
        item["limit_at"] = item["limit"] / top * 100 if item["limit"] else None
        for batch, o, p in zip(batches, outcomes, points, strict=True):
            point = {"batch": batch, "o": o, "v": p}
            if p and "avg" in p:
                point |= {"bottom": p["min"] / top * 100, "size": max(1, (p["max"] - p["min"]) / top * 100),
                          "dot": p["avg"] / top * 100}
            elif p:
                point["width"] = min(100, p["done"] / p["target"] * 100) if p["target"] else 0
            item["points"].append(point)
        item["kind"] = "time" if times else "loops" if any(points) else ""
        if len(times) > 1 and times[-2]["avg"]:
            item["change"] = (times[-1]["avg"] / times[-2]["avg"] - 1) * 100
        item["last"] = times[-1]["avg"] if times else None
        out.append(item)
    return out

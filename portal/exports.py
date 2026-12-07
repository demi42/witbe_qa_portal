"""Downloads of one day, week or build: CSV, Excel, PDF and Word.

Excel and CSV carry one row per test, made to be filtered. PDF and Word carry
the summary. All four use the numbers of the page (reports.report).
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import datetime

from django.utils import timezone

from reports import source
from reports.report import Outcome, Report, Summary

ROW_HEADERS = ["Test", "Test type", "Feature", "P1", "Status", "Flaky", "Attempts", "Failed step", "Build", "Device",
               "Model", "Platform", "Started", "Seconds", "Script", "Jenkins"]
SUMMARY_HEADERS = ["Pass rate", "Change", "Passed", "Failed", "Incomplete", "Not run"]


@dataclass
class ReportData:
    group: str
    batch: str
    key: str
    other: str
    builds: str
    summary: Summary
    delta: float | None
    broken: int
    fixed: int
    types: list = field(default_factory=list)  # (name, Summary, delta)
    features: list = field(default_factory=list)
    outcomes: list[Outcome] = field(default_factory=list)
    generated_at: datetime | None = None

    @property
    def title(self):
        return f"{self.group} report, {self.batch}"

    @property
    def meta(self):
        parts = [f"build {self.builds}"] if self.builds and self.builds != self.batch else []
        parts += [f"compared with {self.other}"] if self.other else []
        parts.append(f"{self.summary.tally.done:.0f}% finished")
        return ", ".join(parts)

    @property
    def failing(self):
        return [o for o in self.outcomes if o.status == "F"]


def build(report: Report, group, batch, other) -> ReportData:
    outcomes = sorted(report.select(group, batch), key=lambda o: ("FIWP".index(o.status), o.case.name))
    notes = source.last_failed_step({o.run.result_id for o in outcomes if o.status in "FI" and o.run})
    for o in outcomes:
        o.note = notes.get(o.run.result_id) or o.run.raw_status if o.status in "FI" and o.run else ""
    pairs = sorted({(o.case.type, o.case.feature) for o in outcomes})
    compared = report.compare(group, batch, other)

    def line(type_, feature=""):
        return (f"{type_} / {feature}" if feature else type_, report.summary(group, batch, type_, feature),
                report.compare(group, batch, other, type_, feature)["delta"])

    return ReportData(
        group=group.label, batch=batch.label, key=batch.key, other=other.label if other else "",
        builds=" and ".join(batch.builds), summary=report.summary(group, batch),
        delta=report.health_change(group, batch, other) if other else None,
        broken=len(compared["broken"]), fixed=len(compared["fixed"]),
        types=[line(t) for t in dict.fromkeys(t for t, _f in pairs)], features=[line(*p) for p in pairs],
        outcomes=outcomes, generated_at=timezone.now(),
    )


def pct(value) -> str:
    """No data is a dash in every format, never 0%."""
    if value is None:
        return "—"
    return f"{value:.1f}%" if 99 <= value < 100 else f"{value:.0f}%"


def change(value) -> str:
    return "—" if value is None else f"{value:+.0f}"


def filename(data: ReportData, extension: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in f"{data.group}-{data.key}".lower()).strip("-")
    return f"qa-{slug}.{extension}"


def _safe(value):
    """A cell starting with = + - @ would run as a formula in a spreadsheet."""
    return f"'{value}" if isinstance(value, str) and value[:1] in "=+-@\t\r" and value != "" else value


def _rows(data: ReportData) -> list[list]:
    out = []
    for o in data.outcomes:
        run = o.run
        out.append([_safe(v) for v in [
            o.case.name, o.case.type, o.case.feature, "P1" if o.case.p1 else "", o.status_name,
            "yes" if o.flaky else "", len(o.attempts), o.note, run.build if run else "",
            run.device if run else "", o.case.model, o.case.family,
            timezone.localtime(run.started).strftime("%Y-%m-%d %H:%M") if run and run.started else "",
            round(run.seconds) if run and run.seconds is not None else "", o.case.script, run.link if run else "",
        ]])
    return out


def _line(name, summary: Summary, delta):
    t = summary.tally
    return [name, pct(summary.rate), change(delta), str(t.P), str(t.F), str(t.I), str(t.W)]


def to_csv(data: ReportData) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(ROW_HEADERS)
    writer.writerows(_rows(data))
    return buffer.getvalue().encode("utf-8-sig")  # the BOM keeps Excel from mangling umlauts


def to_xlsx(data: ReportData) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    book = Workbook()
    sheet = book.active
    sheet.title = "Summary"
    sheet.append([data.title])
    sheet["A1"].font = Font(size=14, bold=True)
    sheet.append([data.meta])
    sheet.append([])
    sheet.append(["", *SUMMARY_HEADERS])
    sheet.append(_line("Health", data.summary, data.delta))
    for row in data.features:
        sheet.append([_safe(v) for v in _line(*row)])
    for cell in (*sheet[4], *sheet[5]):
        cell.font = Font(bold=True)
    sheet.column_dimensions["A"].width = 34

    tests = book.create_sheet("Tests")
    tests.append(ROW_HEADERS)
    for row in _rows(data):
        tests.append(row)
    for cell in tests[1]:
        cell.font = Font(bold=True)
    tests.freeze_panes = "A2"
    tests.auto_filter.ref = f"A1:{get_column_letter(len(ROW_HEADERS))}{tests.max_row}"
    for index, width in enumerate([44, 13, 16, 6, 12, 8, 9, 30, 14, 18, 16, 12, 17, 9, 50, 50], start=1):
        tests.column_dimensions[get_column_letter(index)].width = width
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def to_pdf(data: ReportData) -> bytes:
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    base = getSampleStyleSheet()
    cell = ParagraphStyle("cell", parent=base["Normal"], fontSize=8.5, leading=11)
    tone = {"P": "#1f8f5f", "I": "#9a6400", "F": "#cf2e27", "W": "#56626e"}

    def table(rows, widths):
        body = [rows[0]] + [[Paragraph(escape(r[0]), cell), *r[1:]] for r in rows[1:]]
        t = Table(body, colWidths=[w * mm for w in widths], hAlign="LEFT", repeatRows=1)
        t.setStyle(TableStyle([
            ("FONTSIZE", (0, 0), (-1, -1), 8.5), ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#56626e")),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#e1e5ea")), ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
        return t

    big = ParagraphStyle("big", parent=base["Title"], alignment=0, fontSize=30, leading=36, spaceAfter=2,
                         textColor=colors.HexColor(tone[data.summary.tone]))
    story = [
        Paragraph(escape(data.title), base["Heading1"]),
        Paragraph(escape(data.meta), base["Normal"]),
        Paragraph(pct(data.summary.rate), big),
        Paragraph(escape(_headline(data)), base["Normal"]),
        Paragraph("By test type", base["Heading3"]),
        table([["", *SUMMARY_HEADERS]] + [_line(*r) for r in data.types], [52, 20, 18, 20, 18, 24, 20]),
        Paragraph("By feature", base["Heading3"]),
        table([["", *SUMMARY_HEADERS]] + [_line(*r) for r in data.features], [52, 20, 18, 20, 18, 24, 20]),
    ]
    if data.failing:
        story.append(Paragraph("Failed", base["Heading3"]))
        story.append(table([["Test", "Failed step"]] + [
            [o.case.name, Paragraph(escape(o.note or ""), cell)] for o in data.failing[:40]], [100, 72]))
        if len(data.failing) > 40:
            story.append(Paragraph(f"and {len(data.failing) - 40} more", cell))
    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4, title=data.title, leftMargin=18 * mm, rightMargin=18 * mm,
                      topMargin=16 * mm, bottomMargin=16 * mm).build(story)
    return buffer.getvalue()


def _headline(data: ReportData) -> str:
    parts = [data.summary.verdict]
    if data.summary.p1_failed:
        parts.append("P1 failed: " + ", ".join(data.summary.p1_failed))
    if data.other:
        parts.append(f"{data.broken} newly broken, {data.fixed} fixed")
    return ". ".join(parts)


def to_docx(data: ReportData) -> bytes:
    from docx import Document

    document = Document()
    document.core_properties.title = data.title
    document.add_heading(data.title, level=1)
    document.add_paragraph(data.meta)
    document.add_paragraph(f"Health {pct(data.summary.rate)}. {_headline(data)}")

    def table(heading, headers, rows):
        document.add_heading(heading, level=2)
        t = document.add_table(rows=1, cols=len(headers))
        t.style = "Light Grid Accent 1"
        for i, header in enumerate(headers):
            t.cell(0, i).text = header
        for values in rows:
            for cell, value in zip(t.add_row().cells, values, strict=True):
                cell.text = value

    table("By test type", ["", *SUMMARY_HEADERS], [_line(*r) for r in data.types])
    table("By feature", ["", *SUMMARY_HEADERS], [_line(*r) for r in data.features])
    if data.failing:
        table("Failed", ["Test", "Failed step"], [[o.case.name, o.note or ""] for o in data.failing])
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


FORMATS = {
    "csv": ("text/csv", "csv", to_csv),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx", to_xlsx),
    "pdf": ("application/pdf", "pdf", to_pdf),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", to_docx),
}
EXPORT_MENU = [("xlsx", "Excel"), ("csv", "CSV"), ("pdf", "PDF"), ("docx", "Word")]

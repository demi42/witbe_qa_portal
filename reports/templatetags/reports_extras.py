from django import template
from django.urls import reverse
from django.utils.html import format_html
from django.utils.http import urlencode

from reports.report import STATUS_NAMES, tone

register = template.Library()
KEEP = ("family", "app", "model")
MARKS = {"P": "✓", "F": "✕", "I": "!", "W": "·"}

#: a log line's type -> its icon and its name
LINES = {"screenshot": ("camera", "screenshot"), "image": ("scan", "picture check"), "keypress": ("key", "key press"),
         "ocr": ("text", "text check"), "as_api": ("api", "box API call"), "init": ("setup", "start"),
         "setup": ("setup", "setup"), "navigation": ("compass", "navigation"), "summary": ("chart", "summary"),
         "exception": ("alert", "exception"), "sub_step": ("step", "step")}


@register.simple_tag
def icon(name, title=""):
    """An icon of _icons.html; say in `title` what it means unless text beside it does."""
    if title:
        return format_html('<svg class="ic" role="img" aria-label="{0}"><title>{0}</title><use href="#i-{1}"/></svg>',
                           title, name)
    return format_html('<svg class="ic" aria-hidden="true"><use href="#i-{}"/></svg>', name)


@register.filter
def line_icon(type_):
    return LINES.get(type_, ("step", ""))[0]


@register.filter
def line_name(type_):
    return LINES.get(type_, ("", type_))[1]


@register.simple_tag(takes_context=True)
def here(context, **changes):
    """This page with some parameters changed; an empty value removes one."""
    request = context["request"]
    query = request.GET.dict() | {k: v for k, v in changes.items()}
    query = {k: v for k, v in query.items() if v not in ("", None)}
    return request.path + (f"?{urlencode(query)}" if query else "")


@register.simple_tag(takes_context=True)
def go(context, name, *args, **query):
    """Another page, keeping the filters."""
    kept = {k: v for k, v in (context.get("filters") or {}).items() if k in KEEP and v}
    query = kept | {k: v for k, v in query.items() if v not in ("", None)}
    return reverse(f"reports:{name}", args=args) + (f"?{urlencode(query)}" if query else "")


@register.simple_tag(takes_context=True)
def toggle(context, type_):
    """Open or close one test type."""
    opened = list(context["opened"])
    opened.remove(type_) if type_ in opened else opened.append(type_)
    return here(context, x=",".join(opened))


@register.filter
def pct(value):
    """No data is a dash, never 0%. 100% only if nothing failed."""
    if value is None:
        return "—"
    return f"{value:.1f}%" if 99 <= value < 100 else f"{value:.0f}%"


@register.filter
def mark(status):
    return MARKS[status]


@register.filter
def delta(value):
    if value is None:
        return "—"
    return f"▲ +{value:.0f}" if value >= 0.5 else f"▼ {value:.0f}" if value <= -0.5 else "0"


@register.filter
def delta_tone(value):
    return "eq" if value is None or abs(value) < 0.5 else "up" if value > 0 else "dn"


@register.filter
def share(value, top):
    return value / top * 100 if top else 0


@register.filter
def arc(rate):
    """Length of the ring for a radius of 42."""
    return f"{263.9 * (rate or 0) / 100:.1f}"


@register.filter
def duration(seconds):
    if seconds is None or seconds < 0:
        return ""
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}:{rest:02d}"


@register.filter
def status_name(status):
    return STATUS_NAMES[status]


@register.filter
def tone_of(rate):
    """The colour of a pass rate: P, I, F, or W when there is none."""
    return tone(rate)

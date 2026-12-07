"""Emailing a report.

The HTML body is built with inline styles and tables, not the portal's CSS:
mail clients strip stylesheets, and Outlook ignores most of modern CSS. A
plain-text alternative always goes with it, because some recipients read mail
as text and an HTML-only mail arrives blank for them.

Nothing here sends on its own. `manage.py send_report` is the entry point, and
with no EMAIL_HOST configured Django's console backend prints the message
instead of delivering it -- so this can be exercised before any SMTP server
exists.
"""

from __future__ import annotations

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse

from portal import exports


def _portal_link(path: str) -> str:
    base = getattr(settings, "PORTAL_BASE_URL", "")
    return f"{base}{path}" if base else ""


def compose(data: exports.ReportData, recipient: str) -> EmailMultiAlternatives:
    """Build the message. Does not send it."""
    health = exports.pct(data.summary.rate)
    context = {"data": data, "health": health, "change": exports.change(data.delta),
               "link": _portal_link(reverse("reports:group", args=[data.group.lower()]) + f"?b={data.key}"),
               "types": [(n, exports.pct(v.rate), exports.change(d), v) for n, v, d in data.types],
               "failing": data.failing[:10], "more": max(0, len(data.failing) - 10)}
    message = EmailMultiAlternatives(
        subject=f"[QA] {data.title}: {health}",
        body=render_to_string("portal/email/report.txt", context),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[recipient],
    )
    message.attach_alternative(render_to_string("portal/email/report.html", context), "text/html")
    return message


def attach(message: EmailMultiAlternatives, data: exports.ReportData, *, pdf=False, excel=False):
    if pdf:
        content_type, extension, renderer = exports.FORMATS["pdf"]
        message.attach(exports.filename(data, extension), renderer(data), content_type)
    if excel:
        content_type, extension, renderer = exports.FORMATS["xlsx"]
        message.attach(exports.filename(data, extension), renderer(data), content_type)
    return message

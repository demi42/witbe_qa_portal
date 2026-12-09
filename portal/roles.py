"""The three roles, defined in one place.

Reading and downloading need no account (user, 2026-12-09): every change in
the portal (planner, labels, emailing a report) needs a signed-in admin, see
admin_required. The viewer and qa roles below still exist, but in the portal
they give nothing more than being signed out; qa keeps the Django admin for
email subscriptions.

    viewer   browse and download. Management.
    qa       the above, plus editing the labels (run groups and features) and
             emailing reports.
    admin    the above, plus Django admin over everything, including accounts.

Rights are real Django permissions, so templates can ask `perms.portal.…` and
a view can require one. `manage.py portal_roles` creates the groups.
"""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

VIEWER = "viewer"
QA = "qa"
ADMIN = "admin"

#: role -> (permission codenames, is_staff)
#:
#: is_staff is what grants the Django admin, where email subscriptions
#: are edited. Viewers do not get it: they have nothing to edit there.
ROLES = {
    VIEWER: {
        "permissions": ["portal.export_report"],
        "is_staff": False,
        "description": "Browse the portal and download reports.",
    },
    QA: {
        "permissions": [
            "portal.export_report",
            "portal.send_report",
            "reports.edit_labels",
            "planner.edit_plans",
            "portal.view_reportsubscription",
            "portal.add_reportsubscription",
            "portal.change_reportsubscription",
            "portal.delete_reportsubscription",
        ],
        "is_staff": True,
        "description": "The above, plus editing labels and emailing reports.",
    },
    ADMIN: {
        # Superuser: every permission, including user accounts. Listing them
        # would only go stale.
        "permissions": [],
        "is_staff": True,
        "description": "Everything, including accounts.",
    },
}


def admin_required(view):
    """Reading and downloading are open to everyone; changing anything is for admins.

    Signed out: to the login page. Signed in without admin: 403 (a redirect to
    the login page would loop, since it sends signed-in people on).
    """
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not request.user.is_superuser:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return inner

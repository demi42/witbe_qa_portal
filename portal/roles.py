"""The three roles, defined in one place.

Deliberately coarse. The requirement is "different people get different
rights", so there are three roles and not a permission matrix nobody will
maintain:

    viewer   browse and download. Management.
    qa       the above, plus editing the labels (run groups and features) and
             emailing reports.
    admin    the above, plus Django admin over everything, including accounts.

Rights are real Django permissions, so templates can ask `perms.portal.…` and
a view can require one. `manage.py portal_roles` creates the groups.
"""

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

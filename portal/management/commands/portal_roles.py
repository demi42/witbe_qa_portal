"""Create the viewer / qa / admin groups and attach their permissions.

Idempotent: safe to re-run after a permission is added to roles.py.
"""

from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

from portal.roles import ADMIN, ROLES


class Command(BaseCommand):
    help = "Create or update the portal's permission groups."

    def handle(self, *args, **options):
        for role, spec in ROLES.items():
            group, created = Group.objects.get_or_create(name=role)
            wanted = []
            missing = []
            for label in spec["permissions"]:
                app_label, codename = label.split(".", 1)
                perm = Permission.objects.filter(
                    content_type__app_label=app_label, codename=codename
                ).first()
                if perm:
                    wanted.append(perm)
                else:
                    missing.append(label)

            group.permissions.set(wanted)
            self.stdout.write(
                f"{role:8s} {'created' if created else 'updated'}: {len(wanted)} permission(s)"
            )
            for label in missing:
                # Loud, not silent: a typo in roles.py would otherwise quietly
                # produce a role that cannot do its job.
                self.stderr.write(self.style.WARNING(f"  unknown permission: {label}"))

        self.stdout.write(
            self.style.SUCCESS(
                f"\nDone. {ADMIN} users get everything via is_superuser, "
                "so that group holds no permissions by design."
            )
        )
        self.stdout.write("Create users with: manage.py portal_user <email> --role qa")

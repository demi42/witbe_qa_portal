"""Create or update a portal login.

    manage.py portal_user alice@example.com --role qa
    manage.py portal_user alice@example.com --role viewer --password SOMETHING

With no --password a random one is generated and printed once. There is no
self-service reset and no user-management UI: admins manage accounts in the
Django admin, which is what it is for.
"""

import secrets

from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand, CommandError

from portal.roles import ADMIN, ROLES


class Command(BaseCommand):
    help = "Create or update a portal user and set their role."

    def add_arguments(self, parser):
        parser.add_argument("email", help="Used as both the username and the email address.")
        parser.add_argument("--role", choices=sorted(ROLES), required=True)
        parser.add_argument("--password", help="Omit to generate one.")
        parser.add_argument("--name", default="", help="Display name.")
        parser.add_argument("--deactivate", action="store_true", help="Disable this login.")

    def handle(self, *args, **options):
        email = options["email"].strip().lower()
        role = options["role"]

        if not Group.objects.filter(name=role).exists():
            raise CommandError(f"Group {role} does not exist. Run: manage.py portal_roles")

        # Username, not email, is Django's unique key. Using the email as the
        # username keeps one identifier instead of two that can disagree.
        user, created = User.objects.get_or_create(
            username=email[:150], defaults={"email": email}
        )
        user.email = email
        if options["name"]:
            user.first_name = options["name"][:150]

        if options["deactivate"]:
            user.is_active = False
            user.save()
            self.stdout.write(self.style.WARNING(f"{email} deactivated."))
            return

        user.is_active = True
        user.is_staff = ROLES[role]["is_staff"]
        user.is_superuser = role == ADMIN

        password = options["password"]
        if created or password:
            password = password or secrets.token_urlsafe(12)
            user.set_password(password)
        else:
            password = None  # existing user, password left alone

        user.save()
        user.groups.set(Group.objects.filter(name=role))

        self.stdout.write(
            self.style.SUCCESS(f"{'Created' if created else 'Updated'} {email} as {role}.")
        )
        if password:
            self.stdout.write(f"  password: {password}")
            self.stdout.write("  Shown once. Re-run with --password to change it.")
        if ROLES[role]["is_staff"]:
            self.stdout.write("  Can edit the labels and reach /admin/.")

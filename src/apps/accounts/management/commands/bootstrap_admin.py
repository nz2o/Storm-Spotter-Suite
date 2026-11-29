"""One-time creation of the first administrator from environment variables.

Runs as part of the `migrate` service on every deploy, but only acts while the database
has NO superuser at all. Once any superuser exists, it does nothing: it never creates a
second account and never changes an existing password, even if the variables are left set.

    DJANGO_SUPERUSER_USERNAME  required to bootstrap
    DJANGO_SUPERUSER_PASSWORD  required to bootstrap (checked against password validators)
    DJANGO_SUPERUSER_EMAIL     optional

Remove DJANGO_SUPERUSER_PASSWORD from the env file after the first login, and change the
password in the admin panel.
"""

import os

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


class Command(BaseCommand):
    help = "Create the first superuser from DJANGO_SUPERUSER_* env vars, if none exists yet."

    def handle(self, *args, **options):
        User = get_user_model()
        if User.objects.filter(is_superuser=True).exists():
            self.stdout.write("bootstrap_admin: a superuser already exists; nothing to do.")
            return

        username = os.environ.get("DJANGO_SUPERUSER_USERNAME", "").strip()
        password = os.environ.get("DJANGO_SUPERUSER_PASSWORD", "")
        email = os.environ.get("DJANGO_SUPERUSER_EMAIL", "").strip()

        if not username and not password:
            self.stdout.write(
                "bootstrap_admin: no superuser exists and DJANGO_SUPERUSER_* is not set; skipping."
            )
            return
        if not username or not password:
            raise CommandError(
                "bootstrap_admin: set both DJANGO_SUPERUSER_USERNAME and "
                "DJANGO_SUPERUSER_PASSWORD (or neither)."
            )
        if User.objects.filter(**{User.USERNAME_FIELD: username}).exists():
            raise CommandError(
                f"bootstrap_admin: user {username!r} already exists but is not a superuser; "
                "refusing to change it. Pick another DJANGO_SUPERUSER_USERNAME."
            )

        candidate = User(**{User.USERNAME_FIELD: username}, email=email)
        try:
            validate_password(password, user=candidate)
        except ValidationError as exc:
            raise CommandError(
                "bootstrap_admin: DJANGO_SUPERUSER_PASSWORD rejected: " + " ".join(exc.messages)
            ) from exc

        with transaction.atomic():
            User.objects.create_superuser(username=username, email=email, password=password)
        self.stdout.write(
            self.style.SUCCESS(
                f"bootstrap_admin: created superuser {username!r}. Remove "
                "DJANGO_SUPERUSER_PASSWORD from the env file and change the password after "
                "first login."
            )
        )

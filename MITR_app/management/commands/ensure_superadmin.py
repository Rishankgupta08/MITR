from decouple import config
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = (
        "Promote an existing user or create a new user as the Platform SuperAdmin "
        "with NO company affiliation (via CLI flags or SUPERADMIN_EMAIL / SUPERADMIN_PASSWORD)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--email", type=str, default="", help="SuperAdmin email")
        parser.add_argument("--password", type=str, default="", help="Password (required only when creating a new user)")
        parser.add_argument("--name", type=str, default="SuperAdmin", help="Display username")

    def handle(self, *args, **options):
        User = get_user_model()
        email = (options["email"] or config("SUPERADMIN_EMAIL", default="")).strip()
        password = (options["password"] or config("SUPERADMIN_PASSWORD", default="")).strip()
        name = (options["name"] or "SuperAdmin").strip()

        if not email:
            self.stdout.write("SUPERADMIN_EMAIL not set; skipping ensure_superadmin.")
            return

        user = User.objects.filter(email__iexact=email).first()
        if user:
            changed = False
            if (
                not user.is_superadmin
                or not user.is_superuser
                or not user.is_staff
                or user.company != ""
            ):
                user.is_superadmin = True
                user.is_superuser = True
                user.is_staff = True
                user.company = ""
                changed = True
            if password:
                user.set_password(password)
                user.must_change_password = False
                changed = True
            if changed:
                user.save()
                self.stdout.write(self.style.SUCCESS(f"Promoted/updated company-less SuperAdmin: {user.email}"))
            else:
                self.stdout.write(f"SuperAdmin already active: {user.email}")
            return

        if not password:
            self.stderr.write(
                self.style.WARNING(
                    f"User {email} not found and no SUPERADMIN_PASSWORD provided; cannot create new SuperAdmin."
                )
            )
            return

        base_username = name or email.split("@")[0]
        username = base_username
        idx = 1
        while User.objects.filter(username=username).exists():
            idx += 1
            username = f"{base_username}_{idx}"

        user = User(
            username=username,
            email=email,
            company="",
            is_superadmin=True,
            is_superuser=True,
            is_staff=True,
            must_change_password=False,
        )
        user.set_password(password)
        user.save()
        self.stdout.write(self.style.SUCCESS(f"Created company-less SuperAdmin: {user.email}"))

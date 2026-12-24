"""
Seed a complete demo: every portal, every role, every lifecycle state.

    python manage.py seed_demo                      # random password, printed once
    python manage.py seed_demo --password '...'     # or set DEMO_SEED_PASSWORD
    python manage.py seed_demo --only publishing,internships

Runs the existing reference seeds first (roles, departments, CMS, journals, programmes, research
institute, deployments), then drives each scenario through the application itself. Safe to run
again: finished scenarios are detected and skipped, and existing accounts keep their passwords
unless --reset-passwords is given. Refuses to run unless DEBUG is on.
"""

from __future__ import annotations

import os
import secrets
import time
import traceback

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from demo_data.accounts import (
    LEGACY_SEED_EMAILS,
    align_legacy_seed_passwords,
    all_accounts,
    ensure_accounts,
)
from demo_data.runner import DEMO_DOMAIN, DemoContext, StepFailed, demo_settings

SCENARIOS = ["staff", "publishing", "internships", "research", "security", "services", "annotation"]


def _already_seeded(name: str) -> bool:
    if name == "publishing":
        from publishing.models import Manuscript

        return Manuscript.objects.filter(
            submitting_author__email__endswith=DEMO_DOMAIN
        ).exists()
    if name == "internships":
        from internships.models import InternshipEnrollment

        return InternshipEnrollment.objects.filter(
            intern__email__endswith=DEMO_DOMAIN
        ).exists()
    if name == "services":
        from services.models import ServiceOffering

        return ServiceOffering.objects.filter(
            division__slug="health", slug__startswith="sample-"
        ).exists()
    if name == "annotation":
        from annotation.models import AnnotationProject

        return AnnotationProject.objects.filter(
            created_by__email__endswith=DEMO_DOMAIN
        ).exists()
    return False  # the other scenarios are idempotent and simply top up what is missing


class Command(BaseCommand):
    help = (
        "Seed demo data for every portal, role and lifecycle state (development only)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--password",
            help="Password for new demo accounts (default: DEMO_SEED_PASSWORD or a random one).",
        )
        parser.add_argument(
            "--reset-passwords",
            action="store_true",
            help="Also set the password on demo accounts that already exist.",
        )
        parser.add_argument(
            "--only",
            help=f"Comma-separated subset of scenarios: {', '.join(SCENARIOS)}.",
        )
        parser.add_argument(
            "--skip-base",
            action="store_true",
            help="Skip the reference seeds (seed_multition, seed_publishing, seed_internships).",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "seed_demo creates demo accounts and sandbox payments; it only runs with DEBUG on."
            )

        chosen = SCENARIOS
        if options["only"]:
            chosen = [s.strip() for s in options["only"].split(",") if s.strip()]
            unknown = set(chosen) - set(SCENARIOS)
            if unknown:
                raise CommandError(
                    f"Unknown scenario(s): {', '.join(sorted(unknown))}. Choose from {', '.join(SCENARIOS)}."
                )

        generated = not (options["password"] or os.environ.get("DEMO_SEED_PASSWORD"))
        password = (
            options["password"]
            or os.environ.get("DEMO_SEED_PASSWORD")
            or f"Demo-{secrets.token_urlsafe(9)}"
        )
        ctx = DemoContext(password=password, stdout=self.stdout, style=self.style)
        ctx.reset_passwords = options["reset_passwords"]
        failures = []
        started = time.monotonic()

        with demo_settings():
            if not options["skip_base"]:
                self.stdout.write(self.style.MIGRATE_HEADING("Reference data"))
                call_command("seed_multition", demo=True, password=ctx.password, stdout=self.stdout)
                call_command("seed_publishing", sample_article=True, stdout=self.stdout)
                call_command("seed_internships", stdout=self.stdout)

            self.stdout.write(self.style.MIGRATE_HEADING("Demo accounts"))
            created = ensure_accounts(
                ctx, all_accounts(), reset_passwords=options["reset_passwords"]
            )
            self.stdout.write(
                f"  {created} created, {len(ctx.users) - created} already present"
            )
            aligned = align_legacy_seed_passwords(
                ctx, reset_passwords=options["reset_passwords"]
            )
            if aligned:
                self.stdout.write(
                    f"  {aligned} older seed account(s) moved onto the demo password"
                )
                created += aligned

            for name in chosen:
                self.stdout.write(self.style.MIGRATE_HEADING(f"Scenario: {name}"))
                if _already_seeded(name):
                    self.stdout.write("  already seeded, skipped")
                    continue
                module = __import__(f"demo_data.scenarios.{name}", fromlist=["seed"])
                try:
                    with transaction.atomic():
                        module.seed(ctx)
                except StepFailed as exc:
                    failures.append((name, str(exc)))
                    self.stdout.write(
                        self.style.ERROR(f"  failed and rolled back: {exc}")
                    )
                except Exception as exc:  # noqa: BLE001 - report any crash per scenario and keep going
                    failures.append((name, f"{type(exc).__name__}: {exc}"))
                    self.stdout.write(
                        self.style.ERROR(
                            f"  crashed and rolled back: {type(exc).__name__}: {exc}"
                        )
                    )
                    self.stdout.write(traceback.format_exc())

        self._report(ctx, generated, created, failures, time.monotonic() - started)
        if failures:
            raise CommandError(
                f"{len(failures)} scenario(s) failed: {', '.join(n for n, _ in failures)}"
            )

    def _report(self, ctx, generated, created, failures, seconds):
        self.stdout.write(self.style.MIGRATE_HEADING("Summary"))
        for area, text in ctx.summary:
            self.stdout.write(f"  {area}: {text}")
        self.stdout.write(self.style.MIGRATE_HEADING("Sign-in accounts"))
        width = max(len(a.email) for a in all_accounts())
        self.stdout.write("  Original seed accounts")
        for email in LEGACY_SEED_EMAILS:
            self.stdout.write(f"    {email.ljust(width)}  from seed_multition --demo")
        area = None
        for account in all_accounts():
            if account.key not in ctx.users:
                continue  # Invited by a scenario that did not run.
            if account.area != area:
                area = account.area
                self.stdout.write(f"  {area}")
            self.stdout.write(f"    {account.email.ljust(width)}  {account.role}")
        if not created and not ctx.reset_passwords:
            self.stdout.write(
                "\n  No new accounts; existing demo passwords were left unchanged."
            )
        elif generated:
            self.stdout.write(
                self.style.WARNING(
                    f"\n  Password for the demo accounts set in this run: {ctx.password}"
                )
            )
            self.stdout.write(
                "  It is shown only now. Re-run with --reset-passwords --password ... to change it."
            )
        else:
            self.stdout.write(
                "\n  Demo accounts set in this run use the password you supplied."
            )
        self.stdout.write(
            "  Staff sign in at /workspace/login/, partners at /partner-portal/, everyone else on their portal page."
        )
        self.stdout.write(
            f"  Outgoing email was captured, not sent. Finished in {seconds:.0f}s."
        )
        if not failures:
            self.stdout.write(self.style.SUCCESS("  All scenarios completed."))

"""
The demo seed is exercised end to end so it keeps working as the portals change: if a view,
form or status name moves, this test fails instead of the seed silently producing thin data.
"""

from __future__ import annotations

import io
import shutil
import tempfile
from collections import Counter

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from accounts.models import User
from demo_data.accounts import LEGACY_SEED_EMAILS, all_accounts

PASSWORD = "Demo-Seed-Test-2026!"


class SeedDemoGuardTests(TestCase):
    @override_settings(DEBUG=False)
    def test_refuses_without_debug(self):
        with self.assertRaises(CommandError):
            call_command("seed_demo", password=PASSWORD, stdout=io.StringIO())
        self.assertFalse(
            User.objects.filter(email__endswith="demo.multition.test").exists()
        )

    @override_settings(DEBUG=True)
    def test_rejects_unknown_scenario(self):
        with self.assertRaises(CommandError):
            call_command(
                "seed_demo",
                password=PASSWORD,
                only="nonsense",
                skip_base=True,
                stdout=io.StringIO(),
            )


class SeedDemoEndToEndTests(TestCase):
    """One full run (about two minutes): every scenario must finish and reach its states."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = tempfile.mkdtemp(prefix="seed-demo-test-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        super().tearDownClass()

    def test_full_seed_reaches_every_state_and_is_rerunnable(self):
        from internships.models import (
            InternshipApplication,
            InternshipEnrollment,
            InternTask,
            IssuedCertificate,
        )
        from publishing.models import (
            Manuscript,
            PublicationRecord,
            PublishingFeeInvoice,
        )
        from research.models import ManuscriptSubmission, PaymentTransaction
        from workspace.models import ExpenseRecord, Task

        with override_settings(
            DEBUG=True,
            MEDIA_ROOT=f"{self.tmp}/media",
            BACKUP_STORAGE_DIR=f"{self.tmp}/backups",
        ):
            out = io.StringIO()
            call_command("seed_demo", password=PASSWORD, stdout=out)
            self.assertIn("All scenarios completed.", out.getvalue())

            # Every demo account and every older seed account signs in with the one password.
            for email in [a.email for a in all_accounts()] + list(LEGACY_SEED_EMAILS):
                self.assertTrue(
                    User.objects.get(email=email).check_password(PASSWORD), email
                )

            ms = Counter(Manuscript.objects.values_list("status", flat=True))
            for status in (
                "draft",
                "compliance_revision",
                "editorial_assessment",
                "under_review",
                "minor_revision",
                "proof_review",
                "published",
                "rejected",
                "withdrawn",
                "retracted",
            ):
                self.assertGreater(ms[status], 0, f"no manuscript in {status}")
            self.assertEqual(
                set(PublishingFeeInvoice.objects.values_list("status", flat=True)),
                {"unpaid", "paid", "waived", "refunded"},
            )
            self.assertTrue(
                PublicationRecord.objects.filter(notice_type="correction").exists()
            )

            apps = Counter(
                InternshipApplication.objects.filter(
                    applicant__email__endswith="demo.multition.test"
                ).values_list("status", flat=True)
            )
            for status in (
                "draft",
                "awaiting_payment",
                "submitted",
                "under_review",
                "interview_scheduled",
                "rejected",
                "withdrawn",
                "accepted",
            ):
                self.assertGreater(apps[status], 0, f"no application in {status}")
            self.assertEqual(
                set(InternshipEnrollment.objects.values_list("status", flat=True)),
                {"onboarding", "active", "alumni"},
            )
            self.assertEqual(
                set(InternTask.objects.values_list("status", flat=True)),
                {
                    "assigned",
                    "in_progress",
                    "submitted",
                    "revision_required",
                    "approved",
                },
            )
            certs = IssuedCertificate.objects.all()
            self.assertTrue(
                any(c.revoked_at is None for c in certs)
                and any(c.revoked_at for c in certs)
            )

            self.assertEqual(
                len(set(ManuscriptSubmission.objects.values_list("status", flat=True))),
                9,
            )
            self.assertTrue(
                {"pending", "paid", "waived", "failed", "expired", "refunded"}
                <= set(PaymentTransaction.objects.values_list("status", flat=True))
            )
            self.assertEqual(
                set(ExpenseRecord.objects.values_list("status", flat=True)),
                {"submitted", "approved", "rejected", "paid"},
            )
            self.assertEqual(
                set(Task.objects.values_list("status", flat=True)),
                {"todo", "in_progress", "in_review", "blocked", "done"},
            )

            # A second run tops up nothing twice and leaves passwords alone.
            counts = (
                Manuscript.objects.count(),
                InternshipApplication.objects.count(),
                User.objects.count(),
            )
            out = io.StringIO()
            call_command(
                "seed_demo",
                password="Another-Password-2026!",
                skip_base=True,
                stdout=out,
            )
            self.assertIn("All scenarios completed.", out.getvalue())
            self.assertEqual(
                counts,
                (
                    Manuscript.objects.count(),
                    InternshipApplication.objects.count(),
                    User.objects.count(),
                ),
            )
            self.assertTrue(
                User.objects.get(email=all_accounts()[0].email).check_password(PASSWORD)
            )

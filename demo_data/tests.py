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
from django.db import transaction
from django.test import TestCase, override_settings

from accounts.models import User
from demo_data.accounts import LEGACY_SEED_EMAILS, all_accounts
from demo_data.management.commands.seed_demo import _already_seeded
from demo_data.runner import DemoContext, StepFailed
from demo_data.scenarios import annotation as labelling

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


class SampleLabellingTests(TestCase):
    """The labelling scenario alone, which needs none of the others."""

    @classmethod
    def setUpTestData(cls):
        folder = tempfile.mkdtemp(prefix="seed-labelling-data-")
        cls.addClassCleanup(shutil.rmtree, folder, ignore_errors=True)
        cls.media = override_settings(DEBUG=True, MEDIA_ROOT=folder)
        cls.media.enable()
        cls.addClassCleanup(cls.media.disable)
        with cls.captureOnCommitCallbacks(execute=True):
            call_command("seed_demo", password=PASSWORD, only="annotation", skip_base=True, stdout=io.StringIO())

    def person(self, name: str) -> User:
        return User.objects.get(email=f"{name}@demo.multition.test")

    def test_items_are_in_every_state(self):
        from annotation.models import Annotator, Batch, Item, Label, LabelGuide

        def states(model):
            return set(model.objects.values_list("status", flat=True))

        self.assertEqual(states(Batch), {"preparing", "open", "done"})
        self.assertEqual(states(Item), {"refused", "open", "review", "done", "withdrawn"})
        self.assertEqual(set(Item.objects.values_list("review_reason", flat=True)), {"", "disagree", "asked"})
        self.assertLessEqual({"agreed", "checker"}, set(Item.objects.values_list("settled", flat=True)))
        self.assertLessEqual({"claimed", "saved", "asked"}, states(Label))
        self.assertEqual(states(LabelGuide), {"returned", "agreed", "waiting"})
        self.assertEqual(states(Annotator), {"working", "failed"})

    def test_everything_says_that_it_is_a_sample(self):
        from annotation.models import AnnotationProject, LabelGuide
        from research.models import PartnerOrganization
        from services.models import ProjectFile, ServiceOffering

        texts = [
            *AnnotationProject.objects.values_list("name", flat=True), *LabelGuide.objects.values_list("text", flat=True),
            *ServiceOffering.objects.values_list("name", flat=True),
            *PartnerOrganization.objects.values_list("name", flat=True), *ProjectFile.objects.values_list("name", flat=True),
        ]
        self.assertGreater(len(texts), 40)
        for text in texts:
            self.assertTrue(text.casefold().startswith("sample"), text)

    def test_a_division_that_is_not_live_is_said_in_words(self):
        """The scenario never switches the division on by itself."""
        from annotation.models import AnnotationProject
        from divisions.models import Division

        Division.objects.filter(slug="agriculture").update(status="draft")
        context = DemoContext(password=PASSWORD, stdout=io.StringIO(), style=None)
        context.users = {
            account.key: User.objects.get(email=account.email) for account in labelling.ANNOTATION_ACCOUNTS
        }
        with self.assertRaisesMessage(StepFailed, "not live"), transaction.atomic():
            labelling.seed(context)
        self.assertEqual(Division.objects.get(slug="agriculture").status, "draft")
        self.assertEqual(AnnotationProject.objects.count(), 1)

    def test_the_client_came_by_invitation_and_sees_only_the_client_pages(self):
        from annotation.models import AnnotationProject, Batch, Item, Result

        project = AnnotationProject.objects.get()
        result = Result.objects.get(format="coco")
        staff_pages = [
            "/workspace/directory/", "/workspace/projects/", "/workspace/tasks/", "/workspace/services/",
            "/workspace/annotation/", f"/workspace/annotation/{project.pk}/",
            f"/workspace/annotation/batches/{Batch.objects.first().pk}/",
            f"/workspace/annotation/items/{Item.objects.first().pk}/", f"/workspace/annotation/results/{result.pk}/",
            "/workspace/checking/", f"/workspace/checking/{project.pk}/",
        ]
        for name in ("farm.owner", "farm.reviewer"):
            person = self.person(name)
            self.assertTrue(person.check_password(PASSWORD))
            self.assertIsNotNone(person.invitation_accepted_at)
            self.assertTrue(person.is_partner_only)
            self.assertTrue(self.client.login(username=person.email, password=PASSWORD))
            page = self.client.get(f"/partner-portal/services/labels/{project.pk}/")
            self.assertContains(page, "Sample: spots on maize leaves")
            self.assertNotContains(page, "Sample Annotator")
            download = self.client.get(f"/partner-portal/services/labels/results/{result.pk}/")
            self.assertEqual(download.content[:2], b"PK")
            for address in staff_pages:
                with self.subTest(person=name, address=address):
                    self.assertEqual(self.client.get(address).status_code, 403)
            with self.subTest(person=name, address="labelling"):
                self.assertNotContains(self.client.get("/workspace/labelling/"), "Sample: spots", status_code=403)

    def test_the_answers_fit_the_pictures(self):
        """The people of the sample label well, so the numbers on the pages look real."""
        from annotation.models import Agreement, Annotator

        agreement = Agreement.objects.get(batch__isnull=True)
        self.assertGreater(agreement.score, 0.7)
        self.assertLess(agreement.score, 1)
        self.assertEqual(Annotator.objects.filter(shown_score__isnull=False).count(), 2)

    def test_a_second_run_adds_nothing(self):
        from annotation.models import Item, Label, Result
        from services.models import ServiceRequest

        models = (User, Item, Label, Result, ServiceRequest)
        before = [model.objects.count() for model in models]
        out = io.StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command(
                "seed_demo", password="Another-Password-2026!", only="annotation", skip_base=True, stdout=out
            )
        self.assertIn("already seeded, skipped", out.getvalue())
        self.assertFalse(_already_seeded("services"))  # The other sample services can still come.
        self.assertEqual(before, [model.objects.count() for model in models])
        self.assertTrue(self.person("farm.owner").check_password(PASSWORD))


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

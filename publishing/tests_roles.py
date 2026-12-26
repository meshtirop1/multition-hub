"""
An editor of one journal cannot open another journal's paper.

``AddressTests`` walks every publishing address, API route and admin page. A new one fails the test until it is
listed here with what protects it.
"""

import shutil
import tempfile
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.access import allowed, can
from accounts.audit import events_visible_to, log_audit_event
from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.role_catalogue import DIVISION_MANAGER
from accounts.role_registry import actions, subjects
from accounts.role_services import end_grant
from accounts.scoped_admin import ScopedRecordAdmin
from divisions.models import Division
from multition.testing import grant, health_division, make_journal, make_manuscript, make_publication, make_user
from publishing import api_urls, urls
from publishing import portal_views
from publishing.access_rules import (
    ADMINISTRATOR,
    EDITOR,
    EDITOR_IN_CHIEF,
    HANDLE_PAPER,
    MANAGE_FEES,
    OPEN_PAPER,
    PRODUCE_PAPER,
    PRODUCTION_EDITOR,
    RESOLVE_APPEAL,
    REVIEWER,
    VIEW_FEES,
    VIEW_REPORTS,
)
from publishing.models import (
    AuthorProfile,
    EditorialDecisionRecord,
    Journal,
    JournalAuthorTemplate,
    Manuscript,
    ManuscriptAppeal,
    ManuscriptAuthor,
    ManuscriptVersion,
    PeerReview,
    PublicationRecord,
    PublishingFeeInvoice,
    PublishingNotification,
    VerificationReport,
)
from publishing.permissions import editors_to_tell
from publishing.services.lifecycle import StatusChangedError, transition_manuscript_status

# Addresses that name one paper, or something that belongs to one. Every one must refuse outsiders.
PAPER = {
    'resume_draft', 'manuscript_detail', 'author_proof_pdf', 'download_verification_report',
    'download_manuscript_version', 'reviewer_evaluate', 'reading_help', 'editorial_manage', 'production_manage', 'production_preview_pdf',
}
# Certificates of reviewers and lists of them. Who gets in is tested in tests_certificates.py.
CERTIFICATE = {'certificate_pdf', 'certificate_manage', 'certificate_batch', 'certificate_batch_zip'}
# Pages for a role, with no paper in the address. They show only what the person may see.
FOR_A_ROLE = {'editorial_desk', 'production_studio', 'admin_dashboard', 'issue_certificates'}
# Pages about the signed-in person, their own papers and their own reviews.
OWN = {
    'resend_verification', 'author_dashboard', 'author_profile', 'profile_photo_update', 'own_photo', 'account_delete', 'my_data',
    'submit_manuscript', 'reviewer_dashboard', 'my_certificates', 'orcid_start', 'orcid_callback', 'orcid_disconnect',
}
# What visitors may see is another rule: Model.objects.public(), and secrets in the address or signature.
PUBLIC = {
    'home', 'journals_list', 'journal_detail', 'journal_archive', 'journal_feed', 'journal_issue', 'oai_pmh', 'author_templates',
    'download_template_docx', 'download_template_pdf', 'publications_repository', 'authors', 'public_author',
    'public_author_photo', 'article_detail', 'article_download_pdf', 'article_download_version_pdf',
    'article_cite_bibtex', 'article_cite_ris', 'article_xml', 'article_picture', 'coauthor_confirm', 'fee_webhook', 'author_guidelines',
    'editorial_policies', 'publication_ethics', 'register', 'login', 'login_mfa', 'logout',
    'verify_certificate', 'verify_certificate_detail',
}
API_PUBLIC = {
    f'api-publishing-{name}-{kind}' for name in ('journals', 'templates', 'publications') for kind in ('list', 'detail')
}
API_PROTECTED = {
    'api-publishing-stats', 'api-publishing-manuscripts-list', 'api-publishing-manuscripts-detail',
    'api-publishing-reviews-list', 'api-publishing-reviews-detail',
}


def names(patterns):
    for pattern in patterns:
        if hasattr(pattern, 'url_patterns'):
            yield from names(pattern.url_patterns)
        else:
            yield pattern.name


class JournalsSetUp(TestCase):
    """Two journals in one division, one in another, and people with a role in only one of them."""

    @classmethod
    def setUpClass(cls):
        media = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, media, ignore_errors=True)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media))
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        cls.health = health_division()
        cls.elsewhere = Division.objects.create(slug='elsewhere', name='Elsewhere')
        cls.mine, cls.theirs = make_journal('MINE'), make_journal('THRS')
        cls.far = make_journal('FARR')
        cls.far.division = cls.elsewhere
        cls.far.save()
        cls.author = make_user('author@example.org')
        cls.paper = cls.make_paper(cls.mine)
        cls.other_paper = cls.make_paper(cls.theirs)
        cls.far_paper = cls.make_paper(cls.far)

    @classmethod
    def make_paper(cls, journal, status=Manuscript.Status.ACCEPTED, author=None, **extra):
        paper = make_manuscript(journal, author or cls.author, status=status, title=f'Paper of {journal.code}', **extra)
        version = ManuscriptVersion.objects.create(
            manuscript=paper, version_number=1,
            # Real files, so that nothing but the role check can refuse a download.
            manuscript_file=ContentFile(b'%PDF full', 'full.pdf'),
            anonymized_review_file=ContentFile(b'%PDF blind', 'blind.pdf'),
            file_format=ManuscriptVersion.FileFormat.PDF, uploaded_by=paper.submitting_author,
        )
        ManuscriptVersion.objects.filter(pk=version.pk).update(clean_review_copy_name=version.anonymized_review_file.name)
        paper.report = VerificationReport.objects.create(manuscript_version=version)
        paper.version = version
        paper.review = PeerReview.objects.create(
            manuscript=paper, manuscript_version=version, reviewer=make_user(), round_number=1,
            due_date=timezone.localdate(), status=PeerReview.Status.ACCEPTED,
        )
        return paper

    def back_to_review(self, paper):
        """The papers here are accepted, and a decision closes them for reviewers."""
        paper.status = paper.review.manuscript.status = Manuscript.Status.UNDER_REVIEW
        paper.save()

    def person(self, role=None, place=None, **extra):
        user = make_user(**extra)
        if role:
            grant(user, role, place)
        return user

    def fresh(self, user):
        return User.objects.get(pk=user.pk)

    def paper_address(self, name, paper):
        kwargs = {
            'download_verification_report': {'report_id': paper.report.pk},
            'download_manuscript_version': {'version_id': paper.version.pk},
            'reviewer_evaluate': {'review_id': paper.review.pk},
            'reading_help': {'review_id': paper.review.pk},
        }.get(name, {'manuscript_number': paper.manuscript_number})
        return reverse(f'publishing:{name}', kwargs=kwargs)

    def name(self, person, paper=None, **extra):
        return ManuscriptAuthor.objects.create(
            manuscript=paper or self.paper, order=2, full_name='Co Author', affiliation='A', city='N', country='K',
            email=person.email.upper(), **extra,
        )


class AddressTests(JournalsSetUp):
    def outsiders(self):
        """Everybody who has some role, but not for papers of this journal."""
        finished = make_user()
        PeerReview.objects.create(
            manuscript=self.paper, manuscript_version=self.paper.version, reviewer=finished, round_number=1,
            due_date=timezone.localdate(), status=PeerReview.Status.COMPLETED,
        )
        expired = self.person(EDITOR_IN_CHIEF, self.mine)
        end_grant(UserRoleAssignment.objects.get(user=expired))
        return {
            'someone without a role': self.person(),
            'staff without a role': self.person(is_staff=True),
            'editor of another journal': self.person(EDITOR, self.theirs),
            'editor-in-chief of another journal': self.person(EDITOR_IN_CHIEF, self.theirs),
            'production editor of another journal': self.person(PRODUCTION_EDITOR, self.theirs),
            'administrator of this journal': self.person(ADMINISTRATOR, self.mine),
            'editor-in-chief of another division': self.person(EDITOR_IN_CHIEF, self.elsewhere),
            'manager of this division': self.person(DIVISION_MANAGER, self.health),
            'reviewer of this journal without an invitation': self.person(REVIEWER, self.mine),
            'reviewer whose review is finished': finished,
            'former editor-in-chief of this journal': expired,
        }

    def test_every_address_is_listed_here(self):
        found = set(names(urls.urlpatterns))
        listed = PAPER | CERTIFICATE | FOR_A_ROLE | OWN | PUBLIC
        self.assertEqual(found - listed, set(), 'Say in this file what protects the new address, and test it.')
        self.assertEqual(listed - found, set(), 'This address no longer exists.')
        self.assertEqual(set(names(api_urls.urlpatterns)), API_PUBLIC | API_PROTECTED)
        for pattern in urls.urlpatterns:
            record_names = set(pattern.pattern.converters) - {'slug', 'volume', 'issue', 'template_id', 'history_id', 'token', 'certificate_number', 'number'}
            if record_names:
                self.assertIn(pattern.name, PAPER | CERTIFICATE, f'{pattern.name} takes {record_names}')

    def test_no_outsider_opens_a_paper_through_any_address(self):
        self.paper.publication = make_publication(self.paper)
        for who, user in self.outsiders().items():
            self.client.force_login(user)
            for name in sorted(PAPER):
                address = self.paper_address(name, self.paper)
                for method in (self.client.get, self.client.post):
                    with self.subTest(who=who, name=name, method=method.__name__):
                        answer = method(address, {'action': 'record_decision', 'decision': 'accept'} if method == self.client.post else {})
                        expected = 404 if name in ('reviewer_evaluate', 'reading_help') else 403
                        self.assertEqual(answer.status_code, expected)
                        self.assertNotIn(self.paper.title, '' if answer.streaming else answer.content.decode())
        self.assertFalse(EditorialDecisionRecord.objects.exists())

    def test_visitors_are_asked_to_sign_in(self):
        for name in PAPER:
            answer = self.client.get(self.paper_address(name, self.paper))
            self.assertEqual(answer.status_code, 302, name)
            self.assertIn('/login/', answer['Location'])

    def test_a_file_reaches_the_right_people_in_the_right_form(self):
        self.back_to_review(self.paper)
        address = self.paper_address('download_manuscript_version', self.paper)
        for user, body in ((self.person(EDITOR, self.mine), b'%PDF full'), (self.paper.review.reviewer, b'%PDF blind')):
            self.client.force_login(user)
            answer = self.client.get(address)
            self.assertEqual(answer.status_code, 200)
            self.assertEqual(b''.join(answer.streaming_content) if answer.streaming else answer.content, body)

    def test_the_right_people_do_get_in(self):
        """Without this, a page that refuses everybody would pass the test above."""
        make_publication(self.paper)
        by_role = {
            EDITOR: {'manuscript_detail', 'download_verification_report', 'download_manuscript_version', 'editorial_manage'},
            PRODUCTION_EDITOR: {
                'manuscript_detail', 'download_verification_report', 'download_manuscript_version', 'author_proof_pdf',
                'production_manage', 'production_preview_pdf',
            },
        }
        for role, open_names in by_role.items():
            for place in (self.mine, self.health, None):
                self.client.force_login(self.person(role, place))
                for name in PAPER - {'reviewer_evaluate', 'reading_help'}:
                    with self.subTest(role=role, place=place, name=name):
                        status = self.client.get(self.paper_address(name, self.paper)).status_code
                        self.assertEqual(status == 403, name not in open_names, status)
        self.back_to_review(self.paper)
        self.client.force_login(self.paper.review.reviewer)
        self.assertEqual(self.client.get(self.paper_address('reviewer_evaluate', self.paper)).status_code, 200)

    def test_the_api_gives_outsiders_nothing(self):
        for who, user in self.outsiders().items():
            self.client.force_login(user)
            with self.subTest(who=who):
                for name, pk in (('manuscripts', self.paper.pk), ('reviews', self.paper.review.pk)):
                    self.assertEqual(self.client.get(reverse(f'api-publishing-{name}-detail', args=[pk])).status_code, 404)
                    listed = self.client.get(reverse(f'api-publishing-{name}-list'))
                    self.assertNotIn(str(pk), listed.content.decode())
        self.client.force_login(self.person(EDITOR, self.mine))
        for name, pk in (('manuscripts', self.paper.pk), ('reviews', self.paper.review.pk)):
            self.assertEqual(self.client.get(reverse(f'api-publishing-{name}-detail', args=[pk])).status_code, 200)

    def test_every_admin_page_about_a_paper_is_scoped(self):
        """Django permissions alone open no paper. Notifications are for superusers only."""
        papers = {model for model, subject in subjects.items() if model is Manuscript or subject.same_as}
        for model in apps.get_app_config('publishing').get_models():
            points_to_paper = any(field.related_model in papers for field in model._meta.fields if field.related_model)
            if model is Manuscript or points_to_paper:
                if model is not PublishingNotification:
                    self.assertIn(model, subjects, model)
                if model in admin.site._registry and model is not PublishingNotification:
                    self.assertIsInstance(admin.site._registry[model], ScopedRecordAdmin)

        user = self.person(EDITOR_IN_CHIEF, self.theirs, is_staff=True)
        user.user_permissions.set(Permission.objects.filter(content_type__app_label='publishing'))
        self.client.force_login(user)
        for model, record in ((Manuscript, self.paper), (ManuscriptVersion, self.paper.version),
                              (VerificationReport, self.paper.report), (PeerReview, self.paper.review)):
            name = f'admin:publishing_{model._meta.model_name}'
            page = self.client.get(reverse(f'{name}_changelist'))
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, self.paper.manuscript_number)
            self.assertNotEqual(self.client.get(reverse(f'{name}_change', args=[record.pk])).status_code, 200)
        own_page = self.client.get(reverse('admin:publishing_manuscript_change', args=[self.other_paper.pk]))
        self.assertEqual(own_page.status_code, 200)
        self.assertNotContains(own_page, 'name="journal"')
        notifications = self.client.get(reverse('admin:publishing_publishingnotification_changelist'))
        self.assertEqual(notifications.status_code, 403)


class ListTests(JournalsSetUp):
    def test_a_list_and_a_single_page_always_agree(self):
        everyone = [
            self.author, self.paper.review.reviewer, self.person(is_superuser=True), self.person(is_staff=True),
            *(self.person(role, place) for role in (EDITOR, EDITOR_IN_CHIEF, PRODUCTION_EDITOR, REVIEWER, ADMINISTRATOR)
              for place in (self.mine, self.health, None)),
        ]
        both = self.person(EDITOR, self.mine)
        grant(both, PRODUCTION_EDITOR, self.far)
        everyone += [both, self.person(DIVISION_MANAGER, self.elsewhere)]
        for status in (Manuscript.Status.DRAFT, Manuscript.Status.UNDER_REVIEW, Manuscript.Status.REJECTED):
            self.make_paper(self.mine, status=status)
            self.make_paper(self.far, status=status, author=both)
        papers = list(Manuscript.objects.all())
        for user in everyone:
            for action in (name for name in actions if name.startswith('publishing.')):
                listed = list(allowed(user, action, Manuscript.objects.all()))
                self.assertEqual(len(listed), len(set(listed)), 'A paper is listed twice.')
                self.assertEqual({p for p in papers if can(user, action, p)}, set(listed), (user, action))

    def test_the_desk_lists_and_counts_only_own_journals(self):
        self.make_paper(self.theirs, status=Manuscript.Status.UNDER_REVIEW)
        self.client.force_login(self.person(EDITOR, self.mine))
        page = self.client.get(reverse('publishing:editorial_desk'))
        self.assertContains(page, self.paper.manuscript_number)
        self.assertNotContains(page, self.other_paper.manuscript_number)
        self.assertEqual((page.context['counts']['total'], page.context['counts']['accepted']), (1, 1))
        filtered = self.client.get(reverse('publishing:editorial_desk'), {'journal': self.theirs.slug})
        self.assertNotContains(filtered, self.other_paper.manuscript_number)

    def test_the_studio_lists_only_own_journals(self):
        self.client.force_login(self.person(PRODUCTION_EDITOR, self.mine))
        page = self.client.get(reverse('publishing:production_studio'))
        self.assertContains(page, self.paper.manuscript_number)
        self.assertNotContains(page, self.other_paper.manuscript_number)

    def test_the_overview_counts_only_what_the_person_runs(self):
        self.client.force_login(self.person(DIVISION_MANAGER, self.elsewhere))
        page = self.client.get(reverse('publishing:admin_dashboard'))
        self.assertEqual(page.context['overview']['total_submissions'], 1)
        self.assertEqual([journal.code for journal in page.context['journals']], ['FARR'])
        self.assertNotContains(page, 'Recent Publishing Audit Logs')
        self.assertNotContains(page, 'create_fee_invoice')
        self.assertEqual(self.client.post(reverse('publishing:admin_dashboard'), {'action': 'create_fee_invoice'}).status_code, 403)
        self.client.force_login(self.person(ADMINISTRATOR))
        page = self.client.get(reverse('publishing:admin_dashboard'))
        self.assertEqual(page.context['overview']['total_submissions'], 3)
        self.assertContains(page, 'Recent Publishing Audit Logs')

    def test_the_numbers_of_the_api_follow_the_same_rule(self):
        self.client.force_login(self.person(EDITOR, self.mine))
        self.assertEqual(self.client.get(reverse('api-publishing-stats')).json()['manuscripts_total'], 1)
        for user in (self.person(), self.person(is_staff=True), self.person(REVIEWER, self.mine)):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('api-publishing-stats')).status_code, 403)

    def test_pages_for_a_role_refuse_people_without_it(self):
        for user in (self.person(), self.person(is_staff=True), self.person(REVIEWER, self.mine)):
            self.client.force_login(user)
            for name in FOR_A_ROLE:
                self.assertEqual(self.client.get(reverse(f'publishing:{name}')).status_code, 403, name)

    def test_lists_need_a_fixed_number_of_queries(self):
        editor = self.person(EDITOR, self.mine)
        grant(editor, PRODUCTION_EDITOR, self.mine)
        self.client.force_login(editor)
        addresses = [
            reverse('publishing:editorial_desk'), reverse('publishing:production_studio'),
            reverse('api-publishing-manuscripts-list'), reverse('api-publishing-reviews-list'),
        ]

        def count():
            totals = []
            for address in addresses:
                with CaptureQueriesContext(connection) as queries:
                    self.assertEqual(self.client.get(address).status_code, 200)
                totals.append(len(queries))
            return totals

        count()
        before = count()
        Journal.objects.update(review_model=Journal.ReviewModel.DOUBLE_BLIND)
        for number in range(6):
            grant(editor, EDITOR, make_journal(f'N{number}'))
            self.make_paper(self.mine)
        self.assertEqual(count(), before)

    def test_the_menu_lists_the_places_of_the_person(self):
        editor = self.person(EDITOR, self.mine)
        grant(editor, PRODUCTION_EDITOR, self.health)
        self.client.force_login(editor)
        page = self.client.get(reverse('publishing:editorial_desk'))
        self.assertContains(page, f'?journal={self.mine.slug}')
        self.assertEqual([item['role'] for item in page.context['my_places']], ['Production editor', 'Handling editor'])


class ConflictOfInterestTests(JournalsSetUp):
    def test_nobody_works_on_a_paper_they_wrote_whatever_their_role(self):
        work = (HANDLE_PAPER, RESOLVE_APPEAL, PRODUCE_PAPER, VIEW_FEES, MANAGE_FEES)
        for number, by_email in enumerate((False, True)):
            person = self.person(is_superuser=bool(number))
            for role in (EDITOR_IN_CHIEF, PRODUCTION_EDITOR, ADMINISTRATOR):
                grant(person, role)
            paper = self.make_paper(self.mine, author=None if by_email else person)
            if by_email:
                ManuscriptAuthor.objects.create(
                    manuscript=paper, order=1, full_name='Co', affiliation='A', city='N', country='K', email=person.email.upper()
                )
            for action in work:
                self.assertFalse(can(person, action, paper), action)
                self.assertNotIn(paper, allowed(person, action, Manuscript.objects.all()))
                self.assertTrue(can(person, action, self.other_paper), action)
            self.assertTrue(can(person, OPEN_PAPER, paper), 'They stay its author.')
            self.client.force_login(person)
            self.assertNotContains(self.client.get(reverse('publishing:editorial_desk')), paper.manuscript_number)
            self.assertEqual(self.client.get(self.paper_address('editorial_manage', paper)).status_code, 403)
            self.assertTrue(AuditEvent.objects.filter(
                action='publishing.editorial.coi_blocked', resource_id=paper.manuscript_number).exists())

    def test_an_editor_never_sees_fees_before_the_decision(self):
        editor = self.person(EDITOR, self.mine)
        for role in (PRODUCTION_EDITOR, ADMINISTRATOR):
            grant(editor, role, self.mine)
        finance = self.person(ADMINISTRATOR, self.mine)
        undecided = self.make_paper(self.mine, status=Manuscript.Status.UNDER_REVIEW)
        for paper in (undecided, self.paper):
            PublishingFeeInvoice.objects.create(manuscript=paper, amount=100)
        self.assertFalse(can(editor, VIEW_FEES, undecided))
        self.assertTrue(can(editor, VIEW_FEES, self.paper))
        self.assertTrue(can(finance, VIEW_FEES, undecided))
        self.client.force_login(editor)
        page = self.client.get(self.paper_address('manuscript_detail', undecided))
        self.assertNotContains(page, undecided.fee_invoices.get().invoice_number)
        overview = self.client.get(reverse('publishing:admin_dashboard'))
        self.assertNotContains(overview, undecided.fee_invoices.get().invoice_number)
        self.client.force_login(self.person(EDITOR, self.mine))
        page = self.client.get(self.paper_address('manuscript_detail', self.paper))
        self.assertNotContains(page, self.paper.fee_invoices.get().invoice_number)

    def test_an_invoice_of_another_journal_cannot_be_changed(self):
        invoice = PublishingFeeInvoice.objects.create(manuscript=self.other_paper, amount=100)
        self.client.force_login(self.person(ADMINISTRATOR, self.mine))
        address = reverse('publishing:admin_dashboard')
        for action in ('waive_fee_invoice', 'refund_fee_invoice'):
            data = {'action': action, 'invoice_id': invoice.pk, 'waiver_reason': 'x', 'refund_reason': 'x'}
            self.assertEqual(self.client.post(address, data).status_code, 404, action)
        self.client.post(address, {'action': 'create_fee_invoice', 'manuscript': self.other_paper.pk, 'amount': '5',
                                   'fee_type': 'apc', 'currency': 'USD'})
        self.assertEqual(PublishingFeeInvoice.objects.count(), 1)


class ReviewerTests(JournalsSetUp):
    def setUp(self):
        self.back_to_review(self.paper)

    def test_a_decision_closes_the_paper_for_a_reviewer_who_never_answered(self):
        reviewer = self.paper.review.reviewer
        self.assertTrue(can(reviewer, OPEN_PAPER, self.paper))
        Manuscript.objects.filter(pk=self.paper.pk).update(status=Manuscript.Status.REJECTED)
        self.assertFalse(can(reviewer, OPEN_PAPER, self.paper))
        self.client.force_login(reviewer)
        self.assertEqual(self.client.get(self.paper_address('manuscript_detail', self.paper)).status_code, 403)
        self.assertEqual(self.client.get(self.paper_address('reviewer_evaluate', self.paper)).status_code, 302)

    def test_a_reviewer_reads_no_other_review_and_nothing_that_names_the_author(self):
        Journal.objects.filter(pk=self.mine.pk).update(review_model=Journal.ReviewModel.DOUBLE_BLIND)
        texts = {
            'funding_declaration': 'grant-words', 'coi_declaration': 'conflict-words',
            'ethical_approval_info': 'ethics-words', 'ai_use_disclosure_details': 'tool-words',
        }
        Manuscript.objects.filter(pk=self.paper.pk).update(**texts)
        self.paper.versions.update(author_revision_notes='revision-words')
        PeerReview.objects.create(
            manuscript=self.paper, reviewer=make_user(), round_number=1, status=PeerReview.Status.COMPLETED,
            comments_to_author='other-review-words',
        )
        words = [*texts.values(), 'revision-words', 'other-review-words']
        for reader, sees in ((self.paper.review.reviewer, False), (self.author, True), (self.person(EDITOR, self.mine), True)):
            self.client.force_login(reader)
            page = self.client.get(self.paper_address('manuscript_detail', self.paper)).content.decode()
            for word in words:
                self.assertEqual(word in page, sees, (reader, word))

    def test_nobody_reviews_and_handles_the_same_paper(self):
        editor, colleague = self.person(EDITOR_IN_CHIEF, self.mine), self.person(EDITOR, self.mine)
        for role in (PRODUCTION_EDITOR, ADMINISTRATOR):
            grant(editor, role, self.mine)
        self.client.force_login(editor)
        address = self.paper_address('editorial_manage', self.paper)
        self.client.post(address, {'action': 'assign_reviewer', 'reviewer': editor.pk})
        self.assertFalse(self.paper.peer_reviews.filter(reviewer=editor).exists())
        review = PeerReview.objects.create(manuscript=self.paper, reviewer=editor, round_number=1)
        self.assertTrue(can(editor, HANDLE_PAPER, self.paper), 'An invitation alone shuts nobody out.')
        for status in (PeerReview.Status.ACCEPTED, PeerReview.Status.COMPLETED):
            PeerReview.objects.filter(pk=review.pk).update(status=status)
            for action in (HANDLE_PAPER, RESOLVE_APPEAL, VIEW_FEES, MANAGE_FEES):
                self.assertFalse(can(editor, action, self.paper), (status, action))
            self.assertEqual(self.client.get(address).status_code, 403)
        self.assertTrue(can(colleague, HANDLE_PAPER, self.paper))
        PeerReview.objects.filter(pk=review.pk).update(status=PeerReview.Status.ACCEPTED)
        Manuscript.objects.filter(pk=self.paper.pk).update(status=Manuscript.Status.REJECTED)
        self.assertFalse(can(editor, RESOLVE_APPEAL, self.paper))
        self.assertContains(self.client.get(reverse('publishing:reviewer_dashboard')), 'Give this review back')
        self.client.post(reverse('publishing:reviewer_evaluate', args=[review.pk]), {'action': 'decline_invitation'})
        self.assertTrue(can(editor, RESOLVE_APPEAL, self.paper))

    def test_nobody_is_invited_when_the_paper_changes_at_that_moment(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.EDITORIAL_ASSESSMENT)
        self.client.force_login(self.person(EDITOR, self.mine))
        invited = self.person(REVIEWER, self.mine)
        with mock.patch('publishing.portal_views.transition_manuscript_status', side_effect=StatusChangedError):
            self.client.post(self.paper_address('editorial_manage', paper), {'action': 'assign_reviewer', 'reviewer': invited.pk})
        self.assertFalse(paper.peer_reviews.filter(reviewer=invited).exists())
        self.assertFalse(PublishingNotification.objects.filter(recipient=invited).exists())
        self.assertFalse(AuditEvent.objects.filter(action='publishing.reviewer.assigned').exists())

    def test_a_decided_paper_gets_no_more_reviewers(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.REJECTED)
        self.client.force_login(self.person(EDITOR, self.mine))
        invited = self.person(REVIEWER, self.mine)
        self.client.post(self.paper_address('editorial_manage', paper), {'action': 'assign_reviewer', 'reviewer': invited.pk})
        self.assertFalse(paper.peer_reviews.filter(reviewer=invited).exists())

    def test_other_roles_do_not_lift_the_blinding(self):
        Journal.objects.filter(pk=self.mine.pk).update(review_model=Journal.ReviewModel.DOUBLE_BLIND)
        reviewer = self.paper.review.reviewer
        for role in (PRODUCTION_EDITOR, ADMINISTRATOR):
            grant(reviewer, role, self.mine)
        PublishingFeeInvoice.objects.create(manuscript=self.paper, amount=100)
        self.client.force_login(reviewer)
        page = self.client.get(self.paper_address('manuscript_detail', self.paper))
        self.assertNotContains(page, self.author.full_name)
        self.assertNotContains(page, self.paper.fee_invoices.get().invoice_number)

    def test_access_ends_with_the_review(self):
        review = self.paper.review
        for status, is_open in ((PeerReview.Status.ASSIGNED, True), (PeerReview.Status.ACCEPTED, True),
                                (PeerReview.Status.COMPLETED, False), (PeerReview.Status.DECLINED, False)):
            review.status = status
            review.save()
            self.assertEqual(review.is_open, is_open)
            self.assertEqual(can(review.reviewer, OPEN_PAPER, self.paper), is_open, status)
            self.client.force_login(review.reviewer)
            page = self.client.get(self.paper_address('reviewer_evaluate', self.paper))
            self.assertEqual(page.status_code, 200 if is_open else 302, status)
            self.assertEqual(self.client.get(reverse('publishing:reviewer_dashboard')).status_code, 200)

    def test_a_blinded_reviewer_learns_no_name_from_the_history_or_the_api(self):
        Journal.objects.filter(pk=self.mine.pk).update(review_model=Journal.ReviewModel.DOUBLE_BLIND)
        paper = Manuscript.objects.get(pk=self.paper.pk)
        paper.state_transitions.create(from_status='submitted', to_status='withdrawn', actor=self.author, reason='secret words')
        self.client.force_login(self.paper.review.reviewer)
        page = self.client.get(self.paper_address('manuscript_detail', self.paper))
        self.assertNotContains(page, 'secret words')
        self.assertNotContains(page, self.author.full_name)
        body = self.client.get(reverse('api-publishing-manuscripts-detail', args=[paper.pk])).json()
        self.assertEqual(body['authors'], [{'full_name': 'Anonymized (Double-Blind Review)'}])

    def test_an_author_does_not_learn_who_reviews(self):
        self.paper.state_transitions.create(
            from_status='submitted', to_status='under_review', actor=None, reason='Assigned peer reviewer hidden@example.org'
        )
        self.client.force_login(self.author)
        self.assertNotContains(self.client.get(self.paper_address('manuscript_detail', self.paper)), 'hidden@example.org')


class AuthorAddressTests(JournalsSetUp):
    """Being named on a paper is a conflict at once, but opens the paper only for a confirmed address."""

    def confirm(self, person):
        User.objects.filter(pk=person.pk).update(email_verified_at=timezone.now())

    def test_an_unconfirmed_address_opens_nothing(self):
        guest = make_user(email_verified_at=None)
        paper = self.make_paper(self.mine, status=Manuscript.Status.REJECTED)
        paper.fee_invoices.create(amount=100)
        self.name(guest, paper, is_corresponding=True)
        self.client.force_login(guest)
        closed = ('manuscript_detail', 'download_verification_report', 'download_manuscript_version', 'author_proof_pdf')
        for name in closed:
            self.assertEqual(self.client.get(self.paper_address(name, paper)).status_code, 403, name)
        self.assertNotContains(self.client.get(reverse('publishing:author_dashboard')), paper.manuscript_number)
        detail = self.paper_address('manuscript_detail', paper)
        for data in ({'action': 'withdraw_manuscript', 'withdrawal_reason': 'x' * 20},
                     {'action': 'submit_appeal', 'grounds': 'x' * 60}):
            self.assertEqual(self.client.post(detail, data).status_code, 403)
        self.assertEqual(self.client.get(reverse('api-publishing-manuscripts-detail', args=[paper.pk])).status_code, 404)
        self.confirm(guest)
        self.assertEqual(self.client.get(detail).status_code, 200)
        self.assertContains(self.client.get(reverse('publishing:author_dashboard')), paper.manuscript_number)

    def test_an_unconfirmed_address_is_still_a_conflict(self):
        editor = make_user(email_verified_at=None)
        grant(editor, EDITOR, self.mine)
        self.name(editor)
        self.assertFalse(can(editor, HANDLE_PAPER, self.paper))

    def test_an_unconfirmed_address_gets_no_public_author_page(self):
        from publishing.profiles import is_public_author, published_records_for

        guest = make_user(email_verified_at=None)
        profile = AuthorProfile.objects.create(user=guest, public_profile_enabled=True)
        make_publication(self.paper)
        self.name(guest)
        self.assertFalse(is_public_author(profile) or published_records_for(guest).exists())
        self.confirm(guest)
        self.assertTrue(is_public_author(profile) and published_records_for(self.fresh(guest)).exists())

    def test_a_listed_editor_can_say_they_did_not_write_the_paper(self):
        editor, chief = self.person(EDITOR, self.mine), self.person(EDITOR_IN_CHIEF, self.mine)
        row = self.name(editor)
        address = reverse('publishing:coauthor_confirm', args=[row.confirmation_token])
        self.assertEqual(self.client.post(address, {'answer': 'not_me'}).status_code, 403, 'The link alone is not enough.')
        self.client.force_login(chief)
        self.assertEqual(self.client.post(address, {'answer': 'not_me'}).status_code, 403, 'Only the person themselves.')
        self.client.force_login(editor)
        self.assertContains(self.client.get(self.paper_address('manuscript_detail', self.paper)), address)
        self.assertFalse(can(editor, HANDLE_PAPER, self.paper))
        self.assertContains(self.client.post(address, {'answer': 'not_me'}), 'The editorial office has been told')
        self.assertFalse(can(editor, HANDLE_PAPER, self.paper), 'Saying so is not enough.')
        self.assertFalse(can(editor, OPEN_PAPER, self.paper), 'It is closed for them at once.')
        self.assertEqual(
            list(PublishingNotification.objects.filter(event_type='authorship_denied').values_list('recipient', flat=True)),
            [chief.pk],
        )
        self.assertTrue(AuditEvent.objects.filter(action='publishing.coauthor.denied', actor=editor).exists())
        page, agree = self.paper_address('editorial_manage', self.paper), {'action': 'accept_denied_authorship', 'author_id': row.pk}
        for user, status in ((editor, 403), (self.person(EDITOR, self.mine), 403), (chief, 302)):
            self.client.force_login(user)
            self.assertEqual(self.client.post(page, agree).status_code, status)
            self.assertEqual(can(editor, HANDLE_PAPER, self.paper), status == 302)
        self.assertEqual(self.client.post(page, agree).status_code, 404, 'It is settled once.')
        self.client.logout()
        self.client.post(address)
        self.assertTrue(can(editor, HANDLE_PAPER, self.paper), 'The link alone changes the answer no more.')
        self.client.force_login(editor)
        self.client.post(address)
        self.assertFalse(can(editor, HANDLE_PAPER, self.paper), 'They may say that they are an author after all.')
        self.assertTrue(PublishingNotification.objects.filter(recipient=chief, event_type='authorship_denial_reversed').exists())
        self.assertTrue(can(editor, OPEN_PAPER, self.paper))

    def test_a_chief_who_wrote_the_paper_cannot_settle_it_alone(self):
        chief = self.person(EDITOR_IN_CHIEF, self.mine)
        row = self.name(chief, coauthor_confirmed=True)
        self.client.force_login(chief)
        self.client.post(reverse('publishing:coauthor_confirm', args=[row.confirmation_token]), {'answer': 'not_me'})
        row.refresh_from_db()
        self.assertTrue(row.denied_at)
        answer = self.client.post(self.paper_address('editorial_manage', self.paper), {'action': 'accept_denied_authorship', 'author_id': row.pk})
        self.assertEqual(answer.status_code, 403)
        for action in (HANDLE_PAPER, RESOLVE_APPEAL, PRODUCE_PAPER):
            self.assertFalse(can(chief, action, self.paper))

    def test_saving_a_draft_again_keeps_who_said_not_me(self):
        member = make_user()
        draft = self.make_paper(self.mine, status=Manuscript.Status.DRAFT)
        denied = self.name(member, draft)
        ManuscriptAuthor.objects.filter(pk=denied.pk).update(denied_at=timezone.now())
        self.client.force_login(self.author)
        lines = [f'{user.full_name} | D | A | N | K | {user.email} | | no' for user in (self.author, member)]
        data = {
            'submission_mode': 'draft', 'journal': draft.journal_id, 'title': 'T', 'abstract': 'Text.', 'keywords': 'a, b',
            'article_type': draft.article_type, 'ai_use_disclosure_type': draft.ai_use_disclosure_type,
            'co_authors_lines': '\n'.join(lines),
        }
        self.assertEqual(self.client.post(reverse('publishing:resume_draft', args=[draft.manuscript_number]), data).status_code, 302)
        rows = {row.email.lower(): row for row in draft.authors.all()}
        self.assertTrue(rows[member.email].denied_at, 'Saving the draft again keeps the answer.')
        self.assertIsNone(rows[self.author.email].denied_at)

    def test_whoever_submitted_or_uploaded_cannot_say_it_is_not_them(self):
        editor = self.person(EDITOR, self.mine)
        self.paper.versions.update(uploaded_by=editor)
        uploaded = self.name(editor)
        submitted = self.name(editor, self.make_paper(self.mine, author=editor))
        self.client.force_login(editor)
        for row in (uploaded, submitted):
            address = reverse('publishing:coauthor_confirm', args=[row.confirmation_token])
            self.assertEqual(self.client.post(address, {'answer': 'not_me'}).status_code, 403)
            self.assertFalse(can(editor, HANDLE_PAPER, row.manuscript))

    def test_a_co_author_who_edits_a_draft_does_not_take_it_over(self):
        helper = self.person()
        draft = self.make_paper(self.mine, status=Manuscript.Status.DRAFT)
        self.name(helper, draft, is_corresponding=True)
        self.client.force_login(helper)
        answer = self.client.post(reverse('publishing:resume_draft', args=[draft.manuscript_number]), {
            'submission_mode': 'draft', 'journal': draft.journal_id, 'title': 'A new title', 'abstract': 'Text.',
            'keywords': 'a, b', 'article_type': draft.article_type,
            'ai_use_disclosure_type': draft.ai_use_disclosure_type,
        })
        self.assertEqual(answer.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual((draft.title, draft.submitting_author), ('A new title', self.author))


class HiddenNamesTests(JournalsSetUp):
    def log(self, action, resource_id, **metadata):
        return log_audit_event(action=action, resource_type='x', resource_id=resource_id, actor=self.paper.review.reviewer, metadata=metadata)

    def test_the_audit_log_does_not_tell_an_author_who_reviews(self):
        own = [
            self.log('publishing.reviewer.assigned', self.paper.manuscript_number),
            self.log('publishing.review.submitted', str(self.paper.review.pk)),
            self.log('publishing.confidential_file.accessed', 'file', manuscript=self.paper.manuscript_number),
            self.log(f'permission.denied.{OPEN_PAPER}', self.paper.manuscript_number),
        ]
        other = self.log('publishing.reviewer.assigned', 'another paper')
        fee = self.log('publishing.fee.paid', 'INV-1')
        self.assertFalse(events_visible_to(self.author).filter(pk__in=[event.pk for event in own]).exists())
        self.assertEqual(events_visible_to(self.author).filter(pk__in=[other.pk, fee.pk]).count(), 2)
        self.assertEqual(events_visible_to(self.person()).filter(pk__in=[event.pk for event in own]).count(), 4)
        stopped = self.log('security.waf.blocked', f'/publishing/portal/reviewer/{self.paper.review.pk}/')
        AuditEvent.objects.filter(pk=stopped.pk).update(resource_type='http_request')
        self.assertFalse(events_visible_to(self.author).filter(pk=stopped.pk).exists())
        discount = self.log('payments.discount_code.redeemed', '1', target='publishing_invoice:INV-1')
        internship = self.log('payments.discount_code.redeemed', '2', target='internship:1')
        seen = events_visible_to(self.person(EDITOR, self.theirs))
        self.assertFalse(seen.filter(pk__in=[fee.pk, discount.pk]).exists())
        self.assertTrue(seen.filter(pk=internship.pk).exists())
        role = Role.objects.create(slug='log-reader', name='Log reader', can_view_audit_logs=True)
        UserRoleAssignment.objects.create(user=self.author, role=role)
        self.client.force_login(self.author)
        page = self.client.get(reverse('workspace:audit_log'))
        self.assertEqual(page.status_code, 200)
        self.assertFalse({event.pk for event in own} & {event.pk for event in page.context['events']})
        listed = {row['id'] for row in self.client.get(reverse('api-audit-events-list')).json()['results']}
        self.assertTrue(str(other.pk) in listed or other.pk in listed)
        self.assertFalse({str(event.pk) for event in own} & {str(pk) for pk in listed})

    def test_the_audit_log_does_not_tell_a_reviewer_who_wrote_the_paper(self):
        invoice = PublishingFeeInvoice.objects.create(manuscript=self.paper, amount=Decimal('100.00'))
        number, reviewer = self.paper.manuscript_number, self.paper.review.reviewer

        def by_author(action, resource_id, **metadata):
            return log_audit_event(action=action, resource_type='x', resource_id=resource_id, actor=self.author, metadata=metadata).pk

        told = [
            by_author('publishing.manuscript.submitted', number),
            by_author('publishing.fee.paid', invoice.invoice_number),
            by_author('payments.discount_code.redeemed', '1', target=f'publishing_invoice:{invoice.invoice_number}'),
            by_author('publishing.file.downloaded', 'a file'),
        ]
        own = self.log('publishing.review.submitted', number).pk
        Journal.objects.filter(pk=self.mine.pk).update(review_model=Journal.ReviewModel.DOUBLE_BLIND)
        seen = events_visible_to(reviewer)
        self.assertFalse(seen.filter(pk__in=told).exists())
        self.assertTrue(seen.filter(pk=own).exists(), 'What they did themselves stays.')
        self.assertEqual(events_visible_to(self.person()).filter(pk__in=told).count(), 4)
        Journal.objects.filter(pk=self.mine.pk).update(review_model=Journal.ReviewModel.OPEN_REVIEW)
        self.assertEqual(events_visible_to(reviewer).filter(pk__in=told).count(), 4)

    def test_finance_pages_hide_the_payer_from_whoever_works_on_the_paper(self):
        editor = self.person(EDITOR, self.mine)
        role = Role.objects.create(slug='finance-staff', name='Finance staff', can_access_finance=True)
        finance = self.person()
        for user in (editor, finance):
            UserRoleAssignment.objects.create(user=user, role=role)
        open_paper = self.make_paper(self.mine, status=Manuscript.Status.UNDER_REVIEW)
        for paper in (open_paper, self.paper):
            paper.fee_invoices.create(amount=100)
        hidden, shown = open_paper.fee_invoices.get().invoice_number, self.paper.fee_invoices.get().invoice_number
        for name in ('finance_overview', 'finance_ledger_csv'):
            for user, sees in ((editor, False), (finance, True)):
                self.client.force_login(user)
                text = self.client.get(reverse(f'payments:{name}')).content.decode()
                self.assertIn(shown, text)
                self.assertEqual(hidden in text or open_paper.manuscript_number in text, sees, (name, user))

    def test_a_damaged_id_in_a_form_is_not_found(self):
        chief = self.person(EDITOR_IN_CHIEF, self.mine)
        paper = self.make_paper(self.mine, status=Manuscript.Status.REJECTED)
        self.client.force_login(chief)
        for data in ({'action': 'resolve_appeal', 'appeal_id': 'x'}, {'action': 'resolve_appeal'}):
            self.assertEqual(self.client.post(self.paper_address('editorial_manage', paper), data).status_code, 404)
        self.client.force_login(self.author)
        for action in ('pay_invoice', 'apply_discount_code'):
            answer = self.client.post(self.paper_address('manuscript_detail', paper), {'action': action, 'invoice_id': 'x'})
            self.assertEqual(answer.status_code, 404, action)


class AdminLimitTests(JournalsSetUp):
    def test_staff_read_papers_in_the_admin_but_only_a_superuser_changes_them(self):
        chief, boss = self.person(EDITOR_IN_CHIEF, self.mine, is_staff=True), self.person(is_staff=True, is_superuser=True)
        chief.user_permissions.set(Permission.objects.filter(content_type__app_label='publishing'))
        address = reverse('admin:publishing_manuscript_change', args=[self.paper.pk])
        for user, may_change in ((chief, False), (boss, True)):
            self.client.force_login(user)
            page = self.client.get(address)
            self.assertEqual(page.status_code, 200)
            self.assertEqual('name="_save"' in page.content.decode(), may_change)
        self.client.force_login(chief)
        self.assertEqual(self.client.post(address, {'status': 'published'}).status_code, 403)

    def test_settings_of_a_journal_are_for_the_people_who_run_it(self):
        chief, editor = (self.person(role, self.mine, is_staff=True) for role in (EDITOR_IN_CHIEF, EDITOR))
        for user, listed in ((chief, ['MINE']), (editor, [])):
            user.user_permissions.set(Permission.objects.filter(content_type__app_label='publishing'))
            self.client.force_login(user)
            page = self.client.get(reverse('admin:publishing_journal_changelist'))
            self.assertEqual([journal.code for journal in page.context['cl'].queryset], listed)
            self.assertEqual(self.client.get(reverse('admin:publishing_journal_add')).status_code, 403)
        self.client.force_login(chief)
        template = JournalAuthorTemplate.objects.create(journal=self.mine, title='Mine', version_label='v1')
        page = self.client.get(reverse('admin:publishing_journalauthortemplate_change', args=[template.pk]))
        self.assertContains(page, 'name="title"')
        self.assertNotContains(page, 'name="is_universal"')
        self.assertEqual(self.client.get(reverse('admin:publishing_journal_change', args=[self.theirs.pk])).status_code, 302)
        page = self.client.get(reverse('admin:publishing_journal_change', args=[self.mine.pk]))
        self.assertContains(page, 'name="title"')
        self.assertNotContains(page, 'name="division"')
        self.assertNotContains(page, 'name="review_model"')
        self.assertNotContains(page, 'name="subdomain"')
        self.client.force_login(self.person(is_staff=True, is_superuser=True))
        page = self.client.get(reverse('admin:publishing_journal_change', args=[self.mine.pk]))
        self.assertContains(page, 'name="subdomain"')


class AuthorListTests(JournalsSetUp):
    def test_a_reader_never_sees_somebody_who_did_not_write_the_paper(self):
        real, wrong = self.name(make_user(), coauthor_confirmed=True), self.name(make_user())
        ManuscriptAuthor.objects.filter(pk=wrong.pk).update(denied_at=timezone.now())
        self.assertTrue(self.paper.has_open_authorship_question)
        self.assertIn(wrong, self.paper.credited_authors, 'One claim alone does not change the list.')
        ManuscriptAuthor.objects.filter(pk=wrong.pk).update(denial_accepted_at=timezone.now())
        self.assertFalse(self.paper.has_open_authorship_question)
        self.assertIn(real, self.paper.credited_authors)
        self.assertNotIn(wrong, self.paper.credited_authors)

    def test_an_open_question_about_the_authors_stops_publishing(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.PROOF_REVIEW)
        record = PublicationRecord.objects.create(
            manuscript=paper, journal=self.mine, article_number='MINE-1',
            author_proof_status=PublicationRecord.AuthorProofStatus.APPROVED,
        )
        ManuscriptAuthor.objects.filter(pk=self.name(make_user(), paper).pk).update(denied_at=timezone.now())
        self.client.force_login(self.person(PRODUCTION_EDITOR, self.mine))
        answer = self.client.post(self.paper_address('production_manage', paper), {'action': 'publish_official'}, follow=True)
        self.assertContains(answer, 'did not write this paper')
        record.refresh_from_db()
        self.assertFalse(record.is_published)

    def test_a_reviewer_reads_no_letters_or_appeals_that_name_the_authors(self):
        Journal.objects.filter(pk=self.mine.pk).update(review_model=Journal.ReviewModel.DOUBLE_BLIND)
        EditorialDecisionRecord.objects.create(
            manuscript=self.paper, editor=self.person(EDITOR, self.mine), decision='minor_revision',
            decision_letter='Dear Doctor Surname', round_number=1,
        )
        ManuscriptAppeal.objects.create(manuscript=self.paper, submitted_by=self.author, grounds='We from the Named Institute')
        address = self.paper_address('manuscript_detail', self.paper)
        for user, sees in ((self.paper.review.reviewer, False), (self.author, True)):
            self.client.force_login(user)
            page = self.client.get(address)
            for text in ('Dear Doctor Surname', 'Named Institute'):
                self.assertEqual(text in page.content.decode(), sees, text)

    def test_the_answer_of_another_journal_does_not_say_who_wrote_a_paper(self):
        editor = self.person(EDITOR, self.theirs)
        self.name(editor)
        self.client.force_login(editor)
        self.client.get(self.paper_address('editorial_manage', self.paper))
        self.assertFalse(AuditEvent.objects.filter(action='publishing.editorial.coi_blocked').exists())

    def test_a_draft_that_was_sent_in_another_tab_stays_sent(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.DRAFT)
        self.client.force_login(self.author)
        address, real = reverse('publishing:resume_draft', args=[paper.manuscript_number]), portal_views._lock_draft

        def sent_meanwhile(draft):
            Manuscript.objects.filter(pk=draft.pk).update(status=Manuscript.Status.SUBMITTED)
            real(draft)

        with mock.patch('publishing.portal_views._lock_draft', side_effect=sent_meanwhile):
            answer = self.client.post(address, {
                'submission_mode': 'draft', 'journal': paper.journal_id, 'title': 'Changed', 'abstract': 'Text.',
                'keywords': 'a, b', 'article_type': paper.article_type,
                'ai_use_disclosure_type': paper.ai_use_disclosure_type, 'co_authors_lines': '',
            })
        self.assertRedirects(answer, address, fetch_redirect_response=False)
        paper.refresh_from_db()
        self.assertNotEqual(paper.title, 'Changed')

    def test_the_numbers_page_of_an_editor_is_about_their_journals(self):
        self.client.force_login(self.person(EDITOR, self.mine))
        numbers = self.client.get(reverse('api-publishing-stats')).json()
        self.assertEqual((numbers['journals_active'], numbers['external_providers']), (1, []))


class SuperuserTests(JournalsSetUp):
    def test_opening_a_paper_only_as_superuser_is_recorded_everywhere(self):
        boss = self.person(is_superuser=True, is_staff=True)
        self.client.force_login(boss)
        addresses = [
            self.paper_address('manuscript_detail', self.paper), self.paper_address('editorial_manage', self.paper),
            self.paper_address('download_verification_report', self.paper), self.paper_address('production_manage', self.paper),
            reverse('api-publishing-manuscripts-detail', args=[self.paper.pk]),
            reverse('admin:publishing_manuscript_change', args=[self.paper.pk]),
        ]
        for number, address in enumerate(addresses, start=1):
            self.assertEqual(self.client.get(address).status_code, 200, address)
            self.assertEqual(AuditEvent.objects.filter(action='superuser.opened', actor=boss).count(), number, address)

    def test_a_superuser_with_a_real_role_is_not_recorded_as_one(self):
        self.client.force_login(self.person(EDITOR, self.mine, is_superuser=True))
        self.client.get(self.paper_address('editorial_manage', self.paper))
        self.assertFalse(AuditEvent.objects.filter(action='superuser.opened').exists())

    def test_a_refusal_is_recorded(self):
        self.client.force_login(self.person(EDITOR, self.theirs))
        self.client.get(self.paper_address('manuscript_detail', self.paper))
        event = AuditEvent.objects.get(action=f'permission.denied.{OPEN_PAPER}')
        self.assertEqual((event.resource_id, event.outcome), (self.paper.manuscript_number, AuditEvent.Outcome.DENIED))


class NewsForEditorsTests(JournalsSetUp):
    def test_news_goes_to_the_handling_editor_or_else_to_the_editors_who_may_handle_the_paper(self):
        handling = self.person(EDITOR, self.mine)
        colleague, stranger = self.person(EDITOR_IN_CHIEF, self.health), self.person(EDITOR, self.theirs)
        conflicted = self.person(EDITOR, self.mine)
        ManuscriptAuthor.objects.create(
            manuscript=self.paper, order=1, full_name='Co', affiliation='A', city='N', country='K', email=conflicted.email
        )
        self.assertEqual(editors_to_tell(self.paper), [])
        self.paper.assigned_editor = handling
        self.assertEqual(editors_to_tell(self.paper), [handling])
        end_grant(UserRoleAssignment.objects.get(user=handling))
        self.paper.assigned_editor = self.fresh(handling)
        self.assertEqual(editors_to_tell(self.paper), [colleague])
        self.assertNotIn(stranger, editors_to_tell(self.paper))

    def test_only_the_chief_of_this_journal_decides_an_appeal(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.REJECTED)
        appeal = ManuscriptAppeal.objects.create(manuscript=paper, submitted_by=self.author, grounds='Please look again.')
        both = self.person(EDITOR, self.mine)
        grant(both, EDITOR_IN_CHIEF, self.theirs)
        self.client.force_login(both)
        self.assertEqual(self.client.get(self.paper_address('editorial_manage', paper)).status_code, 200)
        answer = self.client.post(self.paper_address('editorial_manage', paper), {'action': 'resolve_appeal', 'appeal_id': appeal.pk})
        self.assertEqual(answer.status_code, 403)

    def test_an_appeal_is_decided_once_and_not_by_the_editor_who_rejected(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.REJECTED)
        appeal = ManuscriptAppeal.objects.create(manuscript=paper, submitted_by=self.author, grounds='Please look again.')
        first, second = self.person(EDITOR_IN_CHIEF, self.mine), self.person(EDITOR_IN_CHIEF, self.mine)
        paper.editorial_decisions.create(editor=first, decision=EditorialDecisionRecord.Decision.REJECT, decision_letter='No.')

        def decide(user, outcome):
            self.client.force_login(user)
            self.client.post(self.paper_address('editorial_manage', paper), {
                'action': 'resolve_appeal', 'appeal_id': appeal.pk, 'appeal_outcome': outcome,
            })
            appeal.refresh_from_db()
            return appeal.status

        before = appeal.status
        self.assertEqual(decide(first, ManuscriptAppeal.Status.UPHELD_REJECTION), before)
        self.assertEqual(decide(second, ManuscriptAppeal.Status.UPHELD_REJECTION), ManuscriptAppeal.Status.UPHELD_REJECTION)
        self.assertEqual(decide(second, ManuscriptAppeal.Status.REOPENED_REVIEW), ManuscriptAppeal.Status.UPHELD_REJECTION)

    def test_a_decision_belongs_to_the_paper_the_editor_saw(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.UNDER_REVIEW)
        address = self.paper_address('editorial_manage', paper)

        def decide(decision):
            self.client.force_login(self.person(EDITOR, self.mine))
            self.assertContains(self.client.get(address), 'name="seen_status"')
            self.client.post(address, {'action': 'record_decision', 'decision': decision, 'decision_letter': 'A letter that is long enough.'})
            self.assertLess(paper.editorial_decisions.count(), 2, 'Without the status they saw, nothing is decided.')
            return self.client.post(address, {
                'action': 'record_decision', 'seen_status': 'under_review', 'decision': decision,
                'decision_letter': 'A letter that is long enough to send.',
            })

        decide('reject')
        for late in ('accept', 'reject'):
            self.assertRedirects(decide(late), address)
        paper.refresh_from_db()
        self.assertEqual(paper.status, Manuscript.Status.REJECTED)
        self.assertEqual(paper.editorial_decisions.count(), 1)
        self.assertEqual(PublishingNotification.objects.filter(event_type='editorial_decision').count(), 1)

    def test_nothing_is_saved_when_someone_else_was_faster(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.REJECTED)
        appeal = ManuscriptAppeal.objects.create(manuscript=paper, submitted_by=self.author, grounds='Please look again.')
        self.client.force_login(self.person(EDITOR_IN_CHIEF, self.mine))
        with mock.patch('publishing.portal_views.transition_manuscript_status', side_effect=StatusChangedError):
            answer = self.client.post(self.paper_address('editorial_manage', paper), {
                'action': 'resolve_appeal', 'appeal_id': appeal.pk, 'appeal_outcome': 'reopened_assessment',
            })
        self.assertEqual(answer.status_code, 302)
        appeal.refresh_from_db()
        self.assertIsNone(appeal.resolved_at)

    def test_the_status_in_the_database_counts_when_two_people_decide(self):
        paper = self.make_paper(self.mine, status=Manuscript.Status.UNDER_REVIEW)
        first, second = Manuscript.objects.get(pk=paper.pk), Manuscript.objects.get(pk=paper.pk)
        transition_manuscript_status(first, Manuscript.Status.REJECTED)
        with self.assertRaises(ValidationError):
            transition_manuscript_status(second, Manuscript.Status.ACCEPTED)
        self.assertEqual(Manuscript.objects.get(pk=paper.pk).status, Manuscript.Status.REJECTED)


class MoveTests(TestCase):
    """The flags become grants, so nobody who edits today is locked out on release day."""

    def setUp(self):
        from importlib import import_module

        self.move = import_module('publishing.migrations.0012_move_flags_to_role_grants')
        self.journals = [make_journal('AAAA'), make_journal('BBBB')]

    def flagged(self, *flags, **extra):
        user = make_user(**extra)
        AuthorProfile.objects.create(user=user, **dict.fromkeys(flags, True))
        return user

    def held(self, user):
        return sorted(user.role_assignments.filter(revoked_at__isnull=True, note=self.move.NOTE).values_list('role__slug', 'scope_id'))

    def test_every_flag_becomes_a_role_in_every_journal(self):
        cases = {
            self.flagged('is_editor'): EDITOR,
            self.flagged('is_editor', 'is_editor_in_chief'): EDITOR_IN_CHIEF,
            self.flagged('is_publisher'): PRODUCTION_EDITOR,
            self.flagged('is_reviewer'): REVIEWER,
        }
        nobody = [self.flagged(), self.flagged('is_editor', is_active=False), make_user(is_staff=True)]
        self.move.move(apps, None)
        for user, slug in cases.items():
            self.assertEqual(self.held(user), sorted((slug, str(journal.pk)) for journal in self.journals))
        for user in nobody:
            self.assertEqual(self.held(user), [])

    def test_workspace_roles_that_opened_publishing_move_too(self):
        def staff(permission):
            user = make_user()
            role = Role.objects.create(slug=permission.replace('_', '-'), name=permission, **{permission: True})
            UserRoleAssignment.objects.create(user=user, role=role)
            return user

        research, documents, users = staff('can_manage_research'), staff('can_approve_documents'), staff('can_manage_users')
        paper = make_manuscript(self.journals[0], make_user())
        self.move.move(apps, None)
        self.assertTrue(can(research, HANDLE_PAPER, paper))
        self.assertTrue(can(documents, PRODUCE_PAPER, paper))
        self.assertTrue(can(users, VIEW_REPORTS) and can(users, MANAGE_FEES, paper))
        self.assertFalse(can(users, OPEN_PAPER, paper))

    def test_the_flags_are_not_read_any_more(self):
        user = self.flagged('is_editor', 'is_editor_in_chief', 'is_publisher', 'is_reviewer')
        paper = make_manuscript(self.journals[0], make_user())
        self.assertFalse(can(user, OPEN_PAPER, paper))
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('publishing:editorial_desk')).status_code, 403)

    def test_going_back_removes_only_what_the_move_made(self):
        user = self.flagged('is_editor')
        by_hand = grant(make_user(), EDITOR, self.journals[0])
        self.move.move(apps, None)
        self.move.undo(apps, None)
        self.assertEqual(self.held(user), [])
        self.assertTrue(UserRoleAssignment.objects.filter(pk=by_hand.pk).exists())

    def test_going_back_and_forward_again_keeps_ended_grants_and_makes_no_second_one(self):
        user = self.flagged('is_editor')
        self.move.move(apps, None)
        ended = user.role_assignments.first()
        end_grant(ended)
        self.move.undo(apps, None)
        self.assertEqual(list(user.role_assignments.all()), [ended])
        grant(user, EDITOR, self.journals[0])
        self.move.move(apps, None)
        self.assertEqual(user.role_assignments.filter(revoked_at__isnull=True).count(), 2)

    def test_the_report_names_who_gains_and_who_loses(self):
        editor, staff = self.flagged('is_editor'), make_user('staff-only@example.org', is_staff=True)
        make_manuscript(self.journals[0], make_user(), assigned_editor=staff)
        out = StringIO()
        call_command('check_role_move', stdout=out)
        self.assertIn(f'{editor.email}: Handling editor, each of 2 journals', out.getvalue())
        self.assertIn('staff-only@example.org: also loses totals and fees; is the handling editor of 1 papers', out.getvalue())
        self.assertFalse(UserRoleAssignment.objects.exists())

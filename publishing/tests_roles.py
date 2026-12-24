"""
An editor of one journal cannot open another journal's paper.

``AddressTests`` walks every publishing address, API route and admin page. A new one fails the test until it is
listed here with what protects it.
"""

import shutil
import tempfile
from io import StringIO

from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.access import allowed, can
from accounts.models import AuditEvent, Role, User, UserRoleAssignment
from accounts.role_catalogue import DIVISION_MANAGER
from accounts.role_registry import actions, subjects
from accounts.role_services import end_grant
from accounts.scoped_admin import ScopedRecordAdmin
from divisions.models import Division
from multition.testing import grant, health_division, make_journal, make_manuscript, make_publication, make_user
from publishing import api_urls, urls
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
    Manuscript,
    ManuscriptAppeal,
    ManuscriptAuthor,
    ManuscriptVersion,
    PeerReview,
    PublishingFeeInvoice,
    PublishingNotification,
    VerificationReport,
)
from publishing.permissions import editors_to_tell

# Addresses that name one paper, or something that belongs to one. Every one must refuse outsiders.
PAPER = {
    'resume_draft', 'manuscript_detail', 'author_proof_pdf', 'download_verification_report',
    'download_manuscript_version', 'reviewer_evaluate', 'editorial_manage', 'production_manage', 'production_preview_pdf',
}
# Pages for a role, with no paper in the address. They show only what the person may see.
FOR_A_ROLE = {'editorial_desk', 'production_studio', 'admin_dashboard'}
# Pages about the signed-in person, their own papers and their own reviews.
OWN = {
    'resend_verification', 'author_dashboard', 'author_profile', 'profile_photo_update', 'own_photo', 'account_delete',
    'submit_manuscript', 'reviewer_dashboard', 'orcid_start', 'orcid_callback', 'orcid_disconnect',
}
# What visitors may see is another rule: Model.objects.public(), and secrets in the address or signature.
PUBLIC = {
    'home', 'journals_list', 'journal_detail', 'journal_archive', 'journal_issue', 'oai_pmh', 'author_templates',
    'download_template_docx', 'download_template_pdf', 'publications_repository', 'authors', 'public_author',
    'public_author_photo', 'article_detail', 'article_download_pdf', 'article_download_version_pdf',
    'article_cite_bibtex', 'article_cite_ris', 'coauthor_confirm', 'fee_webhook', 'author_guidelines',
    'editorial_policies', 'publication_ethics', 'register', 'login', 'logout',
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
        paper.report = VerificationReport.objects.create(manuscript_version=version)
        paper.version = version
        paper.review = PeerReview.objects.create(
            manuscript=paper, manuscript_version=version, reviewer=make_user(), round_number=1,
            due_date=timezone.localdate(), status=PeerReview.Status.ACCEPTED,
        )
        return paper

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
        }.get(name, {'manuscript_number': paper.manuscript_number})
        return reverse(f'publishing:{name}', kwargs=kwargs)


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
        listed = PAPER | FOR_A_ROLE | OWN | PUBLIC
        self.assertEqual(found - listed, set(), 'Say in this file what protects the new address, and test it.')
        self.assertEqual(listed - found, set(), 'This address no longer exists.')
        self.assertEqual(set(names(api_urls.urlpatterns)), API_PUBLIC | API_PROTECTED)
        for pattern in urls.urlpatterns:
            record_names = set(pattern.pattern.converters) - {'slug', 'volume', 'issue', 'template_id', 'history_id', 'token'}
            if record_names:
                self.assertIn(pattern.name, PAPER, f'{pattern.name} takes {record_names}')

    def test_no_outsider_opens_a_paper_through_any_address(self):
        self.paper.publication = make_publication(self.paper)
        for who, user in self.outsiders().items():
            self.client.force_login(user)
            for name in sorted(PAPER):
                address = self.paper_address(name, self.paper)
                for method in (self.client.get, self.client.post):
                    with self.subTest(who=who, name=name, method=method.__name__):
                        answer = method(address, {'action': 'record_decision', 'decision': 'accept'} if method == self.client.post else {})
                        expected = 404 if name == 'reviewer_evaluate' else 403
                        self.assertEqual(answer.status_code, expected)
                        self.assertNotIn(self.paper.title, '' if answer.streaming else answer.content.decode())
        self.assertFalse(EditorialDecisionRecord.objects.exists())

    def test_visitors_are_asked_to_sign_in(self):
        for name in PAPER:
            answer = self.client.get(self.paper_address(name, self.paper))
            self.assertEqual(answer.status_code, 302, name)
            self.assertIn('/login/', answer['Location'])

    def test_a_file_reaches_the_right_people_in_the_right_form(self):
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
                for name in PAPER - {'reviewer_evaluate'}:
                    with self.subTest(role=role, place=place, name=name):
                        status = self.client.get(self.paper_address(name, self.paper)).status_code
                        self.assertEqual(status == 403, name not in open_names, status)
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

    def test_the_report_names_who_gains_and_who_loses(self):
        editor, staff = self.flagged('is_editor'), make_user('staff-only@example.org', is_staff=True)
        make_manuscript(self.journals[0], make_user(), assigned_editor=staff)
        out = StringIO()
        call_command('check_role_move', stdout=out)
        self.assertIn(f'{editor.email}: Handling editor, each of 2 journals', out.getvalue())
        self.assertIn('staff-only@example.org: also loses totals and fees; is the handling editor of 1 papers', out.getvalue())
        self.assertFalse(UserRoleAssignment.objects.exists())
